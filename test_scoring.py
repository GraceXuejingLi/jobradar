"""Tests for scoring, parsing and alert state.  Run:  python -m pytest -q   (or  python test_scoring.py)"""
import json

import network
import radar


def job(title, body="", locations=("New York, NY",), **kw):
    return {"id": kw.pop("id", title), "title": title, "locations": list(locations), "remote": kw.pop("remote", None),
            "url": "u", "apply_url": "u", "posted": "", "body": body,
            "salary_min": kw.pop("salary_min", None), "salary_max": kw.pop("salary_max", None), **kw}


RISK = "transaction risk, fraud, anomaly detection, payments, unstructured text, feature engineering, python snowflake"
POST_TRAINING = ("synthetic data pipelines, evaluation design, benchmark, reward model, preference data, "
                 "experimentation, statistical reasoning, LLM, python")


# ------------------------------------------------------------------ scoring

def test_core_fit_is_strong():
    s = radar.score(job("Data Scientist, Fraud & Risk", RISK))
    assert s and s["band"] == "strong" and "fraud / AML" in s["core"]


def test_growth_role_is_stretch():
    s = radar.score(job("Research Engineer, Post-Training Data", POST_TRAINING, locations=["Remote - US"]))
    assert s and s["band"] == "stretch" and {"post-training", "synthetic data"} <= set(s["stretch"])


def test_title_filters():
    assert radar.score(job("Marketing Manager", RISK)) is None                      # not a data title
    assert radar.score(job("AI Solutions Engineer, Sales", RISK)) is None           # GTM
    assert radar.score(job("Senior C++ Developer, Low Latency", RISK)) is None      # off-stack
    assert radar.score(job("Data Science Intern", RISK)) is None
    assert radar.score(job("Member of Technical Staff, Fraud", RISK))               # MTS survives "staff"
    assert radar.score(job("Staff Data Scientist", RISK)) is None


def test_description_mentions_do_not_disqualify():
    # v1 dropped these because "head of" / "low-latency" appeared anywhere in the body.
    body = RISK + " You will report to the Head of Data. Our low-latency platform serves C++ teams."
    assert radar.score(job("Data Scientist, Risk", body))
    assert radar.score(job("Data Scientist, Risk", RISK + " You will carry a quota.")) is None


def test_location_rules():
    assert radar.score(job("Data Scientist, Risk", RISK, locations=["London, UK"])) is None
    assert radar.score(job("Data Scientist, Risk", RISK, locations=["Remote (Canada)"])) is None
    assert radar.score(job("Data Scientist, Risk", RISK, locations=["Remote (US)"]))["place"] == "Remote US"
    assert radar.score(job("Data Scientist, Risk", RISK, locations=["London", "New York"]))["place"] == "NYC"
    assert radar.score(job("Data Scientist, Risk", RISK, locations=["San Francisco, CA"]))["place"] == "US"
    assert radar.score(job("Data Scientist, Risk", RISK, locations=["Bengaluru, IN"])) is None


def test_reach_roles_are_kept_but_flagged():
    s = radar.score(job("Data Scientist, Fraud", RISK + " 10+ years of experience in machine learning"))
    assert s and s["reach"] and s["years_required"] == 10 and s["band"] == "stretch"


def test_boilerplate_skills_count_half():
    plain = radar.score(job("Data Scientist", RISK))
    discounted = radar.score(job("Data Scientist", RISK), boilerplate=frozenset({"fraud / AML", "risk"}))
    assert discounted["score"] < plain["score"]


def test_boilerplate_detection():
    jobs = [job(f"Role {i}", "we build LLM agents") for i in range(10)]
    assert {"LLM work", "agents"} <= radar.boilerplate_skills(jobs)


# ------------------------------------------------------------------ parsing

def test_salary_parsing():
    assert radar.salary_from_text("The range is $235,000 - $376,000 plus equity") == (235000, 376000)
    assert radar.salary_from_text("$180K–$220K base") == (180000, 220000)
    assert radar.salary_from_text("$45 per hour") == (None, None)
    assert radar.salary_from_text("no pay info") == (None, None)


def test_salary_floor_uses_top_of_range():
    assert radar.score(job("Data Scientist, Risk", RISK, salary_min=150000, salary_max=200000))["salary_flag"] is False
    assert radar.score(job("Data Scientist, Risk", RISK, salary_min=120000, salary_max=160000))["salary_flag"] is True


def test_years_required():
    assert radar.years_required("3+ years of experience with python; 5+ years experience preferred") == 3
    assert radar.years_required("founded 10 years ago") is None


def test_dedupe_merges_locations_and_prefers_nyc():
    a = {**radar.score(job("Data Scientist, Risk", RISK, id="a", locations=["San Francisco, CA"])), "company": "X"}
    b = {**radar.score(job("Data Scientist - Risk", RISK, id="b", locations=["New York, NY"])), "company": "X"}
    (m,) = radar.dedupe([a, b])
    assert m["ids"] == ["a", "b"] and m["place"] == "NYC" and len(m["locations"]) == 2


# ------------------------------------------------------------------ network

def test_company_matching():
    keys = network.company_keys({"name": "AQR"})
    assert network.norm_company("AQR Capital Management, LLC") in keys
    assert network.norm_company("Sierra Club") not in network.company_keys({"name": "Sierra"})
    assert network.norm_company("TripActions") in network.company_keys({"name": "Navan", "aliases": ["TripActions"]})


def test_linkedin_export_parsing_and_ranking():
    csv = ("Notes:\n\"Some emails may be missing.\"\n\n"
           "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
           "Alex,Kim,https://linkedin.com/in/a,,Ramp,\"Head of Data Science\",01 Mar 2025\n"
           "Sam,Lee,https://linkedin.com/in/s,,Ramp,Technical Recruiter,01 Mar 2025\n"
           "Jo,Park,https://linkedin.com/in/j,,Brex,Engineer,01 Mar 2025\n")
    people = network.people_at({"name": "Ramp"}, network.parse_connections(csv))
    assert [p["name"] for p in people] == ["Alex Kim", "Sam Lee"]
    assert people[0]["why"] == "likely hiring manager"


def test_outreach_links_and_note():
    links = network.outreach_links("Ramp", "Data Scientist, Risk")
    assert links[0]["url"].startswith("https://www.linkedin.com/search/results/people/")
    assert any("alumni" in l["label"] for l in links)
    note = network.draft_note({"company": "Ramp", "title": "Data Scientist", "core": ["fraud / AML"]})
    assert "Ramp" in note and len(note) < 600


# ------------------------------------------------------------------ alert state

def test_first_run_seeds_quietly_then_alerts_once(tmp_path, monkeypatch):
    monkeypatch.setattr(radar, "STORE", tmp_path / "seen.json")
    monkeypatch.setattr(radar, "OUT", tmp_path / "jobs.json")
    monkeypatch.setattr(radar, "CACHE", tmp_path / "cache.json")
    monkeypatch.setattr(radar, "DATA", tmp_path)
    monkeypatch.setattr(radar, "HERE", tmp_path)
    board = [job("Data Scientist, Fraud", RISK, id="1")]
    monkeypatch.setitem(radar.FETCHERS, "fake", lambda slug: iter([dict(j) for j in board]))
    cfg = {"companies": [{"name": "Acme", "ats": "fake", "slug": "acme", "sector": "fintech"}]}
    sent = []
    monkeypatch.setattr(radar, "send_email_alert", lambda jobs: sent.append([j["id"] for j in jobs]))

    first = radar.run(cfg, email_alert=True, quiet=True)
    assert first["jobs"] and not first["jobs"][0]["is_new"] and sent == []          # seeded, no email

    board.append(job("Data Scientist, Payments Risk", RISK, id="2"))
    second = radar.run(cfg, email_alert=True, quiet=True)
    assert sent == [["2"]] and [j["id"] for j in second["jobs"] if j["is_new"]] == ["2"]

    radar.run(cfg, email_alert=True, quiet=True)
    assert len(sent) == 1                                                             # never re-alerted


def test_failed_email_retries_next_run(tmp_path, monkeypatch):
    for name in ("STORE", "OUT", "CACHE"):
        monkeypatch.setattr(radar, name, tmp_path / f"{name}.json")
    monkeypatch.setattr(radar, "DATA", tmp_path)
    monkeypatch.setattr(radar, "HERE", tmp_path)
    (tmp_path / "STORE.json").write_text('{"board:fake:acme": "2026-01-01"}')  # not a first run
    monkeypatch.setitem(radar.FETCHERS, "fake", lambda slug: iter([job("Data Scientist, Fraud", RISK, id="9")]))
    cfg = {"companies": [{"name": "Acme", "ats": "fake", "slug": "acme"}]}

    def boom(jobs):
        raise OSError("smtp down")
    monkeypatch.setattr(radar, "send_email_alert", boom)
    radar.run(cfg, email_alert=True, quiet=True)
    assert "9" not in json.loads((tmp_path / "STORE.json").read_text())


def test_newly_added_board_seeds_quietly(tmp_path, monkeypatch):
    for name in ("STORE", "OUT", "CACHE"):
        monkeypatch.setattr(radar, name, tmp_path / f"{name}.json")
    monkeypatch.setattr(radar, "DATA", tmp_path)
    monkeypatch.setattr(radar, "HERE", tmp_path)
    boards = {"acme": [job("Data Scientist, Fraud", RISK, id="gh:acme:1")],
              "beta": [job("Data Scientist, Payments Risk", RISK, id="gh:beta:1")]}
    monkeypatch.setitem(radar.FETCHERS, "fake", lambda slug: iter([dict(j) for j in boards[slug]]))
    sent = []
    monkeypatch.setattr(radar, "send_email_alert", lambda jobs: sent.append([j["id"] for j in jobs]))
    acme = {"name": "Acme", "ats": "fake", "slug": "acme"}
    radar.run({"companies": [acme]}, email_alert=True, quiet=True)            # first run: seed
    beta = {"name": "Beta", "ats": "fake", "slug": "beta"}
    radar.run({"companies": [acme, beta]}, email_alert=True, quiet=True)      # Beta added later
    assert sent == []                                                          # its old roles don't alert
    boards["beta"].append(job("Data Scientist, Credit Risk", RISK, id="gh:beta:2"))
    radar.run({"companies": [acme, beta]}, email_alert=True, quiet=True)
    assert sent == [["gh:beta:2"]]                                             # its next new role does


def test_bank_rank_titles_count_as_individual_roles():
    vp = job("Vice President, Data Scientist - Fraud", RISK)
    assert radar.score(vp) is None                       # VP at a startup = executive
    assert radar.score(vp, sector="finance")             # VP at a bank = mid-level IC
    assert radar.score(job("Senior Manager, Data Scientist", RISK), sector="finance")
    assert radar.score(job("Director, Data Science", RISK), sector="finance") is None


def test_board_urls():
    assert radar.parse_board("https://jobs.ashbyhq.com/ramp") == ("ashby", "ramp")
    assert radar.parse_board("https://job-boards.greenhouse.io/stripe/jobs/123") == ("greenhouse", "stripe")
    assert radar.parse_board("https://jobs.lever.co/wealthfront") == ("lever", "wealthfront")
    assert radar.parse_board("https://capitalone.wd12.myworkdayjobs.com/en-US/Capital_One/job/x") == \
        ("workday", "capitalone.wd12/Capital_One")
    assert radar.parse_board("https://jobs.smartrecruiters.com/Wise") == ("smartrecruiters", "Wise")
    assert radar.parse_board("https://example.com/careers") is None
    assert radar.board_url("workday", "visa.wd5/Visa") == "https://visa.wd5.myworkdayjobs.com/Visa"


def test_config_accepts_board_urls(tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text("companies:\n  - {name: Visa, board: https://visa.wd5.myworkdayjobs.com/Visa, sector: finance}\n")
    (c,) = radar.load_config(cfg)["companies"]
    assert (c["ats"], c["slug"]) == ("workday", "visa.wd5/Visa")


def test_location_aliases():
    assert radar.classify_location(["North America"], None) == "US"
    assert radar.classify_location(["SF Office"], None) == "US"


if __name__ == "__main__":
    import sys
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
