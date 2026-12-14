import json
import urllib.request

with open("companies.json") as f:
    companies = json.load(f)

with open("filters.json") as f:
    filters = json.load(f)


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
                "title": job["title"],
                "location": job.get("location", {}).get("name", ""),
                "url": job["absolute_url"]
            })

    elif ats == "ashby":
        url = f"https://api.ashbyhq.com/posting-api/job-board/{board}"

        for job in fetch_json(url)["jobs"]:
            jobs.append({
                "title": job["title"],
                "location": job.get("location", ""),
                "url": job["jobUrl"]
            })

    elif ats == "lever":
        url = f"https://api.lever.co/v0/postings/{board}?mode=json"

        for job in fetch_json(url):
            jobs.append({
                "title": job["text"],
                "location": job.get("categories", {}).get("location", ""),
                "url": job["hostedUrl"]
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
            if matches_filters(job):
                job["company"] = company["name"]
                matches.append(job)

    except Exception as error:
        print(f"Error checking {company['name']}: {error}")


print(f"\nFound {len(matches)} matching jobs.\n")

for job in matches:
    print(job["company"])
    print(job["title"])
    print(job["location"])
    print(job["url"])
    print("-" * 50)
