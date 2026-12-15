import argparse
import json
import os
import re
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from html import unescape
from html.parser import HTMLParser
from threading import Lock

parser = argparse.ArgumentParser(
    description="Check company job boards for matching roles."
)
parser.add_argument(
    "--dry-run",
    action="store_true",
    help="Skip sending email and saving job history.",
)
args = parser.parse_args()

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

WORKDAY_REQUEST_INTERVAL = 1.0
workday_request_lock = Lock()
next_workday_request = 0.0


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


def pace_workday_request(url):
    global next_workday_request

    if not url.split("/", 3)[2].endswith(".myworkdayjobs.com"):
        return

    with workday_request_lock:
        delay = next_workday_request - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        next_workday_request = time.monotonic() + WORKDAY_REQUEST_INTERVAL


def fetch_json(url, payload=None):
    headers = {
        "User-Agent": "JobAlertTracker/1.0",
        "Accept": "application/json",
    }
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()

    for attempt in range(3):
        try:
            pace_workday_request(url)
            request = urllib.request.Request(url, data=body, headers=headers)
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)

        except urllib.error.HTTPError as error:
            if error.code not in [429, 500, 502, 503, 504] or attempt == 2:
                raise
            print(f"Temporary HTTP error {error.code}. Retrying...")
            time.sleep(2 ** (attempt + 1))

        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
            print("Connection error. Retrying...")
            time.sleep(2 ** (attempt + 1))


def parse_date(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)
        return result
    except (ValueError, TypeError, AttributeError):
        return None


def recent_or_undated(value):
    date = parse_date(value)
    return date is None or date >= cutoff


def get_smartrecruiters_jobs(board):
    base = f"https://api.smartrecruiters.com/v1/companies/{board}/postings"
    jobs = []
    offset = 0

    while True:
        page = fetch_json(f"{base}?limit=100&offset={offset}&country=us&region=CA")
        entries = page["content"]

        for entry in entries:
            location = entry.get("location") or {}
            job = {
                "id": str(entry["id"]),
                "title": entry["name"],
                "location": location.get("fullLocation") or location.get("city", ""),
                "url": f"https://jobs.smartrecruiters.com/{board}/{entry['id']}",
                "published_at": entry.get("releasedDate"),
                "description": "",
                "date_source": "Release date",
            }

            if needs_posting_detail(job):
                try:
                    detail = fetch_json(f"{base}/{entry['id']}")
                    sections = (detail.get("jobAd") or {}).get("sections") or {}
                    job["description"] = clean_html(" ".join(
                        section.get("text") or ""
                        for section in sections.values()
                        if isinstance(section, dict)
                    ))
                    job["url"] = detail.get("postingUrl") or job["url"]
                except (OSError, ValueError) as error:
                    print(f"{board}: posting detail unavailable for {job['id']}: {error}")

            jobs.append(job)

        offset += len(entries)
        if not entries or offset >= page["totalFound"]:
            return jobs


def get_workday_jobs(company, first_page=None):
    board = company["board"]
    site = company["site"]
    origin = f"https://{board}.wd{company['shard']}.myworkdayjobs.com"
    base = f"{origin}/wday/cxs/{board}/{site}"
    jobs = []
    offset = 0

    while True:
        try:
            if offset == 0 and first_page is not None:
                page = first_page
            else:
                page = fetch_json(f"{base}/jobs", {
                    "appliedFacets": {},
                    "limit": 20,
                    "offset": offset,
                    "searchText": "",
                })
        except urllib.error.HTTPError as error:
            if error.code != 429 or offset == 0:
                raise

            print(
                f"Partial board: {company['name']} — Workday rate-limited "
                f"a later page. Keeping {len(jobs)} listings already retrieved."
            )
            return jobs

        entries = page["jobPostings"]

        for entry in entries:
            path = entry.get("externalPath")
            if not path:
                print(f"{company['name']}: skipped a Workday listing with no job link.")
                continue

            label = entry.get("postedOn") or ""
            relative_date = re.fullmatch(r"Posted (\d+)(\+)? Days? Ago", label, re.I)
            posted = None

            if label.lower() in {"posted today", "posted yesterday"}:
                days = int(label.lower() == "posted yesterday")
                posted = (now - timedelta(days=days)).isoformat()
            elif relative_date and not relative_date[2]:
                posted = (now - timedelta(days=int(relative_date[1]))).isoformat()

            if relative_date and relative_date[2] and int(relative_date[1]) >= MAX_AGE_DAYS:
                continue

            job = {
                "id": (entry.get("bulletFields") or [path])[0],
                "title": entry["title"],
                "location": entry.get("locationsText") or "",
                "url": f"{origin}/{site}{path}",
                "published_at": posted,
                "description": "",
                "date_source": f"Workday relative date (estimated from {label})",
            }

            multiple_locations = bool(re.fullmatch(r"\d+ locations", job["location"], re.I))
            history_key = f"{company['name']}:{job['id']}"
            already_emailed = seen_jobs.get(history_key, {}).get("notified_at")
            if not already_emailed and needs_posting_detail(job, location_unknown=multiple_locations):
                try:
                    detail = fetch_json(f"{base}{path}")["jobPostingInfo"]
                    locations = [job["location"], detail.get("location") or ""]
                    locations.extend(
                        location
                        for location in detail.get("additionalLocations") or []
                        if isinstance(location, str)
                    )
                    job["location"] = " | ".join(location for location in locations if location)
                    job["description"] = clean_html(detail.get("jobDescription", ""))
                    if parse_date(detail.get("startDate")):
                        job["published_at"] = detail["startDate"]
                        job["date_source"] = "Workday posting start date"
                except (OSError, ValueError, KeyError) as error:
                    print(f"{board}: posting detail unavailable for {job['id']}: {error}")

            jobs.append(job)

        offset += len(entries)
        if not entries or offset >= page["total"]:
            return jobs


def get_workable_jobs(board):
    data = fetch_json(f"https://apply.workable.com/api/v1/widget/accounts/{board}")
    jobs = []

    for entry in data["jobs"]:
        # The public widget provides listing metadata without description text.
        jobs.append({
            "id": entry["shortcode"],
            "title": entry["title"],
            "location": ", ".join(
                entry[key] for key in ("city", "state", "country") if entry.get(key)
            ),
            "url": entry["url"],
            "published_at": entry.get("published_on"),
            "description": "",
            "date_source": "Publication date",
        })

    return jobs


def get_jobs(company):
    board = company["board"]
    ats = company["ats"]
    jobs = []

    if ats == "greenhouse":
        url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
        for job in fetch_json(url)["jobs"]:
            jobs.append({
                "id": str(job["id"]),
                "title": job["title"],
                "location": job.get("location", {}).get("name", ""),
                "url": job["absolute_url"],
                "published_at": job.get("first_published"),
                "description": clean_html(job.get("content", "")),
                "date_source": "First published",
            })

    elif ats == "ashby":
        url = f"https://api.ashbyhq.com/posting-api/job-board/{board}"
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
                "date_source": "Publication date",
            })

    elif ats == "lever":
        url = f"https://api.lever.co/v0/postings/{board}?mode=json"
        for job in fetch_json(url):
            timestamp = job.get("createdAt")
            published = (
                datetime.fromtimestamp(timestamp / 1000, timezone.utc).isoformat()
                if timestamp else None
            )
            description_parts = [
                job.get("descriptionPlain") or "",
                job.get("additionalPlain") or job.get("additional") or "",
            ]

            for section in job.get("lists", []):
                description_parts.append(section.get("text") or "")
                description_parts.append(section.get("content") or "")

            jobs.append({
                "id": job["id"],
                "title": job["text"],
                "location": job.get("categories", {}).get("location", ""),
                "url": job["hostedUrl"],
                "published_at": published,
                "description": clean_html(" ".join(description_parts)),
                "date_source": "Creation date",
            })

    elif ats == "smartrecruiters":
        return get_smartrecruiters_jobs(board)
    elif ats == "workday":
        return get_workday_jobs(company)
    elif ats == "workable":
        return get_workable_jobs(board)
    else:
        raise ValueError(f"Unsupported ATS: {ats}")

    return jobs


DIRECT_TITLE_KEYWORDS = [
    "data analyst", "business analyst", "marketing analyst",
    "business intelligence", "analytics analyst", "marketing analytics",
    "data analytics", "business analytics", "reporting analyst",
    "research analyst", "research associate", "market research",
    "strategic insights", "insights analyst", "customer insights",
    "consumer insights", "sales operations", "revenue operations",
    "revops", "business operations", "commercial operations",
    "marketing operations", "product operations", "operations analyst",
    "strategy analyst", "strategy associate", "commercial analyst",
    "financial analyst", "financial planning", "fp&a",
    "supply chain analyst", "inventory analyst", "procurement analyst",
    "growth analyst", "product analyst", "performance analyst",
    "sales analyst", "decision support", "business planning",
    "revenue associate", "commercial strategy", "business strategy",
    "finance intern", "marketing intern", "finance & accounting",
    "content marketing", "inventory and procurement",
]

TITLE_KEYWORDS = [
    "analyst", "analytics", "research", "insights", "reporting",
    "operations", "strategy", "associate", "specialist", "intern",
    "coordinator", "new graduate", "early career", "rotational", "rotation",
]

TECHNICAL_KEYWORDS = [
    "sql", "excel", "power bi", "looker", "looker studio", "tableau",
    "dashboard", "dashboards", "data visualization", "data cleaning",
    "data transformation", "data analysis", "data analytics", "reporting",
    "kpi", "kpis", "pivot tables", "spreadsheets", "business intelligence",
    "large datasets",
]

ANALYTICAL_KEYWORDS = [
    "analyze data", "analyzing data", "data analysis", "analyze",
    "analysis", "analytical skills", "data-driven insights", "business insights",
    "performance analysis", "trend analysis", "variance analysis",
    "quantitative analysis", "customer behavior", "customer segmentation",
    "market research", "data modeling", "metrics", "forecasting",
    "identify trends", "business recommendations", "data management",
    "data quality", "performance metrics",
]

BUSINESS_KEYWORDS = [
    "marketing", "customer acquisition", "lead conversion", "customer retention",
    "sales performance", "revenue", "business operations", "sales operations",
    "commercial strategy", "business strategy", "market trends",
    "customer experience", "financial planning", "operational performance",
    "supply chain", "go-to-market", "process improvement", "campaign performance",
]

COMMUNICATION_KEYWORDS = [
    "cross-functional", "stakeholders", "present findings", "communicate insights",
    "business decisions", "recommendations", "process improvement", "collaborate with",
]

EXCLUDED_TITLE_KEYWORDS = [
    "senior", "sr", "staff", "principal", "director", "manager", "head of",
    "vice president", "vp", "chief", "software engineer", "engineering intern",
    "mechanical engineer", "electrical engineer", "hardware engineer",
    "spacecraft", "technician", "attorney", "legal counsel",
]


def contains_keyword(text, keyword):
    pattern = r"(?<!\w)" + re.escape(keyword.lower()) + r"(?!\w)"
    return bool(re.search(pattern, text.lower()))


def find_keywords(text, keywords):
    return [word for word in keywords if contains_keyword(text, word)]


def score_job(job):
    title = job["title"].lower()
    description = job.get("description", "").lower()
    combined = f"{title} {description}"

    if find_keywords(title, EXCLUDED_TITLE_KEYWORDS):
        return None

    direct_titles = set(DIRECT_TITLE_KEYWORDS + filters.get("titles", []))
    direct_hits = find_keywords(title, direct_titles)
    program_hits = find_keywords(title, [
        "rotational program", "rotation program", "analyst program", "development program",
    ])
    if program_hits and find_keywords(title, [
        "analytics", "analyst", "strategy", "operations", "marketing", "finance", "planning",
    ]):
        direct_hits.extend(program_hits)

    title_hits = find_keywords(title, TITLE_KEYWORDS)
    technical_hits = find_keywords(combined, TECHNICAL_KEYWORDS)
    analytical_hits = find_keywords(combined, ANALYTICAL_KEYWORDS)
    business_hits = find_keywords(combined, BUSINESS_KEYWORDS)
    communication_hits = find_keywords(combined, COMMUNICATION_KEYWORDS)

    score = (
        min(len(title_hits) * 5, 15)
        + min(len(technical_hits) * 5, 30)
        + min(len(analytical_hits) * 4, 25)
        + min(len(business_hits) * 3, 20)
        + min(len(communication_hits) * 2, 10)
    )
    score = min(score, 100)

    if direct_hits:
        match_type = "TITLE MATCH"
    elif score >= MIN_SCORE and len(technical_hits) + len(analytical_hits) >= 3:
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
        direct_hits + title_hits + technical_hits
        + analytical_hits + business_hits + communication_hits
    ))
    return {
        "score": score,
        "category": category,
        "match_type": match_type,
        "matched_keywords": reasons,
    }


def matches_location(job):
    location = (job["location"] or "").lower()
    return any(keyword.lower() in location for keyword in filters["locations"])


def needs_posting_detail(job, location_unknown=False):
    return (
        (location_unknown or matches_location(job))
        and recent_or_undated(job["published_at"])
        and not find_keywords(job["title"], EXCLUDED_TITLE_KEYWORDS)
    )


def send_email(jobs):
    sender = os.environ["EMAIL_ADDRESS"]
    password = os.environ["EMAIL_PASSWORD"]
    recipient = os.environ["EMAIL_RECIPIENT"]

    message = EmailMessage()
    message["Subject"] = f"Job Alert Tracker - {len(jobs)} Newly Detected Matching Jobs"
    message["From"] = sender
    message["To"] = recipient

    lines = [
        "YOUR JOB ALERT TRACKER",
        "",
        f"Found {len(jobs)} matching jobs not previously emailed.",
        "These jobs may have been posted before today.",
        "",
        "=" * 60,
        "",
    ]

    for index, job in enumerate(jobs, start=1):
        published_date = parse_date(job["published_at"])
        if published_date:
            age = (now - published_date).days
            posted = published_date.strftime("%b %d, %Y")
            age_text = f"{age} days"
        else:
            posted = "Unavailable"
            age_text = "Unknown"

        lines.extend([
            f"{index}. {job['title']}",
            f"Company: {job['company']}",
            f"Location: {job['location']}",
            f"Posted: {posted}",
            f"Date source: {job['date_source']}",
            f"Posting age: {age_text}",
            f"Relevance: {job['score']}/100",
            f"Category: {job['category']}",
            f"Match type: {job['match_type']}",
            f"Keywords: {', '.join(job['matched_keywords'])}",
            "",
            f"Apply: {job['url']}",
            "",
            "-" * 60,
            "",
        ])

    message.set_content("\n".join(lines))
    with smtplib.SMTP_SSL(
        "smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30
    ) as server:
        server.login(sender, password)
        server.send_message(message)

    print(f"Email sent successfully with {len(jobs)} jobs.")


def retrieve_company(company):
    try:
        return company, get_jobs(company), None
    except Exception as error:
        return company, [], error


def retrieve_companies():
    def fetch_workday_first_page(company):
        board = company["board"]
        site = company["site"]
        origin = f"https://{board}.wd{company['shard']}.myworkdayjobs.com"
        base = f"{origin}/wday/cxs/{board}/{site}"
        return fetch_json(f"{base}/jobs", {
            "appliedFacets": {},
            "limit": 20,
            "offset": 0,
            "searchText": "",
        })

    def finish_workday_board(company, first_page_request):
        try:
            first_page = first_page_request.result()
            jobs = get_workday_jobs(company, first_page=first_page)
            return company, jobs, None
        except Exception as error:
            return company, [], error

    with ThreadPoolExecutor(max_workers=8) as executor:
        first_pages = {}
        results = {}

        for index, company in enumerate(companies):
            if company["ats"] == "workday":
                first_pages[index] = executor.submit(fetch_workday_first_page, company)
            else:
                results[index] = executor.submit(retrieve_company, company)

        wait(first_pages.values())

        for index, first_page_request in first_pages.items():
            results[index] = executor.submit(
                finish_workday_board, companies[index], first_page_request
            )

        for index in range(len(companies)):
            yield results[index].result()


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
            print(f"POSTING AGE: {(now - published_date).days} days")
    else:
        print("POSTED: Unavailable or invalid")

    print(f"FIRST DETECTED: {job['first_seen']}")
    print(f"STATUS: {job['status']}")
    print(f"MATCHING KEYWORDS: {', '.join(job['matched_keywords'])}")
    print(f"APPLICATION: {job['url']}")
    notified = seen_jobs[job["history_key"]].get("notified_at")
    print(f"EMAILED: {'Yes' if notified else 'No'}")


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

for company, jobs, retrieval_error in retrieve_companies():
    print(f"\nChecking {company['name']}...")

    try:
        if retrieval_error is not None:
            raise retrieval_error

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
            if published_date is not None and published_date < cutoff:
                older_jobs += 1
                continue

            key = f"{company['name']}:{job['id']}"
            if key not in seen_jobs:
                seen_jobs[key] = {
                    "first_seen": now.isoformat(),
                    "published_at": published,
                    "notified_at": None,
                }
                status = "FIRST DETECTED"
            else:
                status = "PREVIOUSLY SEEN"
                if published_date is not None:
                    seen_jobs[key]["published_at"] = published
                seen_jobs[key].setdefault("notified_at", None)

            job["company"] = company["name"]
            job["status"] = status
            job["history_key"] = key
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
        print(f"Error checking {company['name']}: {error}")

matches.sort(key=lambda job: job["score"], reverse=True)
undated_review.sort(key=lambda job: job["score"], reverse=True)

pending_notifications = []
pending_keys = set()

for job in matches:
    key = job["history_key"]
    if not seen_jobs[key].get("notified_at") and key not in pending_keys:
        pending_notifications.append(job)
        pending_keys.add(key)

email_error = None
emails_sent = 0

if args.dry_run:
    print(f"Dry run: {len(pending_notifications)} jobs would be emailed.")
elif pending_notifications:
    try:
        send_email(pending_notifications)
        for job in pending_notifications:
            key = job["history_key"]
            seen_jobs[key]["notified_at"] = datetime.now(timezone.utc).isoformat()
        emails_sent = 1
    except Exception as error:
        email_error = error
        print(f"Email delivery failed: {error}")
else:
    print("\nNo new matching jobs to email.")

if not args.dry_run:
    with open("seen_jobs.json", "w") as f:
        json.dump(seen_jobs, f, indent=2)

print(f"\nFound {len(matches)} relevant jobs posted within {MAX_AGE_DAYS} days.\n")
for job in matches:
    display_job(job)

print(f"\nFound {len(undated_review)} relevant jobs requiring posting date review.\n")
for job in undated_review:
    display_job(job, date_verified=False)

new_matches = sum(job["status"] == "FIRST DETECTED" for job in matches)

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
print(f"Jobs pending email this run: {len(pending_notifications)}")
print(f"Emails successfully sent: {emails_sent}")

if args.dry_run:
    print("EMAIL STATUS: SKIPPED (DRY RUN)")
elif email_error:
    print("EMAIL STATUS: FAILED - Will retry on a future run.")
else:
    print("EMAIL STATUS: OK")

print("=" * 60)

if email_error:
    raise RuntimeError("Job alert email delivery failed.")
