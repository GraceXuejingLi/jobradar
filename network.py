"""
Warm-intro helpers: match your own LinkedIn connections export to companies,
build LinkedIn search links for people worth contacting, and draft a note.

Nothing here scrapes LinkedIn. The connections come from the CSV LinkedIn lets
you download about your own network; the links open LinkedIn's normal search
in your logged-in browser.
"""
import csv
import io
import re
from pathlib import Path
from urllib.parse import quote, urlencode

import profile as P

HERE = Path(__file__).parent

# Generic words stripped from the END of company names before comparing, so
# "AQR Capital Management, LLC" and "AQR" compare equal.
_SUFFIXES = {
    "inc", "llc", "lp", "llp", "ltd", "limited", "corp", "corporation", "co", "company",
    "technologies", "technology", "labs", "lab", "hq", "group", "holdings", "capital",
    "management", "asset", "partners", "trading", "financial", "securities", "ai",
    "com", "the", "us", "usa", "global",
}


def norm_company(name):
    words = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower()).split()
    if words and words[0] == "the":
        words = words[1:]
    while len(words) > 1 and words[-1] in _SUFFIXES:
        words.pop()
    return " ".join(words)


def company_keys(company):
    """All normalized names a company may appear under."""
    names = [company["name"], *company.get("aliases", [])]
    # "Citadel / Citadel Securities" style names: each half counts.
    for n in list(names):
        names.extend(part for part in re.split(r"\s*[/(),]\s*", n) if part)
    return {k for k in (norm_company(n) for n in names) if k}


# ------------------------------------------------------------ connections

def load_connections(path=None):
    """Read LinkedIn's Connections.csv. Returns [] if the file isn't there."""
    path = Path(path or HERE / P.NETWORK.get("connections_csv", "data/Connections.csv"))
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    return parse_connections(text)


def parse_connections(text):
    # LinkedIn prepends a few "Notes:" lines before the real header row.
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.lower().startswith("first name")), 0)
    rows = csv.DictReader(io.StringIO("\n".join(lines[start:])))
    out = []
    for r in rows:
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        name = f"{r.get('first name', '')} {r.get('last name', '')}".strip()
        if not name:
            continue
        out.append({
            "name": name,
            "company": r.get("company", ""),
            "position": r.get("position", ""),
            "url": r.get("url", ""),
            "key": norm_company(r.get("company", "")),
        })
    return out


_TEAM_WORDS = r"data|machine learning|\bml\b|\bai\b|scien|analytics|quant|research|engineer"
_RECRUIT_WORDS = r"recruit|talent|people partner|sourcer"
_LEAD_WORDS = r"head|director|manager|lead|vp|principal|founder|partner"


def rank_person(person):
    """Who to message first: data/ML leaders > teammates > recruiters > others."""
    pos = person["position"].lower()
    team = bool(re.search(_TEAM_WORDS, pos))
    lead = bool(re.search(_LEAD_WORDS, pos))
    if re.search(_RECRUIT_WORDS, pos):
        return 2, "recruiter"
    if team and lead:
        return 0, "likely hiring manager"
    if team:
        return 1, "on a data/ML team"
    return 3, "at the company"


def people_at(company, connections, limit=6):
    keys = company_keys(company)
    found = []
    for p in connections:
        if p["key"] and p["key"] in keys:
            rank, why = rank_person(p)
            found.append({**{k: p[k] for k in ("name", "position", "url")}, "why": why, "_r": rank})
    found.sort(key=lambda p: (p["_r"], p["name"]))
    for p in found:
        p.pop("_r")
    return found[:limit]


# ------------------------------------------------------------ search links

def _li_people(keywords, network=None):
    q = {"keywords": keywords, "origin": "GLOBAL_SEARCH_HEADER"}
    if network:  # "F" = 1st degree, "S" = 2nd degree
        q["network"] = f'["{network}"]'
    return "https://www.linkedin.com/search/results/people/?" + urlencode(q, quote_via=quote)


def _li_posts(keywords):
    q = {"keywords": keywords, "sortBy": '"date_posted"', "origin": "GLOBAL_SEARCH_HEADER"}
    return "https://www.linkedin.com/search/results/content/?" + urlencode(q, quote_via=quote)


def hiring_posts_link(company_name, team="data"):
    """LinkedIn posts mentioning the company and hiring, newest first."""
    return _li_posts(f'"{company_name}" hiring {team}')


def team_phrase(title):
    t = title.lower()
    if re.search(r"quant|alpha|systematic", t):
        return "quantitative research"
    if re.search(r"machine learning|\bml\b|research (engineer|scien)|applied scien|\bai\b|\bllm\b", t):
        return "machine learning"
    if re.search(r"data engineer", t):
        return "data engineering"
    if re.search(r"sourc|strateg|alternative data|investment data", t):
        return "data strategy"
    return "data science"


def outreach_links(company_name, title):
    """LinkedIn searches that surface people likely to give you an in."""
    team = team_phrase(title)
    links = [
        {"label": f"2nd-degree connections at {company_name}",
         "hint": "Ask your mutual connection for an intro",
         "url": _li_people(company_name, network="S")},
    ]
    for school in P.NETWORK.get("schools", []):
        short = school.split()[0]
        links.append({"label": f"{short} alumni at {company_name}",
                      "hint": "Alumni reply far more often than strangers",
                      "url": _li_people(f"{company_name} {school}")})
    for past in P.NETWORK.get("past_companies", []):
        short = past.split()[0]
        links.append({"label": f"Ex-{short} at {company_name}",
                      "hint": "Shared employer makes an easy opener",
                      "url": _li_people(f"{company_name} {past}")})
    links += [
        {"label": f"{team.capitalize()} team at {company_name}",
         "hint": "Likely teammates or the hiring manager",
         "url": _li_people(f"{company_name} {team}")},
        {"label": f"Recruiters at {company_name}",
         "hint": "Technical recruiters for this team",
         "url": _li_people(f"{company_name} technical recruiter")},
        {"label": f"“We're hiring” posts from {company_name} people",
         "hint": "Newest first; whoever posted it is your contact",
         "url": hiring_posts_link(company_name, team)},
    ]
    return links


# ------------------------------------------------------------ note draft

def draft_note(job, person=None):
    """A short connection note (LinkedIn caps these at ~300 characters)."""
    first = person["name"].split()[0] if person else "[Name]"
    skills = ", ".join(job.get("core", [])[:2]) or "data science"
    hook = ""
    if person is None and P.NETWORK.get("schools"):
        hook = f" Fellow {P.NETWORK['schools'][0].split()[0]} alum here."
    sign = f"\n{P.MY_NAME}" if P.MY_NAME else ""
    return (f"Hi {first},{hook} I saw {job['company']} is hiring a {job['title']}. "
            f"{P.MY_PITCH}, so {skills} lines up closely. "
            f"Would you be open to a quick chat about the team, or pointing me to the right person?"
            f"{sign}")
