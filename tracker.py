
import json
import urllib.request
import urllib.error
import re
import time

from html import unescape
from html.parser import HTMLParser
from datetime import datetime, timezone, timedelta


# ==========================================
# CONFIGURATION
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

MAX_AGE_DAYS = 30
MIN_SCORE = 40

cutoff = now - timedelta(days=MAX_AGE_DAYS)


# ==========================================
# CLEAN JOB DESCRIPTIONS
# ==========================================

class HTMLTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def clean_html(value):
    parser = HTMLTextParser()
    parser.feed(unescape(value or ""))
    return " ".join(parser.parts)


# ==========================================
# FETCH DATA WITH AUTOMATIC RETRIES
# ==========================================

def fetch_json(url):
    for attempt in range(3):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "JobAlertTracker/1.0"
                }
            )

            with urllib.request.urlopen(
                request, timeout=30
            ) as response:
                return json.load(response)

        except urllib.error.HTTPError as error:
            if error.code not in [429, 500, 502, 503, 504]:
                raise

            if attempt == 2:
                raise

            print(f"Temporary HTTP error {error.code}. Retrying...")
            time.sleep(2 ** (attempt + 1))

        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise

            print("Connection error. Retrying...")
            time.sleep(2 ** (attempt + 1))


# ==========================================
# RETRIEVE JOBS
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
                "description": clean_html(job.get("content", "")),
                "date_source": "First published"
            })

    elif ats == "ashby":
        url = (
            f"https://api.ashbyhq.com/posting-api/"
            f"job-board/{board}"
        )

        for job in fetch_json(url)["jobs"]:
            description = (
                job.get("descriptionPlain")
                or job.get("descriptionHtml")
                or job.get("description")
                or ""
            )

            jobs.append({
                "id": job["jobUrl"],
                "title": job["title"],
                "location": job.get("location", ""),
                "url": job["jobUrl"],
                "published_at": job.get("publishedAt"),
                "description": clean_html(description),
                "date_source": "Publication date"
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

            description_parts = [
                job.get("descriptionPlain") or "",
                job.get("additionalPlain")
                or job.get("additional")
                or ""
            ]

            for section in job.get("lists", []):
                description_parts.append(
                    section.get("text") or ""
                )
                description_parts.append(
                    section.get("content") or ""
                )

            jobs.append({
                "id": job["id"],
                "title": job["text"],
                "location": job.get("categories", {}).get(
                    "location", ""
                ),
                "url": job["hostedUrl"],
                "published_at": published,
                "description": clean_html(
                    " ".join(description_parts)
                ),
                "date_source": "Creation date"
            })

    else:
        raise ValueError(f"Unsupported ATS: {ats}")

    return jobs


# ==========================================
# JOB TITLE KEYWORDS
# ==========================================

DIRECT_TITLE_KEYWORDS = [
    "data analyst",
    "business analyst",
    "marketing analyst",
    "business intelligence",
    "analytics analyst",
    "marketing analytics",
    "data analytics",
    "business analytics",
    "reporting analyst",
    "research analyst",
    "research associate",
    "market research",
    "strategic insights",
    "insights analyst",
    "customer insights",
    "consumer insights",
    "sales operations",
    "revenue operations",
    "revops",
    "business operations",
    "commercial operations",
    "marketing operations",
    "product operations",
    "operations analyst",
    "strategy analyst",
    "strategy associate",
    "commercial analyst",
    "financial analyst",
    "financial planning",
    "fp&a",
    "supply chain analyst",
    "inventory analyst",
    "procurement analyst",
    "growth analyst",
    "product analyst",
    "performance analyst",
    "sales analyst",
    "decision support",
    "business planning",
    "revenue associate",
    "commercial strategy",
    "business strategy",
    "finance intern",
    "marketing intern",
    "finance & accounting",
    "content marketing",
    "inventory and procurement"
]

TITLE_KEYWORDS = [
    "analyst",
    "analytics",
    "research",
    "insights",
    "reporting",
    "operations",
    "strategy",
    "associate",
    "specialist",
    "intern",
    "coordinator",
    "new graduate",
    "early career"
]


# ==========================================
# RESUME-BASED KEYWORDS
# ==========================================

TECHNICAL_KEYWORDS = [
    "sql",
    "excel",
    "power bi",
    "looker",
    "looker studio",
    "tableau",
    "dashboard",
    "dashboards",
    "data visualization",
    "data cleaning",
    "data transformation",
    "data analysis",
    "data analytics",
    "reporting",
    "kpi",
    "kpis",
    "pivot tables",
    "spreadsheets",
    "business intelligence",
    "large datasets"
]

ANALYTICAL_KEYWORDS = [
    "analyze data",
    "analyzing data",
    "data analysis",
    "analyze",
    "analysis",
    "analytical skills",
    "data-driven insights",
    "business insights",
    "performance analysis",
    "trend analysis",
    "variance analysis",
    "quantitative analysis",
    "customer behavior",
    "customer segmentation",
    "market research",
    "data modeling",
    "metrics",
    "forecasting",
    "identify trends",
    "business recommendations",
    "data management",
    "data quality",
    "performance metrics"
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
    "supply chain",
    "go-to-market",
    "process improvement",
    "campaign performance"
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
    "sr",
    "staff",
    "principal",
    "director",
    "manager",
    "head of",
    "vice president",
    "vp",
    "chief",
    "software engineer",
    "engineering intern",
    "mechanical engineer",
    "electrical engineer",
    "hardware engineer",
    "spacecraft",
    "technician",
    "attorney",
    "legal counsel"
]


# ==========================================
# KEYWORD MATCHING
# ==========================================

def contains_keyword(text, keyword):
    pattern = (
        r"(?<!\w)"
        + re.escape(keyword.lower())
        + r"(?!\w)"
    )

    return bool(re.search(pattern, text.lower()))


def find_keywords(text, keywords):
    return [
        word for word in keywords
        if contains_keyword(text, word)
    ]


# ==========================================
# RELEVANCE SCORING
# ==========================================

def score_job(job):
    title = job["title"].lower()
    description = job.get("description", "").lower()

    combined = f"{title} {description}"

    if find_keywords(title, EXCLUDED_TITLE_KEYWORDS):
        return None

    direct_titles = list(set(
        DIRECT_TITLE_KEYWORDS
        + filters.get("titles", [])
    ))

    direct_hits = find_keywords(title, direct_titles)

    title_hits = find_keywords(title, TITLE_KEYWORDS)
    technical_hits = find_keywords(
        combined, TECHNICAL_KEYWORDS
    )
    analytical_hits = find_keywords(
        combined, ANALYTICAL_KEYWORDS
    )
    business_hits = find_keywords(
        combined, BUSINESS_KEYWORDS
    )
    communication_hits = find_keywords(
        combined, COMMUNICATION_KEYWORDS
    )

    score = 0

    score += min(len(title_hits) * 5, 15)
    score += min(len(technical_hits) * 5, 30)
    score += min(len(analytical_hits) * 4, 25)
    score += min(len(business_hits) * 3, 20)
    score += min(len(communication_hits) * 2, 10)

    score = min(score, 100)

    # A job can qualify through its title OR description.

    if direct_hits:
        match_type = "TITLE MATCH"

    elif (
        score >= MIN_SCORE
        and len(technical_hits) + len(analytical_hits) >= 3
    ):
        match_type = "DESCRIPTION MATCH"

    else:
        match_type = "LOW MATCH"

    if score >= 80:
        category = "STRONG MATCH"
    elif score >= 60:
        category = "POTENTIAL MATCH"
    elif match_type != "LOW MATCH":
        category = "REVIEW MATCH"
    else:
        category = "LOW MATCH"

    reasons = sorted(set(
        direct_hits
        + title_hits
        + technical_hits
        + analytical_hits
        + business_hits
        + communication_hits
    ))

    return {
        "score": score,
        "category": category,
        "match_type": match_type,
        "matched_keywords": reasons
    }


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
# POSTING DATE CHECK
# ==========================================

def parse_date(value):
    if not value:
        return None

    try:
        result = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result

    except (ValueError, TypeError, AttributeError):
        return None


# ==========================================
# MAIN TRACKER
# ==========================================

matches = []
undated_review = []

total_jobs = 0
successful_companies = 0
failed_companies = 0
older_jobs = 0
low_matches = 0
excluded_jobs = 0
title_matches = 0
description_matches = 0

for company in companies:
    print(f"\nChecking {company['name']}...")

    try:
        jobs = get_jobs(company)

        total_jobs += len(jobs)
        successful_companies += 1

        print(f"Retrieved {len(jobs)} jobs.")

        for job in jobs:

            if not matches_location(job):
                continue

            relevance = score_job(job)

            if relevance is None:
                excluded_jobs += 1
                continue

            if relevance["match_type"] == "LOW MATCH":
                low_matches += 1
                continue

            published = job.get("published_at")
            published_date = parse_date(published)

            if published_date is not None:
                if published_date < cutoff:
                    older_jobs += 1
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

                if published_date is not None:
                    seen_jobs[key]["published_at"] = published

            job["company"] = company["name"]
            job["status"] = status
            job["first_seen"] = seen_jobs[key]["first_seen"]

            job.update(relevance)

            if job["match_type"] == "TITLE MATCH":
                title_matches += 1
            else:
                description_matches += 1

            if published_date is None:
                undated_review.append(job)
            else:
                matches.append(job)

    except Exception as error:
        failed_companies += 1

        print(
            f"Error checking {company['name']}: {error}"
        )


# ==========================================
# SAVE JOB HISTORY
# ==========================================

with open("seen_jobs.json", "w") as f:
    json.dump(seen_jobs, f, indent=2)


# ==========================================
# SORT RESULTS
# ==========================================

matches.sort(
    key=lambda job: job["score"],
    reverse=True
)

undated_review.sort(
    key=lambda job: job["score"],
    reverse=True
)


# ==========================================
# DISPLAY JOB DETAILS
# ==========================================

def display_job(job, date_verified=True):
    print("=" * 60)

    print(f"COMPANY: {job['company']}")
    print(f"TITLE: {job['title']}")
    print(f"LOCATION: {job['location']}")
    print(f"RELEVANCE SCORE: {job['score']}/100")
    print(f"CATEGORY: {job['category']}")
    print(f"MATCH TYPE: {job['match_type']}")

    if date_verified:
        print(f"POSTED: {job['published_at']}")
        print(f"DATE SOURCE: {job['date_source']}")

        published_date = parse_date(job["published_at"])

        if published_date:
            age = (now - published_date).days
            print(f"POSTING AGE: {age} days")

    else:
        print("POSTED: Unavailable or invalid")

    print(f"FIRST DETECTED: {job['first_seen']}")
    print(f"STATUS: {job['status']}")

    print(
        f"MATCHING KEYWORDS: "
        f"{', '.join(job['matched_keywords'])}"
    )

    print(f"APPLICATION: {job['url']}")


# ==========================================
# DISPLAY RECENT JOBS
# ==========================================

print(
    f"\nFound {len(matches)} relevant jobs "
    f"posted within {MAX_AGE_DAYS} days.\n"
)

for job in matches:
    display_job(job)


# ==========================================
# DISPLAY UNDATED JOBS
# ==========================================

print(
    f"\nFound {len(undated_review)} relevant jobs "
    f"requiring posting date review.\n"
)

for job in undated_review:
    display_job(job, date_verified=False)


# ==========================================
# FINAL SUMMARY
# ==========================================

new_matches = sum(
    job["status"] == "FIRST DETECTED"
    for job in matches
)

print("\n" + "=" * 60)
print("JOB TRACKER SUMMARY")
print("=" * 60)

print(f"Companies configured: {len(companies)}")
print(f"Company boards retrieved: {successful_companies}")
print(f"Company errors: {failed_companies}")
print(f"Total jobs retrieved: {total_jobs}")
print(f"Older matching jobs excluded: {older_jobs}")
print(f"Low relevance jobs excluded: {low_matches}")
print(f"Excluded job titles: {excluded_jobs}")
print(f"Title matches: {title_matches}")
print(f"Description matches: {description_matches}")
print(f"Recent relevant jobs: {len(matches)}")
print(f"Newly detected recent jobs: {new_matches}")
print(f"Jobs requiring date review: {len(undated_review)}")
print(f"Total saved job records: {len(seen_jobs)}")

print("=" * 60)
