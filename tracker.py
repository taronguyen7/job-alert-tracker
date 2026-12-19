import argparse
import json
import os
import re
import smtplib
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from html import unescape
from html.parser import HTMLParser
from threading import Lock

parser = argparse.ArgumentParser(
    description="Check company job boards and career sites for matching roles."
)
parser.add_argument(
    "--dry-run",
    action="store_true",
    help="Skip sending email and saving job history.",
)
parser.add_argument(
    "--company",
    action="append",
    default=None,
    help="Check only matching company name(s) (case-insensitive substring). Useful for testing.",
)
parser.add_argument(
    "--workers",
    type=int,
    default=12,
    help="Maximum parallel worker threads for non-Workday sites (default: 12).",
)
parser.add_argument(
    "--limit",
    type=int,
    default=None,
    help="Check only the first N companies. Useful for quick tests.",
)
parser.add_argument(
    "--all-workday",
    action="store_true",
    help="Check every Workday board instead of rotating batches.",
)
args = parser.parse_args()

with open("companies.json", encoding="utf-8") as f:
    companies = json.load(f)

if args.company:
    terms = [t.lower() for t in args.company]
    companies = [c for c in companies if any(t in c["name"].lower() for t in terms)]

if args.limit is not None:
    companies = companies[: args.limit]

with open("filters.json", encoding="utf-8") as f:
    filters = json.load(f)

try:
    with open("seen_jobs.json", encoding="utf-8") as f:
        seen_jobs = json.load(f)
except FileNotFoundError:
    seen_jobs = {}

# Read-only snapshot for worker threads so they never race with main-thread updates.
NOTIFIED_KEYS = {
    key for key, record in seen_jobs.items()
    if isinstance(record, dict) and record.get("notified_at")
}

now = datetime.now(timezone.utc)
MAX_AGE_DAYS = 30
MIN_SCORE = 40
cutoff = now - timedelta(days=MAX_AGE_DAYS)

# Workday rate-limits GitHub Actions IPs GLOBALLY across all *.myworkdayjobs.com
# shards, so check a rotating slice of Workday boards each run through one polite
# global gate while every non-Workday board runs at full speed in parallel.
WORKDAY_GLOBAL_INTERVAL = 1.2
WORKDAY_BATCH_SIZE = 25
WORKDAY_DEFAULT_MAX_PAGES = 4
WORKDAY_EARLY_STOP_DAYS = 7
WORKDAY_MAX_DETAIL_FETCHES = 5
workday_lock = Lock()
next_workday_time = 0.0

GENERIC_HOST_INTERVAL = 0.5
host_locks_guard = Lock()
host_locks = {}
host_next_time = {}

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (compatible; JobAlertTracker/2.4; +https://github.com/)"
)


class HTMLTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


class LinkExtractor(HTMLParser):
    """Extracts <a> links with anchor text from arbitrary career-page HTML."""

    def __init__(self):
        super().__init__()
        self.links = []
        self._current_href = None
        self._current_text = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            attr_map = dict(attrs)
            href = attr_map.get("href")
            if href:
                self._current_href = href.strip()
                self._current_text = []

    def handle_data(self, data):
        if self._current_href is not None:
            self._current_text.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._current_href is not None:
            text = " ".join("".join(self._current_text).split())
            self.links.append((self._current_href, text))
            self._current_href = None
            self._current_text = []


class JSONLDExtractor(HTMLParser):
    """Extracts <script type="application/ld+json"> blocks from HTML pages."""

    def __init__(self):
        super().__init__()
        self.blocks = []
        self._in_jsonld = False
        self._buffer = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            if "ld+json" in attr_map.get("type", "").lower():
                self._in_jsonld = True
                self._buffer = []

    def handle_data(self, data):
        if self._in_jsonld:
            self._buffer.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._in_jsonld:
            raw = "".join(self._buffer).strip()
            if raw:
                self.blocks.append(raw)
            self._in_jsonld = False
            self._buffer = []


class MetaDescriptionExtractor(HTMLParser):
    """Extracts <title> and meta description/og:title from a job detail page."""

    def __init__(self):
        super().__init__()
        self.title = ""
        self.description = ""
        self._in_title = False
        self._title_parts = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "title":
            self._in_title = True
            self._title_parts = []
        elif t == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            content = attr_map.get("content", "").strip()
            if content:
                if prop == "og:description" or name == "description":
                    if not self.description:
                        self.description = content
                elif prop == "og:title" and not self.title:
                    self.title = content

    def handle_data(self, data):
        if self._in_title:
            self._title_parts.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "title" and self._in_title:
            if not self.title:
                self.title = " ".join("".join(self._title_parts).split())
            self._in_title = False


def clean_html(value):
    parser = HTMLTextParser()
    parser.feed(unescape(value or ""))
    return " ".join(" ".join(parser.parts).split())


def pace_request(url):
    try:
        host = urllib.parse.urlsplit(url).netloc.lower()
    except ValueError:
        return
    if not host:
        return

    if host.endswith(".myworkdayjobs.com"):
        global next_workday_time
        with workday_lock:
            delay = next_workday_time - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            next_workday_time = time.monotonic() + WORKDAY_GLOBAL_INTERVAL
        return

    with host_locks_guard:
        lock = host_locks.get(host)
        if lock is None:
            lock = Lock()
            host_locks[host] = lock

    with lock:
        next_time = host_next_time.get(host, 0.0)
        delay = next_time - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        host_next_time[host] = time.monotonic() + GENERIC_HOST_INTERVAL


def _decode_response(response):
    raw = response.read()
    charset = response.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace")


def fetch_raw(url, payload=None, accept="*/*", timeout=30, extra_headers=None, max_retries=4):
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": accept,
        "Accept-Language": "en-US,en;q=0.9",
    }
    if extra_headers:
        headers.update(extra_headers)

    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")

    is_workday = ".myworkdayjobs.com" in url.lower()
    effective_retries = min(max_retries, 2) if is_workday else max_retries

    for attempt in range(effective_retries):
        try:
            pace_request(url)
            request = urllib.request.Request(url, data=body, headers=headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return _decode_response(response), response.geturl()

        except urllib.error.HTTPError as error:
            if error.code not in [429, 500, 502, 503, 504] or attempt == effective_retries - 1:
                raise
            retry_after = error.headers.get("Retry-After")
            wait_seconds = min(2 * (attempt + 1), 6) if is_workday else (2 ** (attempt + 1))
            if retry_after and retry_after.isdigit():
                wait_seconds = min(int(retry_after), 8 if is_workday else 45)
            # Push back the global Workday timer so Workday cools off cleanly.
            if is_workday and error.code == 429:
                global next_workday_time
                with workday_lock:
                    next_workday_time = max(next_workday_time, time.monotonic() + wait_seconds)
            print(f"Temporary HTTP error {error.code} for {url}. Retrying in {wait_seconds}s...")
            time.sleep(wait_seconds)

        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == max_retries - 1:
                raise
            wait_seconds = 2 ** (attempt + 1)
            time.sleep(wait_seconds)


def fetch_json(url, payload=None, timeout=30, extra_headers=None):
    text, _ = fetch_raw(
        url,
        payload=payload,
        accept="application/json",
        timeout=timeout,
        extra_headers=extra_headers,
    )
    return json.loads(text)


def fetch_text(url, timeout=30, extra_headers=None):
    return fetch_raw(
        url,
        accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        timeout=timeout,
        extra_headers=extra_headers,
    )


def parse_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        try:
            ts = value / 1000.0 if value > 1e11 else float(value)
            return datetime.fromtimestamp(ts, timezone.utc)
        except (ValueError, OSError, OverflowError):
            return None

    text = str(value).strip()
    if not text:
        return None

    try:
        result = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)
        return result
    except (ValueError, TypeError, AttributeError):
        pass

    for fmt in (
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S %Z",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%B %d, %Y",
        "%b %d, %Y",
        "%d %b %Y",
        "%m/%d/%Y",
    ):
        try:
            result = datetime.strptime(text, fmt)
            if result.tzinfo is None:
                result = result.replace(tzinfo=timezone.utc)
            return result
        except ValueError:
            continue

    return None


def recent_or_undated(value):
    date = parse_date(value)
    return date is None or date >= cutoff


def already_notified(company_name, job_id):
    return f"{company_name}:{job_id}" in NOTIFIED_KEYS


# ---------------------------------------------------------------------------
# Built-in ATS Adapters
# ---------------------------------------------------------------------------

def get_smartrecruiters_jobs(company):
    board = company["board"]
    base = f"https://api.smartrecruiters.com/v1/companies/{board}/postings"
    query_params = company.get("params") or {"country": "us", "region": "CA"}
    jobs = []
    offset = 0

    while True:
        params = dict(query_params)
        params.update({"limit": 100, "offset": offset})
        url = f"{base}?{urllib.parse.urlencode(params)}"
        page = fetch_json(url)
        entries = page.get("content") or []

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

            if not already_notified(company["name"], job["id"]) and needs_posting_detail(job):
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
        if not entries or offset >= page.get("totalFound", 0):
            return jobs


def get_workday_jobs(company):
    board = company["board"]
    site = company["site"]
    origin = f"https://{board}.wd{company['shard']}.myworkdayjobs.com"
    base = f"{origin}/wday/cxs/{board}/{site}"
    max_pages = int(company.get("max_pages", WORKDAY_DEFAULT_MAX_PAGES))
    detail_fetches = 0
    jobs = []
    offset = 0

    for page_num in range(max_pages):
        try:
            page = fetch_json(f"{base}/jobs", {
                "appliedFacets": company.get("appliedFacets") or {},
                "limit": 20,
                "offset": offset,
                "searchText": company.get("searchText") or "",
            })
        except urllib.error.HTTPError as error:
            if error.code != 429 or offset == 0:
                raise
            print(
                f"Partial board: {company['name']} — Workday rate-limited "
                f"a later page. Keeping {len(jobs)} listings already retrieved."
            )
            return jobs

        entries = page.get("jobPostings") or []
        if not entries:
            return jobs

        all_old_on_page = True
        for entry in entries:
            path = entry.get("externalPath")
            if not path:
                continue

            label = entry.get("postedOn") or ""
            relative_date = re.fullmatch(r"Posted (\d+)(\+)? Days? Ago", label, re.I)
            posted = None

            if label.lower() in {"posted today", "posted yesterday"}:
                days = int(label.lower() == "posted yesterday")
                posted = (now - timedelta(days=days)).isoformat()
                all_old_on_page = False
            elif relative_date and not relative_date[2]:
                days = int(relative_date[1])
                posted = (now - timedelta(days=days)).isoformat()
                if days < WORKDAY_EARLY_STOP_DAYS:
                    all_old_on_page = False
            elif relative_date and relative_date[2] and int(relative_date[1]) >= MAX_AGE_DAYS:
                continue
            else:
                all_old_on_page = False

            job = {
                "id": (entry.get("bulletFields") or [path])[0],
                "title": entry["title"],
                "location": entry.get("locationsText") or "",
                "url": f"{origin}/{site}{path}",
                "published_at": posted,
                "description": "",
                "date_source": f"Workday relative date (estimated from {label})" if label else "Workday",
            }

            multiple_locations = bool(re.fullmatch(r"\d+ locations", job["location"], re.I))
            if (
                detail_fetches < WORKDAY_MAX_DETAIL_FETCHES
                and not already_notified(company["name"], job["id"])
                and needs_posting_detail(job, location_unknown=multiple_locations)
            ):
                detail_fetches += 1
                try:
                    detail = fetch_json(f"{base}{path}")["jobPostingInfo"]
                    locations = [job["location"], detail.get("location") or ""]
                    locations.extend(
                        loc for loc in detail.get("additionalLocations") or []
                        if isinstance(loc, str)
                    )
                    job["location"] = " | ".join(loc for loc in locations if loc)
                    job["description"] = clean_html(detail.get("jobDescription", ""))
                    if parse_date(detail.get("startDate")):
                        job["published_at"] = detail["startDate"]
                        job["date_source"] = "Workday posting start date"
                except (OSError, ValueError, KeyError) as error:
                    print(f"{board}: posting detail unavailable for {job['id']}: {error}")

            jobs.append(job)

        offset += len(entries)
        if offset >= page.get("total", 0) or (page_num >= 1 and all_old_on_page):
            return jobs

    return jobs


def get_workable_jobs(company):
    board = company["board"]
    data = fetch_json(f"https://apply.workable.com/api/v1/widget/accounts/{board}")
    jobs = []

    for entry in data.get("jobs") or []:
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


def get_recruitee_jobs(company):
    board = company["board"]
    url = company.get("url") or f"https://{board}.recruitee.com/api/offers/"
    data = fetch_json(url)
    jobs = []

    for entry in data.get("offers") or []:
        location = entry.get("location") or ", ".join(
            str(entry[k]) for k in ("city", "state_code", "country") if entry.get(k)
        )
        description = " ".join([
            entry.get("description") or "",
            entry.get("requirements") or "",
        ])
        jobs.append({
            "id": str(entry.get("id") or entry.get("slug") or entry["careers_url"]),
            "title": entry.get("title", ""),
            "location": location,
            "url": entry.get("careers_url") or entry.get("careers_apply_url") or "",
            "published_at": entry.get("published_at") or entry.get("created_at"),
            "description": clean_html(description),
            "date_source": "Publication date",
        })

    return jobs


def get_bamboohr_jobs(company):
    board = company["board"]
    url = f"https://{board}.bamboohr.com/careers/list"
    data = fetch_json(url)
    jobs = []

    for entry in data.get("result") or []:
        loc = entry.get("location") or {}
        location_parts = [
            loc.get("city"),
            loc.get("state"),
            loc.get("country"),
        ]
        location = ", ".join(p for p in location_parts if p)
        if not location and entry.get("isRemote"):
            location = "Remote"
        job_id = str(entry["id"])
        jobs.append({
            "id": job_id,
            "title": entry.get("jobOpeningName", ""),
            "location": location,
            "url": f"https://{board}.bamboohr.com/careers/{job_id}",
            "published_at": entry.get("datePosted"),
            "description": "",
            "date_source": "BambooHR listing",
        })

    return jobs


def get_pinpoint_jobs(company):
    board = company["board"]
    url = company.get("url") or f"https://{board}.pinpointhq.com/postings.json"
    data = fetch_json(url)
    jobs = []

    for entry in data.get("data") or []:
        loc = entry.get("location") or {}
        location = loc.get("name") or ", ".join(
            p for p in (loc.get("city"), loc.get("province")) if p
        )
        description = " ".join([
            entry.get("description") or "",
            entry.get("key_responsibilities") or "",
            entry.get("skills_knowledge_expertise") or "",
        ])
        jobs.append({
            "id": str(entry["id"]),
            "title": entry.get("title", ""),
            "location": location,
            "url": entry.get("url") or "",
            "published_at": entry.get("published_at") or entry.get("created_at"),
            "description": clean_html(description),
            "date_source": "Publication date",
        })

    return jobs


def get_breezy_jobs(company):
    board = company["board"]
    url = company.get("url") or f"https://{board}.breezy.hr/json"
    entries = fetch_json(url)
    if not isinstance(entries, list):
        entries = entries.get("jobs") or []
    jobs = []

    for entry in entries:
        loc = entry.get("location") or {}
        location = loc.get("name") or ", ".join(
            p for p in (loc.get("city"), loc.get("state"), loc.get("country")) if p
        )
        jobs.append({
            "id": str(entry.get("id") or entry.get("friendly_id") or entry.get("url")),
            "title": entry.get("name", ""),
            "location": location,
            "url": entry.get("url") or "",
            "published_at": entry.get("published_date") or entry.get("creation_date"),
            "description": "",
            "date_source": "Publication date",
        })

    return jobs


def get_oracle_jobs(company):
    """Oracle Recruiting Cloud / Fusion CXS public careers API."""
    host = company["host"].rstrip("/")
    site = company.get("site", "CX_1")
    base = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    jobs = []
    max_pages = int(company.get("max_pages", 4))
    offset = 0
    limit = 25

    for _ in range(max_pages):
        params = urllib.parse.urlencode({
            "onlyData": "true",
            "expand": "requisitionList.secondaryLocations,flexFieldsFacet.values",
            "finder": f"findReqs;siteNumber={site},facetsList=LOCATIONS,limit={limit},offset={offset},sortBy=POSTING_DATES_DESC",
        })
        data = fetch_json(f"{base}?{params}")
        items = data.get("items") or []
        req_list = (items[0].get("requisitionList") or []) if items else []
        total = items[0].get("TotalJobsCount", 0) if items else 0

        for entry in req_list:
            req_id = str(entry.get("Id"))
            secondary = [
                loc.get("Name") for loc in (entry.get("secondaryLocations") or [])
                if isinstance(loc, dict) and loc.get("Name")
            ]
            locations = [entry.get("PrimaryLocation") or ""] + secondary
            jobs.append({
                "id": req_id,
                "title": entry.get("Title", ""),
                "location": " | ".join(loc for loc in locations if loc),
                "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{req_id}",
                "published_at": entry.get("PostedDate"),
                "description": clean_html(entry.get("ShortDescriptionStr") or ""),
                "date_source": "Oracle PostedDate",
            })

        offset += len(req_list)
        if not req_list or offset >= total:
            return jobs

    return jobs




def get_jobvite_jobs(company):
    """Jobvite public board HTML parser (stdlib only)."""
    board = company["board"].strip("/")
    url = company.get("url") or f"https://jobs.jobvite.com/{board}/jobs"
    html_text, final_url = fetch_text(url, timeout=20)
    parser = LinkExtractor()
    parser.feed(html_text)
    jobs = []
    seen_urls = set()
    pattern = re.compile(rf"/{re.escape(board)}/job/([A-Za-z0-9_-]+)", re.I)

    for href, text in parser.links:
        if not text:
            continue
        full_url = urllib.parse.urljoin(final_url, href).split("?")[0]
        match = pattern.search(urllib.parse.urlsplit(full_url).path)
        if not match or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        jobs.append({
            "id": match.group(1),
            "title": text,
            "location": "",
            "url": full_url,
            "published_at": None,
            "description": "",
            "date_source": "Jobvite board",
        })

    return jobs


def get_icims_jobs(company):
    """iCIMS public career portal HTML parser using in_iframe=1."""
    base_url = company["url"].rstrip("/")
    parsed = urllib.parse.urlsplit(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    search_url = f"{origin}/jobs/search?ss=1&in_iframe=1"
    html_text, final_url = fetch_text(search_url, timeout=20)
    parser = LinkExtractor()
    parser.feed(html_text)
    jobs = []
    seen_urls = set()
    pattern = re.compile(r"/jobs/(\d+)/[^/]+/job", re.I)

    for href, text in parser.links:
        title = re.sub(r"^Job Title\s*", "", text or "").strip()
        if not title or title.lower() in {"apply", "apply now", "view"}:
            continue
        full_url = urllib.parse.urljoin(final_url, href).split("?")[0]
        match = pattern.search(urllib.parse.urlsplit(full_url).path)
        if not match or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        jobs.append({
            "id": match.group(1),
            "title": title,
            "location": "",
            "url": full_url,
            "published_at": None,
            "description": "",
            "date_source": "iCIMS portal",
        })

    return jobs


def get_teamworkonline_jobs(company):
    """TeamWork Online public sports-team job board HTML parser."""
    url = company["url"]
    html_text, final_url = fetch_text(url, timeout=20)
    parser = LinkExtractor()
    parser.feed(html_text)
    jobs = []
    seen_urls = set()
    pattern = re.compile(r"-(\d{6,})$")

    for href, text in parser.links:
        title = (text or "").strip()
        if not title or len(title) < 4:
            continue
        full_url = urllib.parse.urljoin(final_url, href).split("?")[0]
        path = urllib.parse.urlsplit(full_url).path
        match = pattern.search(path)
        if not match or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        jobs.append({
            "id": match.group(1),
            "title": title,
            "location": "",
            "url": full_url,
            "published_at": None,
            "description": "",
            "date_source": "TeamWork Online",
        })

    return jobs


# ---------------------------------------------------------------------------
# Generic / Custom Career Site Adapters (JSON-LD, RSS/Atom, Sitemap, HTML)
# ---------------------------------------------------------------------------

def _flatten_jsonld_items(obj):
    if isinstance(obj, list):
        for item in obj:
            yield from _flatten_jsonld_items(item)
    elif isinstance(obj, dict):
        yield obj
        if "@graph" in obj:
            yield from _flatten_jsonld_items(obj["@graph"])


def _extract_jsonld_location(job_loc):
    if not job_loc:
        return ""
    if isinstance(job_loc, str):
        return job_loc
    if isinstance(job_loc, list):
        parts = [_extract_jsonld_location(item) for item in job_loc]
        return " | ".join(p for p in parts if p)
    if isinstance(job_loc, dict):
        address = job_loc.get("address")
        if isinstance(address, dict):
            parts = [
                address.get("addressLocality"),
                address.get("addressRegion"),
                address.get("addressCountry"),
            ]
            clean_parts = []
            for part in parts:
                if isinstance(part, dict):
                    part = part.get("name")
                if part:
                    clean_parts.append(str(part))
            return ", ".join(clean_parts)
        if isinstance(address, str):
            return address
        return str(job_loc.get("name") or "")
    return ""


def parse_jsonld_jobs(html, base_url):
    extractor = JSONLDExtractor()
    extractor.feed(html)
    jobs = []

    for raw in extractor.blocks:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue

        for item in _flatten_jsonld_items(data):
            raw_type = item.get("@type", "")
            types = raw_type if isinstance(raw_type, list) else [raw_type]
            if not any(str(t).lower() == "jobposting" for t in types):
                continue

            title = (item.get("title") or "").strip()
            if not title:
                continue

            raw_url = item.get("url") or base_url
            job_url = urllib.parse.urljoin(base_url, str(raw_url))

            identifier = item.get("identifier")
            if isinstance(identifier, dict):
                job_id = str(identifier.get("value") or identifier.get("name") or job_url)
            elif identifier:
                job_id = str(identifier)
            else:
                job_id = job_url

            location = _extract_jsonld_location(item.get("jobLocation"))
            if not location and item.get("jobLocationType") == "TELECOMMUTE":
                location = "Remote"

            jobs.append({
                "id": job_id,
                "title": clean_html(title),
                "location": clean_html(location),
                "url": job_url,
                "published_at": item.get("datePosted") or item.get("validThrough"),
                "description": clean_html(item.get("description") or ""),
                "date_source": "Schema.org JSON-LD",
            })

    return jobs


def parse_rss_or_atom_jobs(xml_text, default_location=""):
    root = ET.fromstring(xml_text.strip())
    jobs = []

    def local_name(tag):
        return tag.split("}", 1)[-1].lower()

    def child_text(elem, names):
        wanted = {n.lower() for n in names}
        for child in elem:
            if local_name(child.tag) in wanted:
                if child.text and child.text.strip():
                    return child.text.strip()
                href = child.attrib.get("href")
                if href:
                    return href.strip()
        return ""

    for elem in root.iter():
        tag = local_name(elem.tag)
        if tag not in ("item", "entry"):
            continue
        title = child_text(elem, ("title",))
        link = child_text(elem, ("link",))
        guid = child_text(elem, ("guid", "id")) or link
        pub_date = child_text(elem, ("pubDate", "published", "updated", "date"))
        description = child_text(elem, ("description", "summary", "content"))
        if not title or not link:
            continue
        jobs.append({
            "id": guid,
            "title": clean_html(title),
            "location": default_location,
            "url": link,
            "published_at": pub_date or None,
            "description": clean_html(description),
            "date_source": "RSS/Atom feed",
        })

    return jobs


JOB_URL_HINTS = re.compile(
    r"(?:/job[s]?/|/career[s]?/|/position[s]?/|/opening[s]?/|/opportunit|"
    r"/vacanc|/role[s]?/|/requisition|/posting[s]?/|gh_jid=|jobid=|job_id=)",
    re.I,
)
SKIP_LINK_TEXT = {
    "careers", "jobs", "search jobs", "view all jobs", "open positions",
    "learn more", "read more", "apply", "apply now", "home", "about",
    "contact", "privacy", "terms", "login", "sign in", "back", "next",
    "previous", "view all", "see all", "join us", "join our team",
}


def _infer_title_from_url(url):
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    slug = path.split("/")[-1] if path else ""
    slug = re.sub(r"^\d+[-_]+|[-_]+\d+$", "", slug)
    slug = re.sub(r"[-_]+", " ", slug).strip()
    return slug.title() if len(slug) >= 4 else ""


def parse_html_job_links(html, base_url, company):
    extractor = LinkExtractor()
    extractor.feed(html)

    url_pattern_raw = company.get("link_pattern")
    url_pattern = re.compile(url_pattern_raw, re.I) if url_pattern_raw else JOB_URL_HINTS
    url_contains = (company.get("url_contains") or "").lower()
    default_location = company.get("location") or ""
    same_domain_only = company.get("same_domain_only", True)
    base_host = urllib.parse.urlsplit(base_url).netloc.lower()
    base_clean = base_url.rstrip("/")

    seen_urls = set()
    jobs = []

    for href, text in extractor.links:
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full_url = urllib.parse.urljoin(base_url, href).split("#", 1)[0]
        if full_url.rstrip("/") == base_clean or full_url in seen_urls:
            continue

        parsed = urllib.parse.urlsplit(full_url)
        if same_domain_only and parsed.netloc.lower() != base_host:
            continue

        if url_contains and url_contains not in full_url.lower():
            continue
        if not url_pattern.search(full_url):
            continue

        title = text.strip()
        if not title or title.lower() in SKIP_LINK_TEXT or len(title) < 4:
            title = _infer_title_from_url(full_url)
        if not title or title.lower() in SKIP_LINK_TEXT:
            continue

        seen_urls.add(full_url)
        jobs.append({
            "id": full_url,
            "title": title,
            "location": default_location,
            "url": full_url,
            "published_at": None,
            "description": "",
            "date_source": "Career page HTML",
        })

    return jobs


def enrich_custom_job_detail(job, company):
    if not company.get("fetch_details", True):
        return job
    if job.get("description") and job.get("location"):
        return job

    try:
        detail_html, final_url = fetch_text(job["url"], timeout=20)
        jsonld_jobs = parse_jsonld_jobs(detail_html, final_url)
        if jsonld_jobs:
            best = jsonld_jobs[0]
            job["title"] = best["title"] or job["title"]
            job["location"] = best["location"] or job["location"]
            job["description"] = best["description"] or job["description"]
            job["published_at"] = best["published_at"] or job["published_at"]
            job["date_source"] = "Schema.org JSON-LD (detail page)"
            return job

        meta = MetaDescriptionExtractor()
        meta.feed(detail_html)
        if not job["description"] and meta.description:
            job["description"] = clean_html(meta.description)
    except (OSError, ValueError):
        pass

    return job


def _detect_ats_from_html(html, url):
    combined = f"{url}\n{html}"

    patterns = [
        ("greenhouse", r"(?:boards\.greenhouse\.io|job-boards\.greenhouse\.io)/([a-zA-Z0-9_-]+)"),
        ("lever", r"jobs\.lever\.co/([a-zA-Z0-9_-]+)"),
        ("ashby", r"jobs\.ashbyhq\.com/([a-zA-Z0-9_.-]+)"),
        ("workable", r"apply\.workable\.com/([a-zA-Z0-9_-]+)"),
        ("smartrecruiters", r"jobs\.smartrecruiters\.com/([a-zA-Z0-9_-]+)"),
        ("recruitee", r"https?://([a-zA-Z0-9_-]+)\.recruitee\.com"),
        ("bamboohr", r"https?://([a-zA-Z0-9_-]+)\.bamboohr\.com/careers"),
        ("pinpoint", r"https?://([a-zA-Z0-9_-]+)\.pinpointhq\.com"),
        ("breezy", r"https?://([a-zA-Z0-9_-]+)\.breezy\.hr"),
    ]
    for ats_name, pattern in patterns:
        match = re.search(pattern, combined, re.I)
        if match:
            return {"ats": ats_name, "board": match.group(1)}

    wd_match = re.search(
        r"https?://([a-zA-Z0-9-]+)\.wd(\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([a-zA-Z0-9_-]+)",
        combined,
        re.I,
    )
    if wd_match:
        return {
            "ats": "workday",
            "board": wd_match.group(1),
            "shard": int(wd_match.group(2)),
            "site": wd_match.group(3),
        }

    return None


def get_rss_jobs(company):
    xml_text, _ = fetch_text(company["url"])
    return parse_rss_or_atom_jobs(xml_text, default_location=company.get("location") or "")


def get_sitemap_jobs(company):
    xml_text, _ = fetch_text(company["url"])
    root = ET.fromstring(xml_text.strip())
    url_pattern_raw = company.get("link_pattern")
    url_pattern = re.compile(url_pattern_raw, re.I) if url_pattern_raw else JOB_URL_HINTS
    url_contains = (company.get("url_contains") or "").lower()
    default_location = company.get("location") or ""
    jobs = []

    for elem in root.iter():
        if elem.tag.split("}", 1)[-1].lower() != "url":
            continue
        loc = ""
        lastmod = None
        for child in elem:
            name = child.tag.split("}", 1)[-1].lower()
            if name == "loc" and child.text:
                loc = child.text.strip()
            elif name == "lastmod" and child.text:
                lastmod = child.text.strip()
        if not loc:
            continue
        if url_contains and url_contains not in loc.lower():
            continue
        if not url_pattern.search(loc):
            continue
        jobs.append({
            "id": loc,
            "title": _infer_title_from_url(loc),
            "location": default_location,
            "url": loc,
            "published_at": lastmod,
            "description": "",
            "date_source": "XML Sitemap",
        })

    return jobs


def get_custom_site_jobs(company):
    url = company["url"]
    text, final_url = fetch_text(url)

    stripped = text.lstrip()
    if stripped.startswith("<?xml") or stripped.startswith("<rss") or stripped.startswith("<feed"):
        if "<urlset" in stripped[:1000].lower():
            return get_sitemap_jobs({**company, "url": final_url})
        return parse_rss_or_atom_jobs(text, default_location=company.get("location") or "")

    detected = _detect_ats_from_html(text, final_url)
    if detected and company.get("auto_detect_ats", True):
        merged = dict(company)
        merged.update(detected)
        return get_jobs(merged)

    jsonld_jobs = parse_jsonld_jobs(text, final_url)
    if jsonld_jobs:
        return jsonld_jobs

    jobs = parse_html_job_links(text, final_url, company)
    max_details = int(company.get("max_detail_fetches", 25))
    fetched = 0
    for job in jobs:
        if fetched >= max_details:
            break
        if already_notified(company["name"], job["id"]):
            continue
        if find_keywords(job["title"], EXCLUDED_TITLE_KEYWORDS):
            continue
        enrich_custom_job_detail(job, company)
        fetched += 1

    return jobs


def get_jobs(company):
    ats = (company.get("ats") or "auto").lower()

    if ats == "greenhouse":
        board = company["board"]
        url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
        return [
            {
                "id": str(job["id"]),
                "title": job["title"],
                "location": (job.get("location") or {}).get("name", ""),
                "url": job["absolute_url"],
                "published_at": job.get("first_published"),
                "description": clean_html(job.get("content", "")),
                "date_source": "First published",
            }
            for job in fetch_json(url).get("jobs") or []
        ]

    if ats == "ashby":
        board = company["board"]
        url = f"https://api.ashbyhq.com/posting-api/job-board/{board}"
        jobs = []
        for job in fetch_json(url).get("jobs") or []:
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
        return jobs

    if ats == "lever":
        board = company["board"]
        url = f"https://api.lever.co/v0/postings/{board}?mode=json"
        jobs = []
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
            for section in job.get("lists") or []:
                description_parts.append(section.get("text") or "")
                description_parts.append(section.get("content") or "")

            jobs.append({
                "id": job["id"],
                "title": job["text"],
                "location": (job.get("categories") or {}).get("location", ""),
                "url": job["hostedUrl"],
                "published_at": published,
                "description": clean_html(" ".join(description_parts)),
                "date_source": "Creation date",
            })
        return jobs

    if ats == "smartrecruiters":
        return get_smartrecruiters_jobs(company)
    if ats == "workday":
        return get_workday_jobs(company)
    if ats == "workable":
        return get_workable_jobs(company)
    if ats == "recruitee":
        return get_recruitee_jobs(company)
    if ats == "bamboohr":
        return get_bamboohr_jobs(company)
    if ats == "pinpoint":
        return get_pinpoint_jobs(company)
    if ats == "breezy":
        return get_breezy_jobs(company)
    if ats == "oracle":
        return get_oracle_jobs(company)

    if ats == "jobvite":
        return get_jobvite_jobs(company)

    if ats == "icims":
        return get_icims_jobs(company)

    if ats == "teamworkonline":
        return get_teamworkonline_jobs(company)
    if ats == "rss":
        return get_rss_jobs(company)
    if ats == "sitemap":
        return get_sitemap_jobs(company)
    if ats in ("custom", "auto", "jsonld", "html"):
        return get_custom_site_jobs(company)

    raise ValueError(f"Unsupported ATS: {ats}")


# ---------------------------------------------------------------------------
# Filtering & Scoring
# ---------------------------------------------------------------------------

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

DEFAULT_EXCLUDED_TITLE_KEYWORDS = [
    "senior", "sr", "staff", "principal", "director", "manager", "head of",
    "vice president", "vp", "chief", "software engineer", "engineering intern",
    "mechanical engineer", "electrical engineer", "hardware engineer",
    "spacecraft", "technician", "attorney", "legal counsel",
]

EXCLUDED_TITLE_KEYWORDS = sorted(set(
    DEFAULT_EXCLUDED_TITLE_KEYWORDS
    + [w.lower() for w in filters.get("exclude_titles", [])]
))

ALL_RELEVANT_TITLE_KEYWORDS = sorted(set(
    DIRECT_TITLE_KEYWORDS
    + TITLE_KEYWORDS
    + [t.lower() for t in filters.get("titles", [])]
))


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

    direct_titles = set(DIRECT_TITLE_KEYWORDS + [t.lower() for t in filters.get("titles", [])])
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


def matches_location(job, allow_unknown=False):
    location = (job.get("location") or "").strip().lower()
    if not location:
        return allow_unknown

    # Prevent San Jose, Costa Rica ("san jose, cr") from matching Bay Area San Jose, CA.
    if re.search(r"san jose\s*,\s*(?:cr\b|costa rica\b)", location):
        cleaned = re.sub(r"san jose\s*,\s*(?:cr\b|costa rica\b)", "", location)
        return any(keyword.lower() in cleaned for keyword in filters["locations"])

    return any(keyword.lower() in location for keyword in filters["locations"])


def needs_posting_detail(job, location_unknown=False):
    """Only fetch expensive detail pages (Workday/SmartRecruiters) when title looks relevant."""
    title = job.get("title") or ""
    if find_keywords(title, EXCLUDED_TITLE_KEYWORDS):
        return False
    if not find_keywords(title, ALL_RELEVANT_TITLE_KEYWORDS):
        return False
    return (location_unknown or matches_location(job)) and recent_or_undated(job["published_at"])


# ---------------------------------------------------------------------------
# Notifications & Retrieval
# ---------------------------------------------------------------------------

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
            f"Location: {job['location'] or 'Unknown (review link)'}",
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


def _select_workday_batch(workday_companies):
    if args.all_workday or len(workday_companies) <= WORKDAY_BATCH_SIZE:
        return workday_companies
    num_groups = (len(workday_companies) + WORKDAY_BATCH_SIZE - 1) // WORKDAY_BATCH_SIZE
    group_idx = int(now.timestamp() // 3600) % num_groups
    selected = [c for i, c in enumerate(workday_companies) if i % num_groups == group_idx]
    print(
        f"Workday rotation: checking batch {group_idx + 1}/{num_groups} "
        f"({len(selected)} of {len(workday_companies)} Workday companies this hour; "
        f"full cycle every {num_groups} hours)."
    )
    return selected


def retrieve_companies():
    # Run ALL non-Workday boards in full parallel, while Workday checks one rotating
    # batch per hour sequentially through the global rate gate.
    workday_companies = [c for c in companies if (c.get("ats") or "").lower() == "workday"]
    other_companies = [c for c in companies if (c.get("ats") or "").lower() != "workday"]
    selected_workday = _select_workday_batch(workday_companies)

    max_workers = max(1, min(args.workers, 32))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(retrieve_company, c) for c in other_companies]
        for future in futures:
            yield future.result()

    for company in selected_workday:
        yield retrieve_company(company)


def display_job(job, date_verified=True):
    print("=" * 60)
    print(f"COMPANY: {job['company']}")
    print(f"TITLE: {job['title']}")
    print(f"LOCATION: {job['location'] or 'Unknown (review link)'}")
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


# ---------------------------------------------------------------------------
# Main Run
# ---------------------------------------------------------------------------

matches = []
undated_review = []
failed_list = []
total_jobs = 0
successful_companies = 0
failed_companies = 0
older_jobs = 0
low_matches = 0
excluded_jobs = 0
title_matches = 0
description_matches = 0

for company, jobs, retrieval_error in retrieve_companies():
    print(f"\nChecking {company['name']} ({company.get('ats', 'auto')})...")

    try:
        if retrieval_error is not None:
            raise retrieval_error

        total_jobs += len(jobs)
        successful_companies += 1
        print(f"Retrieved {len(jobs)} jobs.")

        allow_unknown_loc = bool(company.get("allow_unknown_location", False))

        for job in jobs:
            if not matches_location(job, allow_unknown=allow_unknown_loc):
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
        failed_list.append((company["name"], str(error)))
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
    print(f"\nDry run: {len(pending_notifications)} jobs would be emailed.")
elif pending_notifications:
    try:
        send_email(pending_notifications)
        notified_ts = datetime.now(timezone.utc).isoformat()
        for job in pending_notifications:
            key = job["history_key"]
            seen_jobs[key]["notified_at"] = notified_ts
        emails_sent = 1
    except Exception as error:
        email_error = error
        print(f"Email delivery failed: {error}")
else:
    print("\nNo new matching jobs to email.")

if not args.dry_run:
    tmp_path = "seen_jobs.json.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(seen_jobs, f, indent=2)
    os.replace(tmp_path, "seen_jobs.json")

print(f"\nFound {len(matches)} relevant jobs posted within {MAX_AGE_DAYS} days.\n")
for job in matches:
    display_job(job)

print(f"\nFound {len(undated_review)} relevant jobs requiring posting date review.\n")
for job in undated_review:
    display_job(job, date_verified=False)

if failed_list:
    print("\nFAILED COMPANIES:")
    for name, err in failed_list:
        print(f"  - {name}: {err}")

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