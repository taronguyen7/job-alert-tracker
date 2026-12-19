import json
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

USER_AGENT = "Mozilla/5.0 (compatible; JobAlertTrackerDiscovery/1.0)"

NEW_COMPANIES = [
    "Salesforce",
    "Adobe",
    "Workday",
    "Oracle",
    "SAP",
    "Microsoft",
    "Atlassian",
    "Asana",
    "Notion",
    "Airtable",
    "Figma",
    "Canva",
    "Miro",
    "DocuSign",
    "PandaDoc",
    "Zoom",
    "HubSpot",
    "Braze",
    "Iterable",
    "Klaviyo",
    "Demandbase",
    "6sense",
    "Gong",
    "Clari",
    "Affinity",
    "Rippling",
    "Deel",
    "Gusto",
    "Intercom",
    "Webflow",
    "Eightfold AI",
    "Ironclad",
    "Culture Amp",
    "Lattice",
    "Envoy",
    "Front",
    "Dialpad",
    "8x8",
    "Five9",
    "Talkdesk",
    "OpenAI",
    "Anthropic",
    "Perplexity",
    "Scale AI",
    "Databricks",
    "Snowflake",
    "DataRobot",
    "Dataiku",
    "H2O.ai",
    "Together AI",
    "Cohere",
    "Hugging Face",
    "Anyscale",
    "Weights & Biases",
    "Domino Data Lab",
    "Snorkel AI",
    "Labelbox",
    "Fivetran",
    "Airbyte",
    "dbt Labs",
    "Alation",
    "Atlan",
    "SingleStore",
    "ThoughtSpot",
    "Sigma Computing",
    "Omni",
    "Hex",
    "Amplitude",
    "Cloudflare",
    "Datadog",
    "Confluent",
    "MongoDB",
    "Redis",
    "Cockroach Labs",
    "GitHub",
    "GitLab",
    "JFrog",
    "Harness",
    "Postman",
    "Vercel",
    "Glean",
    "Writer",
    "Cerebras Systems",
    "Groq",
    "Deepgram",
    "Stripe",
    "PayPal",
    "Visa",
    "Mastercard",
    "Affirm",
    "SoFi",
    "Robinhood",
    "Chime",
    "Plaid",
    "Brex",
    "Ramp",
    "Mercury",
    "Upgrade",
    "Upstart",
    "LendingClub",
    "Credit Karma",
    "Intuit",
    "NerdWallet",
    "Marqeta",
    "BILL",
    "Adyen",
    "Wise",
    "Coinbase",
    "Ripple",
    "Figure Technology Solutions",
    "Blend",
    "EarnIn",
    "Varo Bank",
    "Wealthfront",
    "Carta",
    "Bluevine",
    "Modern Treasury",
    "Finix",
    "Highnote",
    "TabaPay",
    "JPMorgan Chase",
    "Bank of America",
    "Wells Fargo",
    "Citigroup",
    "Goldman Sachs",
    "Morgan Stanley",
    "Charles Schwab",
    "Fidelity Investments",
    "BlackRock",
    "First Citizens Bank",
    "East West Bank",
    "Western Alliance Bank",
    "Comerica",
    "PNC Financial Services",
    "HSBC",
    "UBS",
    "BNY",
    "State Street",
    "American Express",
    "CSAA Insurance Group",
    "GEICO",
    "Progressive",
    "Allstate",
    "State Farm",
    "Liberty Mutual",
    "Travelers",
    "Chubb",
    "The Hartford",
    "Farmers Insurance",
    "Patelco Credit Union",
    "Stanford Federal Credit Union",
    "Technology Credit Union",
    "San Francisco Federal Credit Union",
    "Redwood Credit Union",
    "Provident Credit Union",
    "Palo Alto Networks",
    "SentinelOne",
    "Zscaler",
    "Fortinet",
    "Check Point Software",
    "Okta",
    "CyberArk",
    "Tenable",
    "Qualys",
    "Rapid7",
    "Proofpoint",
    "Abnormal AI",
    "Snyk",
    "Vanta",
    "Drata",
    "Secureframe",
    "Illumio",
    "Rubrik",
    "Cohesity",
    "Wiz",
    "Tanium",
    "Barracuda Networks",
    "ExtraHop",
    "Infoblox",
    "Malwarebytes",
    "Amazon",
    "Walmart",
    "Target",
    "Costco",
    "Albertsons Companies",
    "Grocery Outlet",
    "Trader Joe's",
    "Whole Foods Market",
    "Pet Food Express",
    "Petco",
    "ThredUp",
    "The RealReal",
    "Allbirds",
    "Gap Inc.",
    "Levi Strauss & Co.",
    "Williams-Sonoma",
    "RH",
    "World Market",
    "Sephora",
    "Ulta Beauty",
    "Nordstrom",
    "Macy's",
    "Ross Stores",
    "TJX Companies",
    "Etsy",
    "eBay",
    "Poshmark",
    "Mercari",
    "Instacart",
    "DoorDash",
    "Faire",
    "Whatnot",
    "Shopify",
    "Backcountry",
    "Janie and Jack",
    "Clorox",
    "Procter & Gamble",
    "Unilever",
    "Nestlé",
    "PepsiCo",
    "Coca-Cola",
    "Ghirardelli",
    "See's Candies",
    "Peet's Coffee",
    "Blue Bottle Coffee",
    "Philz Coffee",
    "Impossible Foods",
    "Amy's Kitchen",
    "Guayakí Yerba Mate",
    "Traditional Medicinals",
    "Clover Sonoma",
    "Straus Family Creamery",
    "Torani",
    "Monin",
    "Lagunitas Brewing Company",
    "Del Monte Foods",
    "Dreyer's Grand Ice Cream",
    "Diamond Foods",
    "Benefit Cosmetics",
    "Kaiser Permanente",
    "Sutter Health",
    "Stanford Health Care",
    "UCSF Health",
    "El Camino Health",
    "John Muir Health",
    "Blue Shield of California",
    "Delta Dental",
    "UnitedHealth Group",
    "Health Net",
    "Genentech",
    "Gilead Sciences",
    "BioMarin",
    "10x Genomics",
    "Abbott",
    "Johnson & Johnson",
    "Medtronic",
    "Intuitive Surgical",
    "Agilent Technologies",
    "Thermo Fisher Scientific",
    "Bio-Rad Laboratories",
    "Illumina",
    "Guardant Health",
    "Natera",
    "Penumbra",
    "Exelixis",
    "Sangamo Therapeutics",
    "Denali Therapeutics",
    "Revolution Medicines",
    "Arcellx",
    "BridgeBio",
    "Alumis",
    "Freenome",
    "Hinge Health",
    "Omada Health",
    "Apple",
    "NVIDIA",
    "AMD",
    "Intel",
    "Applied Materials",
    "Lam Research",
    "KLA",
    "Marvell Technology",
    "Broadcom",
    "Qualcomm",
    "Texas Instruments",
    "Micron Technology",
    "Western Digital",
    "Sandisk",
    "Seagate Technology",
    "Cisco",
    "Arista Networks",
    "Supermicro",
    "Dell Technologies",
    "HP Inc.",
    "Hewlett Packard Enterprise",
    "Synopsys",
    "Cadence Design Systems",
    "Synaptics",
    "Coherent",
    "Keysight Technologies",
    "OmniVision Technologies",
    "Rambus",
    "Credo Technology",
    "Astera Labs",
    "Ayar Labs",
    "Lightmatter",
    "Advantest",
    "Teradyne",
    "Tesla",
    "Lucid Motors",
    "Rivian",
    "Waymo",
    "Zoox",
    "Aurora Innovation",
    "Nuro",
    "Kodiak Robotics",
    "Gatik",
    "Applied Intuition",
    "Aeva",
    "Ouster",
    "Samsara",
    "Lime",
    "Figure AI",
    "Skydio",
    "Dexterity",
    "Bright Machines",
    "Zipline",
    "Serve Robotics",
    "Lanteris Space Systems",
    "Lockheed Martin",
    "Northrop Grumman",
    "Boeing",
    "RTX",
    "BAE Systems",
    "Astranis",
    "Capella Space",
    "Muon Space",
    "Astra",
    "Aetherflux",
    "Loft Orbital",
    "LeoLabs",
    "Reliable Robotics",
    "Archer Aviation",
    "Joby Aviation",
    "Wisk Aero",
    "DHL Supply Chain",
    "FedEx",
    "UPS",
    "Flexport",
    "Uber",
    "Lyft",
    "Matson",
    "Expeditors",
    "CEVA Logistics",
    "GXO Logistics",
    "Ryder",
    "C.H. Robinson",
    "Kuehne+Nagel",
    "Deloitte",
    "PwC",
    "EY",
    "KPMG",
    "Accenture",
    "McKinsey & Company",
    "Boston Consulting Group",
    "Bain & Company",
    "ZS Associates",
    "Slalom",
    "Protiviti",
    "Robert Half",
    "BDO",
    "RSM",
    "Grant Thornton",
    "Google",
    "Meta",
    "Netflix",
    "LinkedIn",
    "TikTok",
    "Pinterest",
    "Snap",
    "Reddit",
    "Discord",
    "Twitch",
    "Roblox",
    "Electronic Arts",
    "Ubisoft",
    "Niantic Spatial",
    "Scopely",
    "Pixar",
    "Lucasfilm",
    "Golden State Warriors",
    "San Francisco Giants",
    "San Francisco 49ers",
    "San Jose Sharks",
    "San Jose Earthquakes",
    "Bay FC",
    "San Francisco Chronicle",
    "PG&E",
    "Chevron",
    "Bloom Energy",
    "Enphase Energy",
    "NextEra Energy",
    "Silicon Valley Clean Energy",
    "Peninsula Clean Energy",
    "MCE",
    "Turner Construction",
    "DPR Construction",
    "Swinerton",
    "Webcor",
    "Hensel Phelps",
    "Clark Construction",
    "Skanska",
    "Gilbane",
    "CBRE",
    "Cushman & Wakefield",
    "Prologis",
    "Essex Property Trust",
    "AvalonBay Communities",
    "Equity Residential",
    "Compass",
    "Redfin",
]


def slug_candidates(name):
    cleaned = name.replace("&", "and").replace("'", "").replace(".", "")
    cleaned = cleaned.replace("é", "e").replace("í", "i")
    words = re.findall(r"[a-zA-Z0-9]+", cleaned.lower())
    if not words:
        return []

    stop_words = {"inc", "co", "corp", "corporation", "company", "companies", "group", "llc", "technologies"}
    core_words = [w for w in words if w not in stop_words] or words

    candidates = []
    for base in ("".join(words), "-".join(words), "".join(core_words), "-".join(core_words)):
        if base and base not in candidates:
            candidates.append(base)
    if len(words) > 1:
        for suffix in ("hq", "ai", "inc"):
            extra = "".join(core_words) + suffix
            if extra not in candidates:
                candidates.append(extra)
    return candidates


def fetch_json_ok(url, timeout=8):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.load(resp)
    except Exception:
        return None


def probe_company(name):
    slugs = slug_candidates(name)

    for slug in slugs:
        # 1. Greenhouse
        data = fetch_json_ok(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
        if isinstance(data, dict) and data.get("jobs"):
            return {"name": name, "ats": "greenhouse", "board": slug}

        # 2. Ashby
        data = fetch_json_ok(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        if isinstance(data, dict) and data.get("jobs"):
            return {"name": name, "ats": "ashby", "board": slug}

        # 3. Lever
        data = fetch_json_ok(f"https://api.lever.co/v0/postings/{slug}?mode=json")
        if isinstance(data, list) and len(data) > 0:
            return {"name": name, "ats": "lever", "board": slug}

        # 4. Workable
        data = fetch_json_ok(f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
        if isinstance(data, dict) and data.get("jobs"):
            return {"name": name, "ats": "workable", "board": slug}

        # 5. SmartRecruiters
        data = fetch_json_ok(
            f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1"
        )
        if isinstance(data, dict) and data.get("totalFound", 0) > 0:
            return {"name": name, "ats": "smartrecruiters", "board": slug}

        # 6. Recruitee
        data = fetch_json_ok(f"https://{slug}.recruitee.com/api/offers/")
        if isinstance(data, dict) and data.get("offers"):
            return {"name": name, "ats": "recruitee", "board": slug}

        # 7. BambooHR
        data = fetch_json_ok(f"https://{slug}.bamboohr.com/careers/list")
        if isinstance(data, dict) and data.get("result"):
            return {"name": name, "ats": "bamboohr", "board": slug}

        # 8. Pinpoint
        data = fetch_json_ok(f"https://{slug}.pinpointhq.com/postings.json")
        if isinstance(data, dict) and data.get("data"):
            return {"name": name, "ats": "pinpoint", "board": slug}

        # 9. Breezy
        data = fetch_json_ok(f"https://{slug}.breezy.hr/json")
        if isinstance(data, list) and len(data) > 0:
            return {"name": name, "ats": "breezy", "board": slug}

    return None


def main():
    with open("companies.json", encoding="utf-8") as f:
        existing = json.load(f)

    existing_by_name = {c["name"].lower().strip(): c for c in existing}
    to_check = [name for name in NEW_COMPANIES if name.lower().strip() not in existing_by_name]

    print(f"Existing companies kept: {len(existing)}")
    print(f"New unique companies to probe: {len(to_check)}")

    found = []
    missing = []
    start = time.monotonic()

    with ThreadPoolExecutor(max_workers=16) as executor:
        futures = {executor.submit(probe_company, name): name for name in to_check}
        for i, future in enumerate(as_completed(futures), start=1):
            name = futures[future]
            result = future.result()
            if result:
                found.append(result)
                print(f"[{i}/{len(to_check)}] FOUND  {name} -> {result['ats']}:{result['board']}")
            else:
                missing.append(name)
                print(f"[{i}/{len(to_check)}] MISS   {name}")

    merged = list(existing) + sorted(found, key=lambda c: c["name"].lower())
    with open("companies.json", "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False)

    with open("needs_url.json", "w", encoding="utf-8") as f:
        json.dump(sorted(missing, key=str.lower), f, indent=2, ensure_ascii=False)

    elapsed = time.monotonic() - start
    print("\n" + "=" * 60)
    print(f"Done in {elapsed:.1f}s")
    print(f"Verified & added to companies.json: {len(found)}")
    print(f"Total companies in companies.json:  {len(merged)}")
    print(f"Saved to needs_url.json (Workday/Oracle/custom sites): {len(missing)}")
    print("=" * 60)


if __name__ == "__main__":
    main()
