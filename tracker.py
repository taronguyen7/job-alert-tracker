
import json
import urllib.request
from datetime import datetime, timezone, timedelta

# Load company list and job filters
with open("companies.json") as f:
    companies = json.load(f)

with open("filters.json") as f:
    filters = json.load(f)

# Load previously detected jobs
try:
    with open("seen_jobs.json") as f:
        seen_jobs = json.load(f)
except FileNotFoundError:
    seen_jobs = {}

now = datetime.now(timezone.utc)
cutoff = now - timedelta(days=14)


def fetch_json(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "JobAlertTracker/1.0"}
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
                    timestamp / 1000,
                    timezone.utc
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

    else:
        raise ValueError(f"Unsupported ATS: {ats}")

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
    print(f"\nChecking {company['name']}...")

    try:
        jobs = get_jobs(company)

        for job in jobs:

            if not matches_filters(job):
                continue

            published = job.get("published_at")

            if not published:
                print(
                    f"Skipping job with unavailable posting date: "
                    f"{job['title']}"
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
                        f"Skipping older job: "
                        f"{job['title']} ({published})"
                    )
                    continue

            except ValueError:
                print(
                    f"Skipping job with invalid posting date: "
                    f"{job['title']}"
                )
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
            job["status"] = status
            job["first_seen"] = seen_jobs[key]["first_seen"]

            matches.append(job)

    except Exception as error:
        print(f"Error checking {company['name']}: {error}")


# Save job history
with open("seen_jobs.json", "w") as f:
    json.dump(seen_jobs, f, indent=2)


# Display matching jobs
print(f"\nFound {len(matches)} matching jobs posted within 14 days.\n")

for job in matches:
    print(f"{job['company']} - {job['title']}")
    print(f"Location: {job['location']}")
    print(f"Original posting date: {job['published_at']}")
    print(f"First detected: {job['first_seen']}")
    print(f"Status: {job['status']}")
    print(job["url"])
    print("-" * 50)
