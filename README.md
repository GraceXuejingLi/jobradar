# Job Radar

Watches ~230 career boards across AI labs and agentic startups, fintech, banks
and asset managers, big tech, and hedge funds and trading firms. It scores
every opening against your experience and growth goals and emails you when a
matching role appears. It also publishes a daily dashboard where you can apply
in one click, see who you know at the company, and copy a ready-to-send
outreach note.

```
 GitHub Action (5×/day)        data/seen.json      site/index.html  →  GitHub Pages
 radar.py ─ scan 230 boards ──▶ remembers roles ──▶ build_site.py   →  your dashboard URL
          └─ new matches ─────▶ email alert with Apply + "find an intro" links
```

## What you get

- **Strong / Stretch / Worth a look.** *Strong* means the role is mostly
  built on things you've done (fraud, transactions, LLM agents, alt data…).
  *Stretch* means it leans on directions you want to grow into (evals,
  post-training, experimentation, alpha research…) or asks for more years than
  you have. Every card shows exactly which skills matched.
- **Apply button.** Goes straight to the application form where the job board
  allows it (Lever `/apply`, Ashby `/application`), otherwise to the posting.
  After you click it, the dashboard asks whether to mark the role *Applied*.
- **Get an in.** For every role:
  - people you already know there, ranked hiring-manager → teammate → recruiter
    (from your LinkedIn export, see below);
  - one-click LinkedIn searches for 2nd-degree connections, Columbia and
    Barnard alumni, ex-JPMorgan colleagues, the team and its recruiters;
  - recent "we're hiring" posts from people at the company. Whoever posted
    one is usually the best person to message.
- **Copy outreach note.** A short, specific note built from the role and your
  matching experience.
- **Pipeline.** Saved → Reaching out → Applied → Interviewing → Offer, kept in
  your browser. Export it to move between devices.

## Launch it (about 15 minutes, free)

1. **Create a GitHub repo** and push this folder.

   ```bash
   cd jobradar && git init && git add . && git commit -m "Job Radar"
   git branch -M main
   git remote add origin https://github.com/<you>/jobradar.git
   git push -u origin main
   ```

2. **Turn on Pages.** In the repo, go to Settings → Pages → Source and choose
   **GitHub Actions**.
3. **Add email alerts** (optional, recommended). In the repo, go to Settings →
   Secrets and variables → Actions → New repository secret, and add:

   | Secret          | Gmail example                                 |
   |-----------------|-----------------------------------------------|
   | `SMTP_HOST`     | `smtp.gmail.com`                              |
   | `SMTP_PORT`     | `587`                                         |
   | `SMTP_USER`     | your Gmail address                            |
   | `SMTP_PASSWORD` | a Gmail **app password** (Google Account → Security → 2-Step Verification → App passwords), not your normal password |
   | `ALERT_EMAIL_TO`| where alerts should go                        |

4. **Run it once.** Go to Actions → Job Radar → Run workflow. When it
   finishes, your dashboard is at `https://<you>.github.io/jobradar/`.
   Bookmark it, or add it to your phone's home screen.

From then on it runs at about 7am, 10am, 1pm, 4pm and 7pm New York time. Each
run emails only roles you haven't been alerted about before. The very first
run records what's already open without emailing, so you don't get 300 alerts.

**Privacy.** A GitHub Pages site is reachable by anyone who has the link (it
asks search engines not to index it). The page contains only public job
postings and your skill labels. Your connections and pipeline never leave
your browser. If you'd rather not publish at all, delete the last three
steps of `.github/workflows/radar.yml`. You'll still get the emails, and can
build the dashboard locally.

## See your connections on every role

1. On LinkedIn, go to Me → Settings & Privacy → Data privacy → Get a copy of
   your data. Pick **Connections**. The file arrives by email in ~10 minutes.
2. Open the dashboard → **Network** tab → choose `Connections.csv`.

The file is read inside your browser and stored only on that device. To have
alert emails name people you know too, add the file as a secret:
`base64 -i Connections.csv | pbcopy`, then paste it into a secret called
`LINKEDIN_CONNECTIONS_B64`. It is used for emails only, never published.
Re-export every month or two as your network grows.

## Run locally

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python radar.py                 # scan (prints new matches)
python build_site.py --open     # build and open the dashboard
streamlit run app.py            # optional: local control panel
python -m pytest -q             # tests
```

Put `Connections.csv` in `data/` and the local Streamlit app and emails will
use it.

## Tune it

Everything about *you* is in `profile.py`:

| Setting | What it does |
|---|---|
| `CORE` / `STRETCH` | skills you have / want, with weights. A skill in the job **title** counts double. |
| `TITLE_INCLUDE` / `TITLE_EXCLUDE` | which job titles are considered at all |
| `TITLE_PENALTY` | weaker-fit titles (generic SWE) that stay visible but rank lower |
| `MY_YEARS_EXPERIENCE` | roles asking for more than this + 2 years are marked "asks N+ yrs" |
| `PREFERRED_LOCATIONS`, `ACCEPT_REMOTE_US`, `ACCEPT_ANY_US_OFFICE` | NYC gets a bonus; set the others to `False` to go NYC-only |
| `SALARY_FLOOR` | roles whose top of range is below this get a warning |
| `STRONG_AT`, `WORTH_AT`, `STRETCH_MIN` | band thresholds. Too much noise? Raise them. |
| `NETWORK`, `MY_NAME`, `MY_PITCH` | schools / past employers for intro searches, and your outreach note |

Skills that appear in most of a company's postings ("LLM" at an AI lab, "risk"
at a fraud vendor) count half at that company, so boilerplate doesn't inflate
scores.

## Add a company

Companies are in `config.yaml`. The easiest way is to open the company's
careers page, click into any job, and copy the job board's address from your
browser. Then add one line:

```yaml
  - {name: Visa, board: https://visa.wd5.myworkdayjobs.com/Visa, sector: finance}
```

Readable boards are addresses containing `greenhouse.io`, `lever.co`,
`ashbyhq.com`, `myworkdayjobs.com` or `smartrecruiters.com`. Check one first:

```bash
python radar.py --find "Visa" https://visa.wd5.myworkdayjobs.com/Visa
python radar.py --find "Hebbia" hebbia hebbia-ai     # or guess slugs
```

Sectors: `ai`, `fintech`, `startup`, `tech`, `finance` (banks, card networks,
asset managers) and `investing` (funds, trading, VC, alt data). In `finance`,
bank titles like "Vice President" or "Senior Manager, Data Scientist" are
treated as the mid-level individual roles they usually are there.

A newly added company's existing roles are recorded quietly. You're only
emailed about roles it posts after that, plus any posted in the last few days
(they also appear under **New**).

Workday boards can't list every job with its description, so the radar
searches them with the keywords in `WORKDAY_SEARCHES` (`profile.py`). It
fetches each description once and caches it in `data/details_cache.json`.

Firms with fully custom sites (Citadel, Two Sigma, HRT, Goldman Sachs, …) have
no readable feed. They're listed under `manual:` and appear in the dashboard's
Companies tab with careers and "hiring posts" links to check weekly. The
Companies tab also flags boards that suddenly show zero openings, which
usually means the company switched job systems.

## What it doesn't do

It reads public Greenhouse, Lever, Ashby, Workday and SmartRecruiters job feeds. It does not log in to
LinkedIn, scrape profiles, or watch people's posts automatically; LinkedIn's
terms forbid that. The "hiring posts" and people links open LinkedIn's own
search in your logged-in browser instead. For person-level alerts, follow the
companies on LinkedIn and turn on job alerts there too. Always confirm details
on the employer's posting before applying.
