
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
cutoff = now - timedelta(days=30)
MIN_SCORE = 40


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
    parser.feed(unescape(value or ""))
    return " ".join(parser.parts)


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

            description_parts = [
                job.get("descriptionPlain") or "",
                job.get("additionalPlain") or job.get("additional") or ""
            ]

            for section in job.get("lists", []):
                description_parts.append(section.get("text") or "")
                description_parts.append(section.get("content") or "")

            description = " ".join(description_parts)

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
    "sr",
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
# KEYWORD MATCHING
# ==========================================

def contains_keyword(text, keyword):
    pattern = (
        r"(?<!\w)"
        + re.escape(keyword.lower())
        + r"(?!\w)"
    )

    return bool(re.search(pattern, text.lower()))


# ==========================================
# RELEVANCE SCORING
# ==========================================

def score_job(job):
    title = job["title"].lower()
    description = job.get("description", "").lower()

    combined = f"{title} {description}"

    if any(
        contains_keyword(title, word)
        for word in EXCLUDED_TITLE_KEYWORDS
    ):
        return 0, [], "EXCLUDED"

    matched = []

    title_hits = [
        word for word in TITLE_KEYWORDS
        if contains_keyword(title, word)
    ]

    technical_hits = [
        word for word in TECHNICAL_KEYWORDS
        if contains_keyword(combined, word)
    ]

    analytical_hits = [
        word for word in ANALYTICAL_KEYWORDS
        if contains_keyword(combined, word)
    ]

    business_hits = [
        word for word in BUSINESS_KEYWORDS
        if contains_keyword(combined, word)
    ]

    communication_hits = [
        word for word in COMMUNICATION_KEYWORDS
        if contains_keyword(combined, word)
    ]

    score = 0

    score += min(len(title_hits) * 5, 20)
    score += min(len(technical_hits) * 4, 24)
    score += min(len(analytical_hits) * 4, 24)
    score += min(len(business_hits) * 3, 18)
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
    elif score >= 40:
        category = "REVIEW MATCH"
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

undated_review = []
matches = []

total_jobs = 0
successful_companies = 0
failed_companies = 0
older_jobs = 0
low_matches = 0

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

            score, reasons, category = score_job(job)

            if category == "EXCLUDED":
                continue

            if score < MIN_SCORE:
                low_matches += 1
                print(f"Low match ({score}/100): {job['title']}")
                continue

            published = job.get("published_at")
            published_date = None

            if published:
                try:
                    published_date = datetime.fromisoformat(
                        published.replace("Z", "+00:00")
                    )

                    if published_date.tzinfo is None:
                        published_date = published_date.replace(
                            tzinfo=timezone.utc
                        )

                except (ValueError, TypeError, AttributeError):
                    published_date = None

            if published_date is not None:
                if published_date < cutoff:
                    older_jobs += 1
                    print(f"Skipping older job: {job['title']}")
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
            job["score"] = score
            job["category"] = category
            job["matched_keywords"] = reasons
            job["status"] = status
            job["first_seen"] = seen_jobs[key]["first_seen"]

            if published_date is None:
                undated_review.append(job)
                continue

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

    if date_verified:
        print(f"POSTED: {job['published_at']}")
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
# DISPLAY RECENT MATCHING JOBS
# ==========================================

print(
    f"\nFound {len(matches)} relevant jobs "
    f"posted within 30 days.\n"
)

for job in matches:
    display_job(job)


# ==========================================
# DISPLAY JOBS WITH UNKNOWN POSTING DATES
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
print(f"Recent relevant jobs: {len(matches)}")
print(f"Newly detected recent jobs: {new_matches}")
print(f"Jobs requiring date review: {len(undated_review)}")
print(f"Total saved job records: {len(seen_jobs)}")

print("=" * 60)
