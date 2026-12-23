#!/usr/bin/env python3
"""
Build the dashboard: data/jobs.json  →  site/index.html (one self-contained page).

    python build_site.py          # build
    python build_site.py --open   # build and open it in your browser

Personal data stays out of the page: your pipeline status and LinkedIn
connections are stored in your own browser, never in the published file.
"""
import argparse
import json
import re
import webbrowser
from pathlib import Path

import profile as P
import network
import radar

HERE = Path(__file__).parent
TEMPLATE = HERE / "templates" / "dashboard.html"
SITE = HERE / "site"


def _short(name):
    """'Citadel / Citadel Securities' → 'Citadel'; 'Balyasny (BAM)' → 'Balyasny'."""
    return re.split(r"\s*[/(]", name)[0].strip()


def build(data_path=radar.OUT, out_dir=SITE):
    data = json.loads(Path(data_path).read_text())
    if isinstance(data, list):  # v1 format: a bare list of jobs
        raise SystemExit("data/jobs.json is from the old version. Run `python radar.py` first.")
    for j in data["jobs"]:
        j["outreach"] = network.outreach_links(j["company"], j["title"])
        j.pop("core_pts", None), j.pop("stretch_pts", None)
    data["outreach"] = {c["name"]: network.hiring_posts_link(_short(c["name"]))
                        for c in data["companies"] + data["manual"]}
    data["suffixes"] = sorted(network._SUFFIXES)
    data["profile"] = {"name": P.MY_NAME, "pitch": P.MY_PITCH, "schools": P.NETWORK.get("schools", [])}

    blob = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    blob = blob.replace("</", "<\\/").replace("<!--", "<\\!--")  # safe inside <script>
    page = TEMPLATE.read_text().replace("__DATA__", blob)

    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "index.html"
    out.write_text(page)
    (out_dir / ".nojekyll").write_text("")
    print(f"dashboard → {out}  ({len(data['jobs'])} roles, {out.stat().st_size // 1024} KB)")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--open", action="store_true", help="open the dashboard in your browser")
    a = ap.parse_args()
    path = build()
    if a.open:
        webbrowser.open(path.resolve().as_uri())
