#!/usr/bin/env python3
"""
Job radar: polls public ATS boards, scores postings against profile.py,
remembers what it has seen, and alerts on what's new.

    python radar.py                  # scan, update data/jobs.json, print new roles
    python radar.py --email          # …and email new roles (SMTP_* env vars)
    python radar.py --digest out.md  # …and write a markdown digest
    python radar.py --find "Ramp" ramp ramp-network   # find a company's board slug
    python radar.py --find "Visa" https://visa.wd5.myworkdayjobs.com/Visa   # check a board URL

Then build the dashboard:  python build_site.py
"""
import argparse
import html
import json
import os
import re
import smtplib
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import profile as P
import network

HERE = Path(__file__).parent
DATA = Path(os.environ.get("JOBRADAR_DATA", HERE / "data"))
STORE = DATA / "seen.json"
OUT = DATA / "jobs.json"
CACHE = DATA / "details_cache.json"   # job descriptions fetched one-by-one (Workday, SmartRecruiters)
UA = {"User-Agent": "job-radar/2.0 (personal job search)"}
BODY_CHARS = 3500          # description length kept for the dashboard

# ---------------------------------------------------------------- fetchers

_local = threading.local()


def _http(method, url, payload=None):
    import requests
    s = getattr(_local, "session", None)
    if s is None:  # one session per thread: requests.Session isn't thread-safe
        s = _local.session = requests.Session()
        s.headers.update({**UA, "Accept": "application/json"})
    last = None
    for _ in range(2):  # one retry: board APIs occasionally time out
        try:
            r = s.request(method, url, json=payload, timeout=25)
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001 - reported per board
            last = e
    raise last


def _get(url):
    return _http("GET", url)


def _post(url, payload):
    return _http("POST", url, payload)


# Descriptions that need one request per job are cached between runs, so a
# scan only fetches postings it hasn't seen before. Entries unused in a run
# are dropped when it is saved.
_cache, _cache_used = {}, set()


def _cached(key, fetch):
    _cache_used.add(key)
    if key not in _cache:
        _cache[key] = fetch()
    return _cache[key]


def title_candidate(title):
    """Cheap pre-filter before fetching a description: could this title match at all?"""
    return bool(title) and _any(P.TITLE_INCLUDE, title.lower())


def fetch_greenhouse(slug):
    d = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
    for j in d.get("jobs", []):
        locs = [(j.get("location") or {}).get("name", "")]
        locs += [o.get("location") or o.get("name") or "" for o in j.get("offices", [])]
        body = _strip(j.get("content", ""))
        lo, hi = salary_from_text(body)
        yield {
            "id": f"gh:{slug}:{j['id']}",
            "title": j.get("title", ""),
            "locations": _uniq(locs),
            "remote": None,
            "url": j.get("absolute_url", ""),
            "apply_url": j.get("absolute_url", ""),
            "body": body,
            "posted": j.get("first_published") or j.get("updated_at", ""),
            "department": ", ".join(d.get("name", "") for d in j.get("departments", [])),
            "salary_min": lo, "salary_max": hi,
        }


def fetch_lever(slug):
    d = _get(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    for j in d:
        cats = j.get("categories") or {}
        body = _strip(" ".join(filter(None, [
            j.get("descriptionPlain") or j.get("description", ""),
            " ".join(f"{l.get('text', '')} {l.get('content', '')}" for l in j.get("lists", [])),
            j.get("additionalPlain", ""),
        ])))
        sr = j.get("salaryRange") or {}
        lo, hi = (sr.get("min"), sr.get("max")) if sr.get("interval", "per-year-salary") == "per-year-salary" \
            else (None, None)
        if not lo:
            lo, hi = salary_from_text(body)
        yield {
            "id": f"lv:{slug}:{j.get('id', '')}",
            "title": j.get("text", ""),
            "locations": _uniq(cats.get("allLocations") or [cats.get("location", "")]),
            "remote": (j.get("workplaceType") or "").lower() == "remote",
            "url": j.get("hostedUrl", ""),
            "apply_url": j.get("applyUrl") or j.get("hostedUrl", ""),
            "body": body,
            "posted": _ms(j.get("createdAt")),
            "department": cats.get("team") or cats.get("department", ""),
            "salary_min": lo, "salary_max": hi,
        }


def fetch_ashby(slug):
    d = _get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        body = _strip(j.get("descriptionPlain") or j.get("descriptionHtml", ""))
        lo = hi = None
        for c in (j.get("compensation") or {}).get("summaryComponents", []):
            if c.get("compensationType") == "Salary" and c.get("interval") == "1 YEAR":
                lo, hi = c.get("minValue"), c.get("maxValue")
        if not lo:
            lo, hi = salary_from_text(body)
        yield {
            "id": f"ab:{slug}:{j.get('id', '')}",
            "title": j.get("title", "").strip(),
            "locations": _uniq([j.get("location", "")] +
                               [s.get("location", "") for s in j.get("secondaryLocations", [])]),
            "remote": bool(j.get("isRemote")),
            "url": j.get("jobUrl", ""),
            "apply_url": j.get("applyUrl") or j.get("jobUrl", ""),
            "body": body,
            "posted": j.get("publishedAt", ""),
            "department": j.get("team") or j.get("department", ""),
            "salary_min": lo, "salary_max": hi,
        }


def _stub(id_, title, locations, url=""):
    """A posting whose title can't match: counted as scanned, never fetched in full."""
    return {"id": id_, "title": title, "locations": locations, "remote": None, "url": url,
            "apply_url": url, "body": "", "posted": "", "department": "",
            "salary_min": None, "salary_max": None}


def _location_possible(text):
    """Workday lists say "3 Locations" when there are several; keep those."""
    t = (text or "").lower()
    return not t or re.search(r"\d+ locations", t) or classify_location([text], None) is not None


def fetch_workday(slug):
    """slug = "tenant.wdN/site", e.g. "capitalone.wd12/Capital_One".

    Workday has no "list everything with descriptions" call, so this runs a few
    keyword searches (profile.WORKDAY_SEARCHES), then fetches the description
    only for roles whose title and location could match.
    """
    host, site = slug.split("/", 1)
    tenant = host.split(".")[0]
    base = f"https://{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}"
    listed = {}
    for query in P.WORKDAY_SEARCHES:
        for page in range(P.WORKDAY_MAX_PAGES):
            d = _post(f"{base}/jobs", {"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": query})
            posts = d.get("jobPostings") or []
            for p in posts:
                if p.get("externalPath"):
                    listed.setdefault(p["externalPath"], p)
            if len(posts) < 20 or (page + 1) * 20 >= (d.get("total") or 0):
                break

    def detail(path):
        i = (_get(base + path).get("jobPostingInfo") or {})
        return {"title": i.get("title", ""), "body": _strip(i.get("jobDescription", ""))[:BODY_CHARS],
                "locations": _uniq([i.get("location", "")] + list(i.get("additionalLocations") or [])),
                "posted": i.get("startDate", ""), "url": i.get("externalUrl", ""),
                "req": i.get("jobReqId", ""), "remote": "remote" in (i.get("remoteType") or "").lower()}

    wanted = [p for p in listed.values()
              if title_candidate(p.get("title", "")) and _location_possible(p.get("locationsText", ""))]
    with ThreadPoolExecutor(max_workers=4) as pool:
        infos = list(pool.map(lambda p: _safe(lambda: _cached(f"wd:{tenant}:{p['externalPath']}",
                                                               lambda: detail(p["externalPath"]))), wanted))
    for p in listed.values():
        if p not in wanted:
            yield _stub(f"wd:{tenant}:{p['externalPath']}", p.get("title", ""), [p.get("locationsText", "")])
    for p, i in zip(wanted, infos):
        if not i:
            continue
        url = i["url"] or f"https://{host}.myworkdayjobs.com/{site}{p['externalPath']}"
        lo, hi = salary_from_text(i["body"])
        yield {
            "id": f"wd:{tenant}:{i['req'] or p['externalPath']}",
            "title": i["title"] or p.get("title", ""),
            "locations": i["locations"] or [p.get("locationsText", "")],
            "remote": i["remote"] or None,
            "url": url, "apply_url": url.rstrip("/") + "/apply",
            "body": i["body"], "posted": i["posted"], "department": "",
            "salary_min": lo, "salary_max": hi,
        }


def fetch_smartrecruiters(slug):
    items, offset = [], 0
    while True:
        d = _get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset={offset}")
        batch = d.get("content") or []
        items += batch
        offset += 100
        if not batch or offset >= (d.get("totalFound") or 0) or offset >= 2000:
            break

    def loc_of(p):
        l = p.get("location") or {}
        text = l.get("fullLocation") or ", ".join(filter(None, [l.get("city"), l.get("region"), l.get("country")]))
        if (l.get("country") or "").lower() == "us":
            text += ", United States"
        return [text], bool(l.get("remote"))

    def detail(p):
        d = _get(p["ref"])
        sections = ((d.get("jobAd") or {}).get("sections") or {})
        body = _strip(" ".join((sections.get(k) or {}).get("text", "") for k in
                               ("jobDescription", "qualifications", "additionalInformation", "companyDescription")))
        return {"body": body[:BODY_CHARS], "url": d.get("postingUrl", ""), "apply": d.get("applyUrl", "")}

    for p in items:
        locs, remote = loc_of(p)
        id_ = f"sr:{slug}:{p.get('id', '')}"
        if not (title_candidate(p.get("name", "")) and classify_location(locs, remote)):
            yield _stub(id_, p.get("name", ""), locs)
            continue
        i = _safe(lambda: _cached(id_, lambda: detail(p)))
        if not i:
            continue
        lo, hi = salary_from_text(i["body"])
        yield {"id": id_, "title": p.get("name", ""), "locations": locs, "remote": remote or None,
               "url": i["url"], "apply_url": i["apply"] or i["url"], "body": i["body"],
               "posted": p.get("releasedDate", ""), "department": (p.get("department") or {}).get("label", ""),
               "salary_min": lo, "salary_max": hi}


def _safe(fn):
    try:
        return fn()
    except Exception:  # noqa: BLE001 - one bad posting shouldn't sink the board
        return None


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby,
            "workday": fetch_workday, "smartrecruiters": fetch_smartrecruiters}

# ---------------------------------------------------------------- board URLs

_BOARD_PATTERNS = [
    (r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)", "greenhouse"),
    (r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([\w-]+)", "greenhouse"),
    (r"(?:jobs|api)(?:\.eu)?\.lever\.co/(?:v0/postings/)?([\w.-]+)", "lever"),
    (r"(?:jobs\.ashbyhq\.com|api\.ashbyhq\.com/posting-api/job-board)/([\w.%-]+)", "ashby"),
    (r"([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:wday/cxs/[\w-]+/)?(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", "workday"),
    (r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", "smartrecruiters"),
]


def parse_board(url):
    """Careers-board URL → (ats, slug), or None if it isn't a supported board."""
    for pat, ats in _BOARD_PATTERNS:
        m = re.search(pat, url or "")
        if m:
            return (ats, f"{m.group(1)}.{m.group(2)}/{m.group(3)}") if ats == "workday" else (ats, m.group(1))
    return None


def board_url(ats, slug):
    if ats == "workday":
        host, site = slug.split("/", 1)
        return f"https://{host}.myworkdayjobs.com/{site}"
    return {"greenhouse": f"https://job-boards.greenhouse.io/{slug}", "lever": f"https://jobs.lever.co/{slug}",
            "ashby": f"https://jobs.ashbyhq.com/{slug}",
            "smartrecruiters": f"https://jobs.smartrecruiters.com/{slug}"}.get(ats, "")


def load_config(path):
    """Read config.yaml; a company may give `board: <careers URL>` instead of ats + slug."""
    import yaml
    cfg = yaml.safe_load(Path(path).read_text()) or {}
    companies = []
    for c in cfg.get("companies") or []:
        c = dict(c)
        if c.get("board") and not c.get("ats"):
            parsed = parse_board(c["board"])
            if not parsed:
                raise SystemExit(f"config.yaml: can't read the board URL for {c.get('name')}: {c['board']}")
            c["ats"], c["slug"] = parsed
        c["board_url"] = board_url(c.get("ats"), c.get("slug", "")) if c.get("slug") else c.get("board", "")
        companies.append(c)
    cfg["companies"] = companies
    cfg["manual"] = cfg.get("manual") or []
    return cfg


def _strip(s):
    s = html.unescape(html.unescape(s or ""))  # Greenhouse double-escapes
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _uniq(items):
    out = []
    for i in items:
        i = (i or "").strip()
        if i and i not in out:
            out.append(i)
    return out


def _iso(s):
    """Normalize any ISO timestamp to UTC so dates sort correctly."""
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001
        return ""


def _ms(v):
    try:
        return datetime.fromtimestamp(v / 1000, timezone.utc).isoformat()
    except Exception:  # noqa: BLE001
        return ""


_MONEY = re.compile(r"\$\s?(\d{2,3}(?:,\d{3})+(?:\.\d+)?|\d{2,3}(?:\.\d+)?\s?[kK]\b)")


def salary_from_text(text):
    """Lowest and highest annual USD figure in a posting, or (None, None)."""
    vals = []
    for m in _MONEY.finditer(text or ""):
        raw = m.group(1).replace(",", "").replace(" ", "")
        v = float(raw[:-1]) * 1000 if raw[-1] in "kK" else float(raw)
        tail = text[m.end():m.end() + 25].lower()
        if 40_000 <= v <= 2_000_000 and not re.search(r"per hour|/ ?h(ou)?r|hourly", tail):
            vals.append(int(v))
    return (min(vals), max(vals)) if vals else (None, None)


# ---------------------------------------------------------------- scoring

_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|–|to)?\s*(?:\d{1,2}\s*)?\+?\s*years?", re.I)


def years_required(text):
    """Smallest 'N+ years' that appears near the word experience, if any."""
    found = []
    for m in _YEARS.finditer(text):
        window = text[m.end():m.end() + 80].lower()
        if "experience" in window or "industry" in window:
            n = int(m.group(1))
            if 1 <= n <= 20:
                found.append(n)
    return min(found) if found else None


def _any(patterns, text):
    return any(re.search(p, text) for p in patterns)


def classify_location(locations, remote_flag):
    """Return a short tag (NYC / Remote US / US / Unknown) or None to drop."""
    locs = [l.lower() for l in locations if l]
    if not locs:
        return "Remote US" if remote_flag else "Unknown"

    def is_us(l):
        return _any(P.PREFERRED_LOCATIONS, l) or (_any(P.US_MARKERS, l) and not _any(P.NON_US_MARKERS, l)) \
            or "united states" in l

    if any(_any(P.PREFERRED_LOCATIONS, l) for l in locs):
        return "NYC"
    remote_us = any("remote" in l and (is_us(l) or not _any(P.NON_US_MARKERS, l)) for l in locs) \
        or (remote_flag and any(is_us(l) for l in locs))
    if remote_us and P.ACCEPT_REMOTE_US:
        return "Remote US"
    if P.ACCEPT_ANY_US_OFFICE and any(is_us(l) for l in locs):
        return "US"
    return None


def boilerplate_skills(jobs, share=0.5):
    """Skills mentioned in at least `share` of a company's postings.

    At an AI lab nearly every posting says "LLM" and "agents"; at a fraud
    vendor every posting says "risk". Those mentions describe the company, not
    the role, so they count half inside that company.
    """
    jobs = list(jobs)
    if len(jobs) < 8:
        return frozenset()
    texts = [f"{j.get('title', '')} {j.get('body', '')}".lower() for j in jobs]
    common = set()
    for label, (pat, _) in {**P.CORE, **P.STRETCH}.items():
        rx = re.compile(pat)
        if sum(1 for t in texts if rx.search(t)) >= share * len(texts):
            common.add(label)
    return frozenset(common)


def title_ok(title, sector=""):
    title = title.lower()
    if not _any(P.TITLE_INCLUDE, title):
        return False
    if sector in P.RANK_TITLE_SECTORS:  # bank "VP" / "Senior Manager" are mid-level individual roles
        title = re.sub(P.BANK_RANK_TITLES, " ", title)
    return not _any(P.TITLE_EXCLUDE, title)


def score(job, boilerplate=frozenset(), sector=""):
    title = job["title"].lower()
    body = job.get("body", "").lower()
    text = f"{title} {body}"

    if not title_ok(title, sector):
        return None
    if _any(P.BODY_EXCLUDE, body):
        return None

    locations = job.get("locations") or ([job["location"]] if job.get("location") else [])
    place = classify_location(locations, job.get("remote"))
    if place is None:
        return None

    def tally(skills):
        pts, hits = 0, []
        for label, (pat, w) in skills.items():
            if re.search(pat, text):
                hits.append(label)
                if re.search(pat, title):
                    pts += w + w * P.TITLE_HIT_MULTIPLIER
                elif label in boilerplate:
                    pts += max(1, w // 2)
                else:
                    pts += w
        return pts, hits

    core_pts, core_hits = tally(P.CORE)
    stretch_pts, stretch_hits = tally(P.STRETCH)

    yrs = years_required(body)
    reach = bool(yrs and yrs > P.MY_YEARS_EXPERIENCE + P.REACH_MARGIN)
    bonus = P.PREFERRED_BONUS if place == "NYC" else 0
    title_penalty = sum(w for pat, w in P.TITLE_PENALTY.items() if re.search(pat, title))
    total = core_pts + stretch_pts + bonus - title_penalty - (P.REACH_PENALTY if reach else 0)

    if total < P.WORTH_AT:
        return None
    if total >= P.STRONG_AT and core_pts >= stretch_pts and not reach:
        band = "strong"
    elif stretch_pts >= P.STRETCH_MIN or reach:
        band = "stretch"
    else:
        band = "look"

    hi = job.get("salary_max")
    return {**job, "locations": locations, "place": place,
            "score": total, "band": band,
            "core": core_hits, "stretch": stretch_hits,
            "core_pts": core_pts, "stretch_pts": stretch_pts,
            "years_required": yrs, "reach": reach,
            "salary_flag": bool(hi and hi < P.SALARY_FLOOR)}


# ---------------------------------------------------------------- pipeline

def _title_key(t):
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def dedupe(hits):
    """One card per (company, title): merge locations, keep every source id."""
    merged = {}
    for h in hits:
        k = (h["company"], _title_key(h["title"]))
        if k not in merged:
            merged[k] = {**h, "ids": [h["id"]]}
            continue
        m = merged[k]
        m["ids"].append(h["id"])
        m["locations"] = _uniq(m["locations"] + h["locations"])
        if h["place"] == "NYC" and m["place"] != "NYC":  # prefer the NYC posting's link
            for f in ("id", "url", "apply_url", "place", "score", "band"):
                m[f] = h[f]
        if h.get("posted") and (not m.get("posted") or h["posted"] < m["posted"]):
            m["posted"] = h["posted"]
    return list(merged.values())


_ID_PREFIX = {"greenhouse": "gh", "lever": "lv", "ashby": "ab", "workday": "wd", "smartrecruiters": "sr"}


def board_key(c):
    return f"board:{c.get('ats')}:{c.get('slug')}"


def board_is_known(c, seen):
    """Has this board been scanned before? New boards seed quietly instead of
    alerting on every role they already had open."""
    if board_key(c) in seen:
        return True
    slug = str(c.get("slug", ""))
    prefix = f"{_ID_PREFIX.get(c.get('ats'), '')}:{slug.split('.')[0] if c.get('ats') == 'workday' else slug}:"
    return any(k.startswith(prefix) for k in seen)


def scan_company(c):
    f = FETCHERS.get(c.get("ats"))
    if not f:
        return c, [], 0, f"unknown ats '{c.get('ats')}'", 0
    try:
        jobs = list(f(c["slug"]))
    except Exception as e:  # noqa: BLE001
        return c, [], 0, f"{type(e).__name__}: {str(e)[:160]}", 0
    hits = []
    common = boilerplate_skills([j for j in jobs if j.get("body")])
    recent = 0
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    for job in jobs:
        job["posted"] = _iso(job.get("posted") or "")
        recent += job["posted"] >= week_ago
        s = score(job, common, c.get("sector", ""))
        if s:
            s.update(company=c["name"], sector=c.get("sector", ""))
            hits.append(s)
    return c, hits, len(jobs), None, recent


def run(cfg, email_alert=False, digest=None, quiet=False):
    DATA.mkdir(parents=True, exist_ok=True)
    legacy = HERE / "seen.json"  # v1 kept state next to the code
    store = STORE if STORE.exists() or not legacy.exists() else legacy
    bootstrap = not store.exists()
    seen = json.loads(store.read_text()) if store.exists() else {}
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat(timespec="seconds")

    _cache.clear(), _cache_used.clear()
    try:
        _cache.update(json.loads(CACHE.read_text()))
    except (OSError, ValueError):
        pass
    companies = cfg.get("companies", [])
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(scan_company, companies))
    CACHE.write_text(json.dumps({k: v for k, v in _cache.items() if k in _cache_used and v},
                                separators=(",", ":"), sort_keys=True))

    hits, errors, empty, scanned, per_company, posted_7d = [], [], [], 0, {}, 0
    for c, h, n, err, recent in results:
        scanned += n
        posted_7d += recent
        hits += h
        per_company[c["name"]] = len(h)
        if err:
            errors.append({"company": c["name"], "error": err})
        elif n == 0:
            empty.append(c["name"])

    jobs = dedupe(hits)
    fresh_boards = {c["name"] for c in companies if not board_is_known(c, seen)}
    for j in jobs:
        known = [seen[i] for i in j["ids"] if i in seen]
        if known:
            j["first_seen"], j["is_new"] = min(known), False
        elif bootstrap or j["company"] in fresh_boards:
            # First scan of this board: date roles by their posting date, alert on nothing.
            j["first_seen"] = min(j["posted"], now_iso) if j.get("posted") else now_iso
            j["is_new"] = False
        else:
            j["first_seen"], j["is_new"] = now_iso, True
        j["team"] = network.team_phrase(j["title"])
        j["body"] = j["body"][:BODY_CHARS]

    jobs.sort(key=lambda j: (-j["score"], j["company"]))
    new = [j for j in jobs if j["is_new"]]

    if not quiet:
        print(f"checked {scanned} postings on {len(companies) - len(errors)}/{len(companies)} boards "
              f"→ {len(jobs)} matches, {len(new)} new"
              + (" (first run: seeded history, no alerts)" if bootstrap else
                 f" ({len(fresh_boards)} newly added board(s) seeded quietly)" if fresh_boards else ""))
    for e in errors:
        print(f"  ! {e['company']}: {e['error']}", file=sys.stderr)
    if empty:
        print(f"  ? no open postings (board may have moved): {', '.join(empty)}", file=sys.stderr)

    email_ok = True
    if email_alert and new:
        try:
            send_email_alert(new)
        except Exception as e:  # noqa: BLE001
            email_ok = False
            print(f"  ! email alert failed, will retry next run: {type(e).__name__}: {e}", file=sys.stderr)
    elif email_alert and not quiet:
        print("email: nothing new, no alert sent")

    for j in jobs:
        if not j["is_new"] or email_ok:
            for i in j["ids"]:
                seen.setdefault(i, j["first_seen"])
    failed = {e["company"] for e in errors}
    for c in companies:
        if c["name"] not in failed:
            seen.setdefault(board_key(c), now_iso)
    STORE.write_text(json.dumps(seen, indent=0, sort_keys=True))

    week_ago = (now - timedelta(days=7)).isoformat()
    payload = {
        "generated_at": now_iso,
        "boards": len(companies),
        "boards_ok": len(companies) - len(errors),
        "postings_scanned": scanned,
        # Freshness: lets the dashboard say "boards posted 249 roles this week, 6 fit"
        "new_this_run": len(new),
        "last_new_at": max((j["first_seen"] for j in jobs), default=""),
        "posted_7d": posted_7d,
        "matched_7d": sum((j.get("posted") or "") >= week_ago for j in jobs),
        "errors": errors,
        "empty_boards": empty,
        "companies": [{"name": c["name"], "sector": c.get("sector", ""), "ats": c["ats"],
                       "board_url": c.get("board_url") or board_url(c["ats"], c["slug"]),
                       "matches": per_company.get(c["name"], 0),
                       "keys": sorted(network.company_keys(c))} for c in companies],
        "manual": [{**m, "keys": sorted(network.company_keys(m))} for m in cfg.get("manual", [])],
        "jobs": jobs,
    }
    OUT.write_text(json.dumps(payload, indent=1))

    if digest:
        Path(digest).write_text(render_markdown(new or jobs[:25]))
        print(f"digest → {digest}")
    elif new and not quiet:
        print("\n" + render_markdown(new))
    return payload


# ---------------------------------------------------------------- alerts

BADGE = {"strong": "Strong match", "stretch": "Stretch", "look": "Worth a look"}


def _money(j):
    lo, hi = j.get("salary_min"), j.get("salary_max")
    if lo and hi and lo != hi:
        return f"${lo / 1000:.0f}K–${hi / 1000:.0f}K"
    return f"${(lo or hi) / 1000:.0f}K" if (lo or hi) else ""


def render_markdown(jobs):
    if not jobs:
        return "_Nothing new._"
    out = [f"# Job radar · {datetime.now().strftime('%a %d %b, %H:%M')}", ""]
    for band in ("strong", "stretch", "look"):
        group = [j for j in jobs if j["band"] == band]
        if not group:
            continue
        out.append(f"## {BADGE[band]} ({len(group)})\n")
        for j in group:
            bits = [j["company"], j["place"], _money(j), f"score {j['score']}"]
            out.append(f"**[{j['title']}]({j['apply_url'] or j['url']})** · " + " · ".join(b for b in bits if b))
            if j["core"]:
                out.append(f"- you've done: {', '.join(j['core'][:8])}")
            if j["stretch"]:
                out.append(f"- you'd grow into: {', '.join(j['stretch'][:6])}")
            out.append("")
    return "\n".join(out)


def render_email_html(jobs, connections, dashboard_url=""):
    colors = {"strong": "#0f7b5f", "stretch": "#b26a00", "look": "#5b6472"}
    esc = html.escape
    cards = []
    for j in jobs:
        people = network.people_at({"name": j["company"]}, connections, limit=3) if connections else []
        who = ""
        if people:
            who = "<div style='margin-top:6px;font-size:13px'>You know: " + ", ".join(
                f"<a href='{esc(p['url'])}'>{esc(p['name'])}</a> ({esc(p['position'][:40])})" for p in people) + "</div>"
        intro = network.outreach_links(j["company"], j["title"])[0]["url"]
        chips = ", ".join(j["core"][:4])
        stretch = f" · grow into: {esc(', '.join(j['stretch'][:3]))}" if j["stretch"] else ""
        cards.append(f"""
<tr><td style="padding:14px 0;border-bottom:1px solid #e6e8ec">
  <div style="font-size:12px;font-weight:600;color:{colors[j['band']]};text-transform:uppercase;letter-spacing:.04em">
    {BADGE[j['band']]}{' · asks ' + str(j['years_required']) + '+ yrs' if j['reach'] else ''}</div>
  <div style="font-size:16px;font-weight:600;margin:2px 0"><a href="{esc(j['url'])}" style="color:#111;text-decoration:none">{esc(j['title'])}</a></div>
  <div style="font-size:13px;color:#5b6472">{esc(j['company'])} · {esc(j['place'])}{' · ' + _money(j) if _money(j) else ''}</div>
  <div style="font-size:13px;margin-top:6px">Matches: {esc(chips)}{stretch}</div>{who}
  <div style="margin-top:10px">
    <a href="{esc(j['apply_url'] or j['url'])}" style="background:#111;color:#fff;padding:8px 14px;border-radius:6px;text-decoration:none;font-size:13px;font-weight:600">Apply</a>
    &nbsp;<a href="{esc(intro)}" style="font-size:13px;color:#2457c5">Find an intro</a>
  </div>
</td></tr>""")
    dash = (f"<p><a href='{esc(dashboard_url)}' style='color:#2457c5'>Open the full dashboard →</a></p>"
            if dashboard_url else "")
    return f"""<!doctype html><html><body style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#111;max-width:640px;margin:0 auto;padding:16px">
<h2 style="margin:0 0 4px">{len(jobs)} new role{'s' if len(jobs) != 1 else ''} for you</h2>
<div style="color:#5b6472;font-size:13px">Job Radar · {datetime.now().strftime('%A %d %B, %H:%M')}</div>{dash}
<table style="width:100%;border-collapse:collapse">{''.join(cards)}</table>{dash}
</body></html>"""


def send_email_alert(new_jobs):
    """Send new matches through an explicitly configured SMTP account."""
    required = ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "ALERT_EMAIL_TO")
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        raise RuntimeError("email alert needs environment variables: " + ", ".join(missing))
    strong = sum(j["band"] == "strong" for j in new_jobs)
    msg = EmailMessage()
    msg["Subject"] = (f"Job Radar: {len(new_jobs)} new role{'s' if len(new_jobs) != 1 else ''}"
                      + (f" ({strong} strong)" if strong else "")
                      + f" · {', '.join(sorted({j['company'] for j in new_jobs})[:4])}")
    msg["From"] = os.environ.get("ALERT_EMAIL_FROM") or os.environ["SMTP_USER"]
    msg["To"] = os.environ["ALERT_EMAIL_TO"]
    msg.set_content(render_markdown(new_jobs))
    msg.add_alternative(render_email_html(new_jobs, network.load_connections(),
                                          os.environ.get("DASHBOARD_URL", "")), subtype="html")
    port = int(os.environ.get("SMTP_PORT", "587"))
    with smtplib.SMTP(os.environ["SMTP_HOST"], port, timeout=30) as server:
        server.starttls()
        server.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        server.send_message(msg)
    print(f"email: sent alert for {len(new_jobs)} new role(s)")


# ---------------------------------------------------------------- helpers

def find_board(name, guesses):
    """Check a board URL, or try slug guesses on Greenhouse, Lever and Ashby."""
    guesses = guesses or [re.sub(r"[^a-z0-9]", "", name.lower())]
    found = False
    for g in guesses:
        parsed = parse_board(g) if "/" in g or "." in g else None
        tries = [parsed] if parsed else [(ats, g) for ats in ("greenhouse", "lever", "ashby")]
        for ats, slug in tries:
            try:
                n = sum(1 for _ in FETCHERS[ats](slug))
            except Exception:  # noqa: BLE001
                continue
            if n:
                found = True
                where = f"board: {board_url(ats, slug)}" if ats in ("workday", "smartrecruiters") \
                    else f"ats: {ats}, slug: {slug}"
                print(f"  - {{name: {name}, {where}, sector: ???}}   # {n} postings read")
    if not found:
        print(f"no readable board found for {name}. Paste its careers URL if it's on Workday or "
              f"SmartRecruiters; otherwise add it under manual:")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--email", action="store_true", help="email new matches using SMTP_* env vars")
    ap.add_argument("--digest", help="also write a markdown digest to this path")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--config", default=str(HERE / "config.yaml"))
    ap.add_argument("--find", nargs="+", metavar=("NAME", "SLUG"), help="look up a company's board")
    a = ap.parse_args()
    if a.find:
        find_board(a.find[0], a.find[1:])
        sys.exit(0)
    result = run(load_config(a.config), a.email, a.digest, a.quiet)
    sys.exit(1 if result["boards_ok"] == 0 else 0)
