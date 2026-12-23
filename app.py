"""Local Streamlit control panel for Job Radar.

The day-to-day dashboard is site/index.html (built by build_site.py and
published by the scheduled GitHub Action). This app is for running a scan on
demand and browsing results with your LinkedIn connections on your own machine.

    streamlit run app.py
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

import network

HERE = Path(__file__).parent
DATA = Path(os.environ.get("JOBRADAR_DATA", HERE / "data"))
JOBS, STATUS = DATA / "jobs.json", DATA / "status.json"
STAGES = ["—", "saved", "reaching out", "applied", "interviewing", "offer", "passed"]
BANDS = {"strong": "Strong match", "stretch": "Stretch", "look": "Worth a look"}
COLORS = {"strong": "#0f7b5f", "stretch": "#a35f00", "look": "#5d6470"}
SECTORS = {"ai": "AI", "fintech": "Fintech", "startup": "Top startup", "investing": "Investing"}
SMTP_KEYS = ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "ALERT_EMAIL_FROM", "ALERT_EMAIL_TO", "DASHBOARD_URL")

st.set_page_config(page_title="Job Radar", page_icon="🎯", layout="wide")
st.markdown("""<style>
  .block-container {padding-top: 2rem; max-width: 1280px;}
  [data-testid="stMetric"] {background: rgba(127,127,127,.08); padding: 12px 16px; border-radius: 12px;}
</style>""", unsafe_allow_html=True)


def load(path, default):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, type(default)) else default
    except (OSError, json.JSONDecodeError):
        return default


def days_since(iso):
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 86400
    except (TypeError, ValueError):
        return float("inf")


def secrets_env():
    env = os.environ.copy()
    try:
        for key in SMTP_KEYS:
            if key in st.secrets:
                env[key] = str(st.secrets[key])
    except FileNotFoundError:  # no secrets.toml: fine locally
        pass
    return env


st.title("Job Radar")
c1, c2, c3, _ = st.columns([1.4, 1.6, 1.6, 3])
send_alert = c2.toggle("Email me new roles", value=False, help="Uses SMTP_* settings from env or Streamlit secrets.")
if c1.button("↻ Check job boards", type="primary", use_container_width=True):
    cmd = [sys.executable, str(HERE / "radar.py")] + (["--email"] if send_alert else [])
    with st.spinner("Scanning career boards…"):
        result = subprocess.run(cmd, capture_output=True, text=True, cwd=HERE, timeout=300, env=secrets_env())
        subprocess.run([sys.executable, str(HERE / "build_site.py")], capture_output=True, cwd=HERE, timeout=60)
    (st.success if result.returncode == 0 else st.error)("Scan finished." if result.returncode == 0 else "Scan failed.")
    if (result.stdout + result.stderr).strip():
        with st.expander("Scan log"):
            st.code((result.stdout + result.stderr)[-4000:])
if c3.button("Open full dashboard", use_container_width=True):
    import webbrowser  # browsers block file:// links from a web page, so open it directly
    subprocess.run([sys.executable, str(HERE / "build_site.py")], capture_output=True, cwd=HERE, timeout=60)
    webbrowser.open((HERE / "site" / "index.html").resolve().as_uri())

data = load(JOBS, {})
jobs = data.get("jobs", [])
status = load(STATUS, {})
connections = network.load_connections()
if not jobs:
    st.info("No matches saved yet. Click **Check job boards** to run the first scan.")
    st.stop()

st.caption(f"Updated {data.get('generated_at', '?')[:16].replace('T', ' ')} UTC · {data.get('boards_ok')}/{data.get('boards')} boards · "
           f"{data.get('postings_scanned', 0):,} postings scanned"
           + (f" · {len(connections):,} LinkedIn connections loaded" if connections else
              " · add data/Connections.csv to see who you know"))
for e in data.get("errors", []):
    st.warning(f"{e['company']}: {e['error']}")

with st.sidebar:
    st.header("Filter")
    bands = st.multiselect("Fit", list(BANDS), default=list(BANDS), format_func=BANDS.get)
    sectors = st.multiselect("Sector", list(SECTORS), format_func=SECTORS.get)
    place = st.selectbox("Location", ["Any", "NYC", "Remote US", "US"])
    search = st.text_input("Search title, company, skill")
    only_new = st.checkbox("New in last 3 days")
    warm_only = st.checkbox("Only where I know someone", disabled=not connections)
    hide_done = st.checkbox("Hide passed", value=True)
    sort_by = st.selectbox("Sort", ["Best fit", "Newest found", "Company"])

people_cache = {}


def people(company):
    if company not in people_cache:
        people_cache[company] = network.people_at({"name": company}, connections) if connections else []
    return people_cache[company]


def keep(j):
    hay = f"{j['title']} {j['company']} {' '.join(j['core'] + j['stretch'])}".lower()
    return (j["band"] in bands and (not sectors or j.get("sector") in sectors)
            and (place == "Any" or j.get("place") == place)
            and all(w in hay for w in search.lower().split())
            and (not only_new or days_since(j.get("first_seen")) <= 3)
            and (not warm_only or people(j["company"]))
            and not (hide_done and status.get(j["id"]) == "passed"))


shown = [j for j in jobs if keep(j)]
shown.sort(key={"Newest found": lambda j: j.get("first_seen", ""), "Company": lambda j: j["company"]}.get(
    sort_by, lambda j: j["score"]), reverse=sort_by != "Company")

m = st.columns(4)
m[0].metric("Matches", len(jobs))
m[1].metric("New (3 days)", sum(days_since(j.get("first_seen")) <= 3 for j in jobs))
m[2].metric("Strong", sum(j["band"] == "strong" for j in jobs))
m[3].metric("Applied / interviewing", sum(status.get(j["id"]) in ("applied", "interviewing", "offer") for j in jobs))
st.caption(f"Showing {len(shown)} of {len(jobs)}")

for j in shown[:200]:
    who = people(j["company"])
    new = " · 🆕" if days_since(j.get("first_seen")) <= 3 else ""
    warm = f" · 🤝 {len(who)}" if who else ""
    with st.expander(f"{j['title']}  ·  {j['company']}  ·  {BANDS[j['band']]}{new}{warm}"):
        left, right = st.columns([3.2, 1])
        with left:
            money = f" · ${j['salary_min']:,}–${j['salary_max']:,}" if j.get("salary_min") and j.get("salary_max") else ""
            st.markdown(f"<span style='color:{COLORS[j['band']]};font-weight:700'>{BANDS[j['band']].upper()}</span>"
                        f" · score {j['score']} · {j['place']}{money}"
                        + (f" · ⚠ asks {j['years_required']}+ yrs" if j.get("reach") else "")
                        + (" · ⚠ below pay floor" if j.get("salary_flag") else ""), unsafe_allow_html=True)
            if j["core"]:
                st.markdown("**You've done** · " + " · ".join(j["core"]))
            if j["stretch"]:
                st.markdown("**You'd grow into** · " + " · ".join(j["stretch"]))
            if who:
                st.markdown("**People you know there**")
                for p in who:
                    st.markdown(f"- [{p['name']}]({p['url']}) · {p['position']} · _{p['why']}_")
            st.markdown("**Find someone to ask** · " + " · ".join(
                f"[{o['label']}]({o['url']})" for o in network.outreach_links(j["company"], j["title"])))
            st.text_area("Outreach note", network.draft_note(j, who[0] if who else None), key=f"note-{j['id']}", height=110)
            with st.expander("Job description"):
                st.write(j.get("body") or "No description provided.")
        with right:
            st.link_button("Apply ↗", j.get("apply_url") or j["url"], type="primary", use_container_width=True)
            st.link_button("View posting", j["url"], use_container_width=True)
            cur = status.get(j["id"], "—")
            sel = st.selectbox("Status", STAGES, index=STAGES.index(cur) if cur in STAGES else 0, key=f"s-{j['id']}")
            if sel != cur:
                status[j["id"]] = sel
                STATUS.write_text(json.dumps(status, indent=1))
                st.rerun()
