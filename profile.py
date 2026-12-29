"""
Scoring profile. This is the only file you need to edit regularly.
Format for skill dictionaries:  "human label": (regex, weight)
Every regex is matched case-insensitively against lower-cased text.
"""

# ------------------------------------------------------------------ titles
# A posting's TITLE must match one of these, or it's ignored entirely.
TITLE_INCLUDE = [
    r"data scien", r"applied scien", r"research scien", r"research engineer",
    r"machine learning", r"\bml\b", r"\bai\b", r"\bllm\b", r"quantitative", r"\bquant\b",
    r"data strateg", r"data sourc", r"data analy", r"analytics", r"decision scien",
    r"data engineer", r"applied data", r"member of technical staff", r"\bmts\b",
    r"forward.deployed", r"\bdata (product|partnerships|acquisition)",
    r"investment data", r"alternative data", r"\bfraud\b", r"\brisk (data|scien|model|analy)",
    r"\bevals?\b", r"evaluation", r"model quality", r"modeling",
]

# Title-only exclusions. These used to be checked against the description too,
# which silently dropped good roles ("reports to the Head of Data…").
TITLE_EXCLUDE = [
    # seniority above target (MTS survives the "staff" rule on purpose)
    r"\bprincipal\b", r"\bdistinguished\b", r"(?<!technical )\bstaff\b", r"\bdirector\b",
    r"\bvp\b|vice president", r"\bhead of\b", r"\bchief\b", r"\blead\b.*\bmanager\b",
    r"\bmanager\b", r"\bmanaging\b",
    # early-career programmes
    r"\bintern\b", r"internship", r"co-?op\b", r"new grad", r"\bphd resident",
    # go-to-market / non-technical functions that sneak in through "AI"
    r"account executive", r"\bsdr\b", r"\bbdr\b", r"pre-?sales", r"\bsales\b",
    r"recruit", r"talent", r"counsel", r"\blegal\b", r"attorney", r"marketing",
    r"designer", r"customer success", r"\bsupport\b", r"partnerships manager",
    # engineering specialties far from your stack
    r"\bc\+\+", r"\bkdb\b", r"low.?latency", r"\bfpga\b", r"kernel", r"compiler",
    r"hardware", r"firmware", r"silicon", r"front.?end", r"\bios\b", r"android",
    r"site reliability", r"\bsre\b", r"devops", r"security engineer", r"network engineer",
    r"security analyst", r"offensive security", r"cyber", r"penetration", r"detection (&|and) response",
    r"infrastructure engineer",
]

# Banks and asset managers use rank titles for individual contributors
# ("Vice President, Data Science", "Senior Manager, Data Scientist" at Capital One).
# For these sectors the words below are ignored before TITLE_EXCLUDE is applied.
RANK_TITLE_SECTORS = {"finance"}
BANK_RANK_TITLES = r"\b(senior |sr\.? )?(vice president|avp|vp|manager)\b"

# Description-level exclusions: only things that unambiguously disqualify.
BODY_EXCLUDE = [
    r"carry (a|an) (revenue )?quota", r"quota.carrying",
    r"ph\.?d\.? (is )?required", r"must have a ph\.?d",
]

# --------------------------------------------------------------- experience
# Used to flag roles that ask for much more experience than you have.
# Set this to your real number of years of full-time experience.
MY_YEARS_EXPERIENCE = 4
# A role asking for more than MY_YEARS + REACH_MARGIN years is labelled a reach
# (it is kept, scored lower, and shown with a warning — not hidden).
REACH_MARGIN = 2
REACH_PENALTY = 3

# ----------------------------------------------------------------- skills
# Ground you've actually covered. Drives the "strong" band.
CORE = {
    "fraud / AML":        (r"fraud|anti-?money|\baml\b", 4),
    "transaction data":   (r"transaction", 3),
    "payments":           (r"payments?\b", 2),
    "risk":               (r"\brisk\b", 2),
    "anomaly detection":  (r"anomal", 3),
    "segmentation":       (r"segmentation|customer analytics", 3),
    "LLM work":           (r"\bllms?\b|large language model", 4),
    "generative AI":      (r"generative ai|gen ?ai", 3),
    "agents":             (r"\bagent(ic|s)?\b", 4),
    "RAG":                (r"\brag\b|retrieval.augmented", 3),
    "NLP":                (r"\bnlp\b|natural language", 3),
    "unstructured text":  (r"unstructured", 3),
    "data quality":       (r"data quality|data reliabilit", 3),
    "pipelines":          (r"data pipelines?|\betl\b", 2),
    "alt / vendor data":  (r"alternative data|alt.data|data sourcing|vendor data|third.party data", 4),
    "feature engineering":(r"feature engineering", 2),
    "classification":     (r"classification|supervised learning", 2),
    "stakeholders":       (r"stakeholder|cross.functional", 1),
    "python":             (r"\bpython\b", 1),
    "sql":                (r"\bsql\b", 1),
    "snowflake/spark":    (r"snowflake|\bspark\b", 1),
    "statistical modeling": (r"statistical model|statistical analysis|regression", 2),
}

# Directions you want to grow. Desirable, and they mark a role as a stretch.
STRETCH = {
    "experimentation":    (r"experiment(ation)?|a/b test", 3),
    "causal inference":   (r"causal inference|difference.in.difference|quasi.experiment", 3),
    "post-training":      (r"post.?training|rlhf|reward model|preference data", 3),
    "synthetic data":     (r"synthetic data", 3),
    "benchmarks":         (r"benchmark", 2),
    # Your favourite direction (AI evaluation / applied research) weighs most.
    "evals":              (r"\bevals?\b|eval(uation)?s? (design|framework|system|harness|pipeline)|"
                           r"(model|llm|agent|ai) evaluation", 4),
    "model quality":      (r"model quality|failure (analysis|modes?)|error analysis|red.?team", 3),
    "agent evaluation":   (r"agent (evaluation|quality|reliability)|evaluat\w+ (ai )?agents", 3),
    "pricing":            (r"\bpricing\b", 2),
    "portfolio math":     (r"portfolio construction|sharpe|factor model", 2),
    "alpha research":     (r"alpha (research|generation|signal)|systematic (trading|strateg)", 2),
    "product analytics":  (r"product analytics|instrumentation", 2),
    "time series":        (r"forecasting|time series", 2),
    "customer-facing AI": (r"forward.deployed|deploy(ing)? (llms?|ai|models?) (with|for) customers", 2),
}

# Title patterns that make a role a weaker fit without ruling it out.
# Generic software-engineering roles score lower than data / ML roles.
TITLE_PENALTY = {
    r"software engineer|\bswe\b|backend|back-end|full.?stack|platform engineer": 6,
    r"\bsenior\b|\bsr\.?\b": 0,   # raise to 2-3 if senior roles crowd the list
}

# A skill found in the TITLE counts this many extra times its weight:
# "Data Scientist, Fraud" is much stronger evidence than "fraud" on page 3.
TITLE_HIT_MULTIPLIER = 1

# ---------------------------------------------------------------- location
# Preferred locations get a bonus and a "NYC" tag; other accepted ones are kept.
PREFERRED_LOCATIONS = [r"new york", r"\bnyc\b", r"brooklyn", r"jersey city"]
PREFERRED_BONUS = 2
# Accept remote roles open to the US, and (set False to turn off) any US office.
ACCEPT_REMOTE_US = True
ACCEPT_ANY_US_OFFICE = True
US_MARKERS = [
    r"united states", r"\busa?\b", r"\bu\.s\.", r", (al|ak|az|ar|ca|co|ct|dc|de|fl|ga|hi|id|il|in|ia|ks|ky|la|"
    r"me|md|ma|mi|mn|ms|mo|mt|ne|nv|nh|nj|nm|ny|nc|nd|oh|ok|or|pa|ri|sc|sd|tn|tx|ut|vt|va|wa|wv|wi|wy)\b",
    r"san francisco|seattle|boston|chicago|austin|los angeles|denver|miami|palo alto|mountain view|"
    r"menlo park|washington|atlanta|philadelphia|salt lake|houston|dallas|stamford|greenwich",
    r"north america|\bsf\b|bay area|silicon valley|mclean|richmond|plano|wilmington|charlotte|"
    r"jersey|pittsburgh|columbus|tampa|phoenix|minneapolis|detroit|raleigh|nashville|st\.? louis",
]
NON_US_MARKERS = [
    r"canada|toronto|vancouver|montreal|london|\buk\b|united kingdom|ireland|dublin|europe|emea|"
    r"germany|berlin|munich|france|paris|amsterdam|netherlands|spain|madrid|switzerland|zurich|"
    r"india|bangalore|bengaluru|hyderabad|singapore|hong kong|tokyo|japan|sydney|australia|"
    r"brazil|são paulo|sao paulo|mexico|poland|warsaw|tel aviv|israel|apac|latam|korea|seoul",
]

# --------------------------------------------------------------- workday
# Workday boards (banks, card networks, asset managers) can't list every job
# with its description, so the radar searches them with these keywords.
WORKDAY_SEARCHES = ["data scientist", "machine learning", "applied scientist", "quantitative",
                    "analytics", "artificial intelligence", "fraud", "data engineer"]
WORKDAY_MAX_PAGES = 5           # × 20 results per search

# ----------------------------------------------------------- pay & bands
SALARY_FLOOR = 180_000      # flagged (not hidden) if the TOP of the posted range is below this
STRONG_AT = 18
WORTH_AT = 11
STRETCH_MIN = 5             # stretch-skill points needed to call a role a stretch (≈ two growth skills)

# ----------------------------------------------------------------- network
# Used to build "get an in" links and to rank your LinkedIn connections.
NETWORK = {
    "schools": ["Columbia University", "Barnard College"],
    "past_companies": ["JPMorgan Chase"],
    # Export from LinkedIn: Settings → Data privacy → Get a copy of your data →
    # Connections. Save the CSV here. It is git-ignored and never published.
    "connections_csv": "data/Connections.csv",
}

# Your first name, used to sign drafted outreach notes. Leave blank to fill in by hand.
MY_NAME = ""
# One line on who you are, used in drafted outreach notes.
MY_PITCH = ("I'm a data scientist who has built fraud and transaction models at JPMorgan "
            "and LLM/agent tooling over unstructured data")
