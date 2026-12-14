
import json
import urllib.request
from datetime import datetime, timezone

with open("companies.json") as f:
    companies = json.load(f)

with open("filters.json") as f:
    filters = json.load(f)

try:
    with open("seen_jobs.json") as f:
        seen_jobs = json.load(f)
except FileNotFoundError:
    seen_jobs = {}

now = datetime.now(timezone.utc).isoformat()


def fetch_json(url):
    request = urllib.request.Request(
        url, headers={"User-Agent": "JobAlertTracker/1.0"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def get_jobs(company):
    board = company["board"]
    ats = company["ats"]
    jobs = []

    if ats == "greenhouse":
        url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs"

        for job in fetch_json(url)["jobs"]:
            jobs.append({
                "id": str(job["id"]),
                "title": job["title"],
                "location": job.get("location", {}).get("name", ""),
                "url": job["absolute_url"],
                "published_at": job.get("first_published")
            })

    elif ats == "ashby":
        url = f"https://api.ashbyhq.com/posting-api/job-board/{board}"

        for job in fetch_json(url)["jobs"]:
            jobs.append({
                "id": job["jobUrl"],
                "title": job["title"],
                "location": job.get("location", ""),
                "url": job["jobUrl"],
                "published_at": job.get("publishedAt")
            })

    elif ats == "lever":
        url = f"https://api.lever.co/v0/postings/{board}?mode=json"

        for job in fetch_json(url):
            timestamp = job.get("createdAt")
            published = (
                datetime.fromtimestamp(
                    timestamp / 1000, timezone.utc
                ).isoformat()
                if timestamp else None
            )

            jobs.append({
                "id": job["id"],
                "title": job["text"],
                "location": job.get("categories", {}).get("location", ""),
                "url": job["hostedUrl"],
                "published_at": published
            })

    return jobs


def matches_filters(job):
    title = job["title"].lower()
    location = (job["location"] or "").lower()

    title_match = any(
        keyword.lower() in title
        for keyword in filters["titles"]
    )

    location_match = any(
        keyword.lower() in location
        for keyword in filters["locations"]
    )

    excluded = any(
        keyword.lower() in title
        for keyword in filters["exclude_titles"]
    )

    return title_match and location_match and not excluded


matches = []

for company in companies:
    print(f"Checking {company['name']}...")

    try:
        jobs = get_jobs(company)

        for job in jobs:
            if not matches_filters(job):
                continue

            key = f"{company['name']}:{job['id']}"

            if key not in seen_jobs:
                seen_jobs[key] = {
                    "first_seen": now,
                    "published_at": job["published_at"]
                }
                status = "FIRST DETECTED"
            else:
                status = "PREVIOUSLY SEEN"

            job["company"] = company["name"]
            job["status"] = status
            job["first_seen"] = seen_jobs[key]["first_seen"]
            matches.append(job)

    except Exception as error:
        print(f"Error checking {company['name']}: {error}")


with open("seen_jobs.json", "w") as f:
    json.dump(seen_jobs, f, indent=2)

print(f"\nFound {len(matches)} matching jobs.\n")

for job in matches:
    print(f"{job['company']} - {job['title']}")
    print(f"Location: {job['location']}")
    print(f"Original posting date: {job['published_at'] or 'Unavailable'}")
    print(f"First detected: {job['first_seen']}")
    print(f"Status: {job['status']}")
    print(job["url"])
    print("-" * 50)
