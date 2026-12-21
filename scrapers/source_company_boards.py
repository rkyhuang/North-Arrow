"""Named employers' own job boards, read from their hiring system's public feed.

Most companies post through a handful of hiring systems, so one module covers
any employer on them. Which employers to follow is set by ``company_boards`` in
config.yaml; see config.example.yaml for how to find a company's board name.

  greenhouse  https://docs.greenhouse.io/job-board.html
  lever       https://github.com/lever/postings-api
  ashby       https://developers.ashbyhq.com/docs/public-job-posting-api
  adp         ADP Workforce Now's career-centre feed. ADP doesn't document it,
              so it is the likeliest of the four to change without notice.

These feeds list every opening worldwide, so only postings in Metro Vancouver, or
remote ones that name Canada, are kept.

After fetch(), ``listed`` holds every id each employer still has open, so
scrape.py can mark stored postings that have been taken down.
"""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from parsers.normalize import METRO_CITIES
from scrapers.base import Fetcher

log = logging.getLogger("scrapers.company_boards")

SOURCE = "company_boards"

_ADP_API = ("https://workforcenow.adp.com/mascsr/default/careercenter/public/events/"
            "staffing/v1/job-requisitions")
_ADP_JOB = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html"
_ADP_MAX_PAGES = 20
_ADP_CENTER = "19000101_000001"  # the usual one

# Places outside the region that contain one of its city names.
_NOT_METRO = r"(?!\s+(?:hill|island))"
_METRO_RE = re.compile(r"\b(?:" + "|".join(map(re.escape, METRO_CITIES)) + r")\b" + _NOT_METRO, re.I)
_BC_RE = re.compile(r"\bBC\b|\bB\.C\.|\bbritish columbia\b", re.I)
_CANADA_RE = re.compile(r"\bcanada\b", re.I)
# Codes are matched in capitals only, so ordinary words don't count. NL, PE and NT
# are left out because they also mean the Netherlands, Peru and part of Australia.
_PROVINCE_RE = re.compile(
    r"\b(?:AB|MB|NB|NS|ON|QC|SK)\b|\b(?i:alberta|saskatchewan|manitoba|ontario|qu[eé]bec"
    r"|new brunswick|nova scotia|newfoundland|prince edward island|yukon|nunavut"
    r"|northwest territories)\b")
_FOREIGN_RE = re.compile(
    # State and country codes, minus CA (see below) and DC (distribution centre).
    r"\b(?:A[KLRZ]|C[OT]|DE|FL|GA|HI|I[ADLN]|K[SY]|LA|M[ADEINOST]|N[CDEHJMVY]|O[HKR]|PA|RI"
    r"|S[CD]|T[NX]|UT|V[AT]|W[AIVY]|US|USA|UK|GB|UAE|AU|NSW|NZ|IE|IN)\b|\bU\.[SK]\."
    r"|\b(?i:united (?:states|kingdom)|usa|emea|apac|latam|europe|england|scotland|wales|ireland"
    r"|australia|new zealand|india|germany|france|netherlands|mexico|singapore"
    r"|washington|oregon|california|texas|colorado|virginia|new york|florida|illinois"
    r"|michigan|minnesota|ohio|indiana|kentucky|louisiana|massachusetts)\b")
# "CA" is both Canada and California. These cities have no California namesake.
_CA_MEANS_CANADA_RE = re.compile(r"\b(?:vancouver|burnaby|surrey|coquitlam)\b.*\bCA\b", re.I)
_REMOTE_RE = re.compile(r"\bremote\b", re.I)
# "Remote" with no country is only kept when the posting says Canada is fine.
_CANADA_OK_RE = re.compile(
    r"\b(?:based|located|resid\w+|live|living|remote\w*|eligible|authori[sz]ed|hire|hiring"
    r"|work (?:from|anywhere|remotely))\b[^.\n]{0,60}\bcanada\b", re.I)
_NEGATED_RE = re.compile(
    r"\b(?:not|unable|cannot|except|excluding|outside|offices?|headquartered)\b|n['’]t\b", re.I)
_OPEN_TO_CANADA = "Remote in Canada"  # a description that passes the check above

_BLOCKS = ["p", "div", "li", "ul", "ol", "tr", "table", "section", "h1", "h2", "h3", "h4", "h5", "h6"]


def _text(markup: str) -> str:
    """HTML as text, with line breaks only where a browser would show them."""
    soup = BeautifulSoup(markup or "", "lxml")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(_BLOCKS):
        block.insert_before("\n")
        block.append("\n")
    lines = (" ".join(line.split()) for line in soup.get_text().split("\n"))
    return "\n".join(line for line in lines if line)


def _is_local(place: str) -> bool:
    if not _METRO_RE.search(place):
        return False
    if _BC_RE.search(place):
        return True
    if _PROVINCE_RE.search(place) or _FOREIGN_RE.search(place):
        return False
    if re.search(r"\bCA\b", place) and not _CANADA_RE.search(place):
        return bool(_CA_MEANS_CANADA_RE.search(place))
    return True


def _names_canada(place: str) -> bool:
    return any(p.search(place) for p in (_CANADA_RE, _BC_RE, _PROVINCE_RE))


def _says_canada_is_ok(description: str) -> bool:
    return any(not _NEGATED_RE.search(description[max(0, m.start() - 40):m.end()])
               for m in _CANADA_OK_RE.finditer(description))


def _location(places: list[str], *, country: str = "", workplace: str = "",
              description: str = "") -> str | None:
    """The part of a posting's location worth keeping, or None to skip it.
    ``workplace`` is the system's own remote/hybrid/on-site label, and ``country``
    the posting's country code, if it has them."""
    workplace = workplace.lower()
    single = [part.strip() for place in places
              for part in re.split(r"[;|/&]|\b(?:or|and)\b", place)]
    local = [p for p in single if _is_local(p)]
    if local:
        label = {"remote": " (Remote)", "hybrid": " (Hybrid)"}.get(workplace, "")
        return "; ".join(dict.fromkeys(local)) + label

    remote = places if workplace == "remote" else [p for p in places if _REMOTE_RE.search(p)]
    if not remote:
        return None
    if country.upper() == "CA" or any(_names_canada(p) for p in remote):
        return "Remote (Canada)"
    if country or any(_FOREIGN_RE.search(p) for p in remote):
        return None
    if any(_names_canada(p) for p in places) or _says_canada_is_ok(description):
        return "Remote (Canada)"
    return None


def _iso(value) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _pay(low, high, currency, interval) -> str | None:
    """Pay as text parse_salary can read, always naming the currency."""
    amounts = [f"{a:.2f}".removesuffix(".00") for a in (low, high) if a]
    if not amounts:
        return None
    unit = "hourly" if "hour" in (interval or "").lower() else "yearly"
    prefix = "" if low else "up to "
    return f"{prefix}{currency or 'CAD'} {' - '.join(amounts)} {unit}"


# Each system has a function that lists an employer's openings and one that reads
# a single opening, so one odd posting can't lose the rest.

def _greenhouse_list(fetcher: Fetcher, board: dict) -> list[dict]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{board['board']}/jobs"
    return fetcher.get_json(url, {"content": "true"})["jobs"]


def _greenhouse_read(fetcher: Fetcher, board: dict, job: dict) -> dict:
    return {
        "url": job.get("absolute_url"), "title": job.get("title"),
        "places": [(job.get("location") or {}).get("name") or ""],
        # Greenhouse sends the description as escaped HTML.
        "description": _text(html.unescape(job.get("content") or "")),
        # updated_at moves whenever the employer edits, so it isn't a posting date.
        "posted_at": _iso(job.get("first_published")),
    }


def _lever_list(fetcher: Fetcher, board: dict) -> list[dict]:
    return fetcher.get_json(f"https://api.lever.co/v0/postings/{board['board']}", {"mode": "json"})


def _lever_read(fetcher: Fetcher, board: dict, job: dict) -> dict:
    cats = job.get("categories") or {}
    places = cats.get("allLocations") or [cats.get("location") or ""]
    country = job.get("country") or ""
    if len(places) == 1 and country and country.upper() != "CA":
        # The country covers the whole posting, so it only settles a lone place.
        places = [f"{places[0]}, {country.upper()}"]
    sections = [job.get("descriptionPlain") or ""]
    sections += [f"{s.get('text', '')}\n{_text(s.get('content', ''))}" for s in job.get("lists") or []]
    sections.append(job.get("additionalPlain") or "")
    pay, created = job.get("salaryRange") or {}, job.get("createdAt")
    return {
        "url": job.get("hostedUrl"), "title": job.get("text"),
        "places": places, "country": country, "workplace": job.get("workplaceType") or "",
        "description": "\n\n".join(s for s in sections if s.strip()),
        "job_type": cats.get("commitment"),
        "posted_at": datetime.fromtimestamp(created / 1000, timezone.utc) if created else None,
        "salary_raw": _pay(pay.get("min"), pay.get("max"), pay.get("currency"), pay.get("interval")),
    }


def _ashby_list(fetcher: Fetcher, board: dict) -> list[dict]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{board['board']}"
    jobs = fetcher.get_json(url, {"includeCompensation": "true"})["jobs"]
    return [j for j in jobs if j.get("isListed") is not False]


def _ashby_read(fetcher: Fetcher, board: dict, job: dict) -> dict:
    places = []
    for loc in [job, *(job.get("secondaryLocations") or [])]:
        address = loc.get("address") or {}
        address = address.get("postalAddress") or address
        parts = [loc.get("location"), address.get("addressLocality"),
                 address.get("addressRegion"), address.get("addressCountry")]
        # The label is the employer's own, and often repeats the address.
        places.append(", ".join(p for i, p in enumerate(parts)
                                if p and not any(p in (q or "") for q in parts[:i])))
    pay = next((c for c in (job.get("compensation") or {}).get("summaryComponents") or []
                if c.get("compensationType") == "Salary"), {})
    return {
        "url": job.get("jobUrl"), "title": job.get("title"),
        "places": places, "workplace": job.get("workplaceType") or "",
        "description": job.get("descriptionPlain") or _text(job.get("descriptionHtml") or ""),
        # "FullTime" -> "Full Time"
        "job_type": re.sub(r"(?<=[a-z])(?=[A-Z])", " ", job.get("employmentType") or ""),
        "posted_at": _iso(job.get("publishedAt")),
        "salary_raw": _pay(pay.get("minValue"), pay.get("maxValue"),
                           pay.get("currencyCode"), pay.get("interval")),
    }


def _adp_query(board: dict) -> dict:
    # ccId picks one of an employer's career centres, e.g. head office or stores.
    return {"cid": board["board"], "ccId": board.get("center", _ADP_CENTER),
            "lang": "en_CA", "locale": "en_CA"}


def _adp_list(fetcher: Fetcher, board: dict) -> list[dict]:
    jobs: dict[str, dict] = {}
    for _ in range(_ADP_MAX_PAGES):  # ADP sends about 20 at a time whatever $top says
        data = fetcher.get_json(_ADP_API, {**_adp_query(board), "$top": 20, "$skip": len(jobs)})
        page = {j["itemID"]: j for j in data.get("jobRequisitions") or [] if j.get("itemID")}
        if not page.keys() - jobs.keys():
            break
        jobs.update(page)
        if len(jobs) >= ((data.get("meta") or {}).get("totalNumber") or float("inf")):
            break
    return list(jobs.values())


def _adp_read(fetcher: Fetcher, board: dict, job: dict) -> dict | None:
    places = []
    for loc in job.get("requisitionLocations") or []:
        address = loc.get("address") or {}
        province = (address.get("countrySubdivisionLevel1") or {}).get("codeValue")
        label = (loc.get("nameCode") or {}).get("shortName")
        city = address.get("cityName")
        places.append(", ".join(p for p in (city, province) if p) if city else label or "")
    title = job.get("requisitionTitle") or ""
    workplace = next((w for w in ("remote", "hybrid") if w in title.lower()), "")
    # The description takes a request each, so skip what it couldn't rescue.
    if _location(places, workplace=workplace, description=_OPEN_TO_CANADA) is None:
        return None
    # A failure here skips the job until next time. Storing it without its
    # description would leave it judged on the title alone.
    query = _adp_query(board)
    detail = fetcher.get_json(f"{_ADP_API}/{job['itemID']}", query)
    if not detail.get("requisitionDescription"):
        raise ValueError("no description")

    fields = {(f.get("nameCode") or {}).get("codeValue"): f.get("stringValue")
              for f in (job.get("customFieldGroup") or {}).get("stringFields") or []}
    grade = job.get("payGradeRange") or {}
    low, high = grade.get("minimumRate") or {}, grade.get("maximumRate") or {}
    params = f"cid={query['cid']}&ccId={query['ccId']}&type=MP&lang=en_CA"
    if fields.get("ExternalJobID"):
        params += f"&jobId={fields['ExternalJobID']}"
    return {
        "url": f"{_ADP_JOB}?{params}", "title": title, "places": places, "workplace": workplace,
        "description": _text(detail["requisitionDescription"]),
        "job_type": (job.get("workLevelCode") or {}).get("shortName"),
        "posted_at": _iso(job.get("postDate")),
        "salary_raw": _pay(low.get("amountValue"), high.get("amountValue"),
                           low.get("currencyCode") or high.get("currencyCode"),
                           fields.get("SalaryRange")),
    }


_SYSTEMS = {
    "greenhouse": (_greenhouse_list, _greenhouse_read, "id"),
    "lever": (_lever_list, _lever_read, "id"),
    "ashby": (_ashby_list, _ashby_read, "id"),
    "adp": (_adp_list, _adp_read, "itemID"),
}

# Employer prefix -> the external ids it had open when fetch() last read it.
# An employer whose feed failed or came back empty is left out.
listed: dict[str, set[str]] = {}


def fetch(cfg: dict) -> list[dict]:
    fetcher = Fetcher(min_interval=1.0)
    listed.clear()
    out: list[dict] = []
    for board in cfg.get("company_boards") or []:
        name = board.get("name") or board.get("board")
        if board.get("system") not in _SYSTEMS or not board.get("board"):
            log.warning("%s: needs a board and a system (one of %s)", name, ", ".join(_SYSTEMS))
            continue
        list_jobs, read, id_key = _SYSTEMS[board["system"]]
        try:
            jobs = list_jobs(fetcher, board)
        except Exception as e:  # noqa: BLE001 - one employer's outage shouldn't lose the rest
            log.warning("%s (%s): fetch failed: %s", name, board["system"], e)
            continue
        prefix = f"{board['system']}:{board['board']}:"
        if board["system"] == "adp":  # one employer can have several centres
            prefix += f"{board.get('center', _ADP_CENTER)}:"
        if jobs:
            listed[prefix] = {f"{prefix}{j.get(id_key)}" for j in jobs}
        kept = 0
        for item in jobs:
            try:
                job = read(fetcher, board, item)
                location = job and _location(
                    job["places"], country=job.get("country", ""),
                    workplace=job.get("workplace", ""), description=job["description"])
            except Exception as e:  # noqa: BLE001 - nor one odd posting
                log.warning("%s: skipped posting %s: %s", name, item.get(id_key), e)
                continue
            if not location or not job["title"]:
                continue
            kept += 1
            description = job["description"]
            if job.get("job_type"):
                # The AI assessment only sees the description, and could otherwise
                # read a clothing company's "seasonal collections" as seasonal work.
                description = f"Job type: {job['job_type']}\n\n{description}"
            out.append({
                "source": SOURCE,
                "external_id": f"{prefix}{item[id_key]}",
                "url": job["url"] or "",
                "title": job["title"],
                "company": name,
                "location": location,
                "description": description,
                "posted_at": job["posted_at"],
                "salary_raw": job.get("salary_raw"),
                "job_type": job.get("job_type"),
            })
        log.info("%s (%s): %d postings, %d in reach", name, board["system"], len(jobs), kept)
    return out
