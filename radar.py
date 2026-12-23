#!/usr/bin/env python3
"""
Job radar: polls public ATS boards, scores postings against profile.py,
remembers what it has seen, and alerts on what's new.

    python radar.py                  # scan, update data/jobs.json, print new roles
    python radar.py --email          # …and email new roles (SMTP_* env vars)
    python radar.py --digest out.md  # …and write a markdown digest
    python radar.py --find "Ramp" ramp ramp-network   # find a company's board slug

Then build the dashboard:  python build_site.py
"""
import argparse
import html
import json
import os
import re
import smtplib
import sys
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
UA = {"User-Agent": "job-radar/2.0 (personal job search)"}
BODY_CHARS = 3500          # description length kept for the dashboard

# ---------------------------------------------------------------- fetchers

_session = None


def _get(url):
    global _session
    import requests
    if _session is None:
        _session = requests.Session()
        _session.headers.update(UA)
    last = None
    for _ in range(2):  # one retry: board APIs occasionally time out
        try:
            r = _session.get(url, timeout=25)
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001 - reported per board
            last = e
    raise last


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


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby}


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


def score(job, boilerplate=frozenset()):
    title = job["title"].lower()
    body = job.get("body", "").lower()
    text = f"{title} {body}"

    if not _any(P.TITLE_INCLUDE, title) or _any(P.TITLE_EXCLUDE, title):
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


def scan_company(c):
    f = FETCHERS.get(c.get("ats"))
    if not f:
        return c, [], 0, f"unknown ats '{c.get('ats')}'"
    try:
        jobs = list(f(c["slug"]))
    except Exception as e:  # noqa: BLE001
        return c, [], 0, f"{type(e).__name__}: {str(e)[:160]}"
    hits = []
    common = boilerplate_skills(jobs)
    for job in jobs:
        job["posted"] = _iso(job.get("posted") or "")
        s = score(job, common)
        if s:
            s.update(company=c["name"], sector=c.get("sector", ""))
            hits.append(s)
    return c, hits, len(jobs), None


def run(cfg, email_alert=False, digest=None, quiet=False):
    DATA.mkdir(parents=True, exist_ok=True)
    legacy = HERE / "seen.json"  # v1 kept state next to the code
    store = STORE if STORE.exists() or not legacy.exists() else legacy
    bootstrap = not store.exists()
    seen = json.loads(store.read_text()) if store.exists() else {}
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat(timespec="seconds")

    companies = cfg.get("companies", [])
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(scan_company, companies))

    hits, errors, scanned, per_company = [], [], 0, {}
    for c, h, n, err in results:
        scanned += n
        hits += h
        per_company[c["name"]] = len(h)
        if err:
            errors.append({"company": c["name"], "error": err})

    jobs = dedupe(hits)
    new_ids = set()
    for j in jobs:
        known = [seen[i] for i in j["ids"] if i in seen]
        if known:
            j["first_seen"], j["is_new"] = min(known), False
        else:
            # First-ever run: date roles by their posting date, alert on nothing.
            j["first_seen"] = (min(j["posted"], now_iso) if bootstrap and j.get("posted") else now_iso)
            j["is_new"] = not bootstrap
            new_ids.update(j["ids"])
        j["team"] = network.team_phrase(j["title"])
        j["body"] = j["body"][:BODY_CHARS]

    jobs.sort(key=lambda j: (-j["score"], j["company"]))
    new = [j for j in jobs if j["is_new"]]

    if not quiet:
        print(f"checked {scanned} postings on {len(companies) - len(errors)}/{len(companies)} boards "
              f"→ {len(jobs)} matches, {len(new)} new"
              + (" (first run: seeded history, no alerts)" if bootstrap else ""))
    for e in errors:
        print(f"  ! {e['company']}: {e['error']}", file=sys.stderr)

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
    STORE.write_text(json.dumps(seen, indent=0, sort_keys=True))

    payload = {
        "generated_at": now_iso,
        "boards": len(companies),
        "boards_ok": len(companies) - len(errors),
        "postings_scanned": scanned,
        "errors": errors,
        "companies": [{"name": c["name"], "sector": c.get("sector", ""), "ats": c["ats"],
                       "slug": c["slug"], "matches": per_company.get(c["name"], 0),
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
    """Try each guess on every ATS and print the ones that answer."""
    guesses = guesses or [re.sub(r"[^a-z0-9]", "", name.lower())]
    found = False
    for slug in guesses:
        for ats, f in FETCHERS.items():
            try:
                n = sum(1 for _ in f(slug))
            except Exception:  # noqa: BLE001
                continue
            if n:
                found = True
                print(f"  - {{name: {name}, ats: {ats}, slug: {slug}, sector: ???}}   # {n} open roles")
    if not found:
        print(f"no public Greenhouse/Lever/Ashby board found for {name}; add it under manual:")


if __name__ == "__main__":
    import yaml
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
    result = run(yaml.safe_load(Path(a.config).read_text()), a.email, a.digest, a.quiet)
    sys.exit(1 if result["boards_ok"] == 0 else 0)
