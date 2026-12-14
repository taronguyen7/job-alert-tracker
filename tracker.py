
import json
import urllib.request
import re
from html import unescape
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser

# ==========================================
# LOAD CONFIGURATION
# ==========================================

with open("companies.json") as f:
    companies = json.load(f)

with open("filters.json") as f:
    filters = json.load(f)

try:
    with open("seen_jobs.json") as f:
        seen_jobs = json.load(f)
except FileNotFoundError:
    seen_jobs = {}

now = datetime.now(timezone.utc)
cutoff = now - timedelta(days=14)


# ==========================================
# JOB DESCRIPTION CLEANING
# ==========================================

class HTMLTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def get_text(self):
        return " ".join(self.parts)


def clean_html(value):
    parser = HTMLTextParser()
    parser.feed(value or "")
    return unescape(" ".join(parser.parts))


# ==========================================
# FETCH DATA
# ==========================================

def fetch_json(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "JobAlertTracker/1.0"}
    )

    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


# ==========================================
# RETRIEVE JOBS FROM ATS PLATFORMS
# ==========================================

def get_jobs(company):
    board = company["board"]
    ats = company["ats"]
    jobs = []

    if ats == "greenhouse":
        url = (
            f"https://boards-api.greenhouse.io/v1/"
            f"boards/{board}/jobs?content=true"
        )

        for job in fetch_json(url)["jobs"]:
            jobs.append({
                "id": str(job["id"]),
                "title": job["title"],
                "location": job.get("location", {}).get("name", ""),
                "url": job["absolute_url"],
                "published_at": job.get("first_published"),
                "description": clean_html(job.get("content", ""))
            })

    elif ats == "ashby":
        url = (
            f"https://api.ashbyhq.com/posting-api/"
            f"job-board/{board}"
        )

        for job in fetch_json(url)["jobs"]:
            description = (
                job.get("descriptionHtml")
                or job.get("description")
                or ""
            )

            jobs.append({
                "id": job["jobUrl"],
                "title": job["title"],
                "location": job.get("location", ""),
                "url": job["jobUrl"],
                "published_at": job.get("publishedAt"),
                "description": clean_html(description)
            })

    elif ats == "lever":
        url = (
            f"https://api.lever.co/v0/"
            f"postings/{board}?mode=json"
        )

        for job in fetch_json(url):
            timestamp = job.get("createdAt")

            published = (
                datetime.fromtimestamp(
                    timestamp / 1000,
                    timezone.utc
                ).isoformat()
                if timestamp else None
            )

            description = " ".join([
                job.get("descriptionPlain", ""),
                job.get("additional", "")
            ])

            jobs.append({
                "id": job["id"],
                "title": job["text"],
                "location": job.get("categories", {}).get(
                    "location", ""
                ),
                "url": job["hostedUrl"],
                "published_at": published,
                "description": clean_html(description)
            })

    else:
        raise ValueError(f"Unsupported ATS: {ats}")

    return jobs


# ==========================================
# RELEVANCE KEYWORDS
# ==========================================

TITLE_KEYWORDS = [
    "analyst",
    "analytics",
    "business operations",
    "commercial operations",
    "strategic insights",
    "research associate",
    "strategy associate",
    "revenue operations",
    "sales operations",
    "marketing operations",
    "business planning",
    "customer insights",
    "product operations",
    "growth",
    "financial planning",
    "fp&a",
    "reporting",
    "decision support",
    "market research"
]

TECHNICAL_KEYWORDS = [
    "sql",
    "excel",
    "power bi",
    "looker",
    "tableau",
    "dashboard",
    "data visualization",
    "data cleaning",
    "data transformation",
    "data analysis",
    "data analytics",
    "reporting",
    "kpi",
    "key performance indicator"
]

ANALYTICAL_KEYWORDS = [
    "analyze data",
    "analyzing data",
    "data-driven insights",
    "business insights",
    "performance analysis",
    "trend analysis",
    "variance analysis",
    "quantitative analysis",
    "qualitative analysis",
    "customer behavior",
    "customer segmentation",
    "market research",
    "data modeling",
    "metrics",
    "forecasting",
    "identify trends",
    "business recommendations"
]

BUSINESS_KEYWORDS = [
    "marketing",
    "customer acquisition",
    "lead conversion",
    "customer retention",
    "sales performance",
    "revenue",
    "business operations",
    "sales operations",
    "commercial strategy",
    "business strategy",
    "market trends",
    "customer experience",
    "financial planning",
    "operational performance",
    "supply chain"
]

COMMUNICATION_KEYWORDS = [
    "cross-functional",
    "stakeholders",
    "present findings",
    "communicate insights",
    "business decisions",
    "recommendations",
    "process improvement",
    "collaborate with"
]

EXCLUDED_TITLE_KEYWORDS = [
    "senior",
    "staff",
    "principal",
    "director",
    "manager",
    "head of",
    "vice president",
    "software engineer",
    "engineering intern",
    "mechanical engineer",
    "spacecraft"
]


# ==========================================
# RELEVANCE SCORING
# ==========================================

def score_job(job):
    title = job["title"].lower()
    description = job.get("description", "").lower()

    combined = f"{title} {description}"

    if any(word in title for word in EXCLUDED_TITLE_KEYWORDS):
        return 0, [], "Excluded"

    matched = []

    title_hits = [
        word for word in TITLE_KEYWORDS
        if word in title
    ]

    technical_hits = [
        word for word in TECHNICAL_KEYWORDS
        if word in combined
    ]

    analytical_hits = [
        word for word in ANALYTICAL_KEYWORDS
        if word in combined
    ]

    business_hits = [
        word for word in BUSINESS_KEYWORDS
        if word in combined
    ]

    communication_hits = [
        word for word in COMMUNICATION_KEYWORDS
        if word in combined
    ]

    score = 0

    # Relevant job title
    score += min(len(title_hits) * 5, 20)

    # Technical tools and analytical skills
    score += min(len(technical_hits) * 4, 24)

    # Analytical responsibilities
    score += min(len(analytical_hits) * 4, 24)

    # Business and marketing relevance
    score += min(len(business_hits) * 3, 18)

    # Communication and business decision-making
    score += min(len(communication_hits) * 3, 14)

    matched.extend(title_hits)
    matched.extend(technical_hits)
    matched.extend(analytical_hits)
    matched.extend(business_hits)
    matched.extend(communication_hits)

    score = min(score, 100)

    if score >= 80:
        category = "STRONG MATCH"
    elif score >= 60:
        category = "POTENTIAL MATCH"
    else:
        category = "LOW MATCH"

    return score, sorted(set(matched)), category


# ==========================================
# LOCATION FILTER
# ==========================================

def matches_location(job):
    location = (job["location"] or "").lower()

    return any(
        keyword.lower() in location
        for keyword in filters["locations"]
    )


# ==========================================
# MAIN TRACKER
# ==========================================

matches = []

for company in companies:
    print(f"\nChecking {company['name']}...")

    try:
        jobs = get_jobs(company)

        for job in jobs:

            if not matches_location(job):
                continue

            published = job.get("published_at")

            if not published:
                print(
                    f"Missing posting date: {job['title']}"
                )
                continue

            try:
                published_date = datetime.fromisoformat(
                    published.replace("Z", "+00:00")
                )

                if published_date.tzinfo is None:
                    published_date = published_date.replace(
                        tzinfo=timezone.utc
                    )

                if published_date < cutoff:
                    print(
                        f"Skipping older job: {job['title']}"
                    )
                    continue

            except ValueError:
                print(
                    f"Invalid posting date: {job['title']}"
                )
                continue

            score, reasons, category = score_job(job)

            if score < 60:
                continue

            key = f"{company['name']}:{job['id']}"

            if key not in seen_jobs:
                seen_jobs[key] = {
                    "first_seen": now.isoformat(),
                    "published_at": published
                }
                status = "FIRST DETECTED"
            else:
                status = "PREVIOUSLY SEEN"

            job["company"] = company["name"]
            job["score"] = score
            job["category"] = category
            job["matched_keywords"] = reasons
            job["status"] = status
            job["first_seen"] = seen_jobs[key]["first_seen"]

            matches.append(job)

    except Exception as error:
        print(
            f"Error checking {company['name']}: {error}"
        )


# ==========================================
# SAVE JOB HISTORY
# ==========================================

with open("seen_jobs.json", "w") as f:
    json.dump(seen_jobs, f, indent=2)


# ==========================================
# DISPLAY RESULTS
# ==========================================

matches.sort(
    key=lambda job: job["score"],
    reverse=True
)

print(
    f"\nFound {len(matches)} relevant jobs "
    f"posted within 14 days.\n"
)

for job in matches:
    print("=" * 60)
    print(f"COMPANY: {job['company']}")
    print(f"TITLE: {job['title']}")
    print(f"LOCATION: {job['location']}")
    print(f"RELEVANCE SCORE: {job['score']}/100")
    print(f"CATEGORY: {job['category']}")
    print(f"POSTED: {job['published_at']}")
    print(f"FIRST DETECTED: {job['first_seen']}")
    print(f"STATUS: {job['status']}")
    print(
        f"MATCHING SKILLS: "
        f"{', '.join(job['matched_keywords'])}"
    )
    print(f"APPLICATION: {job['url']}")
