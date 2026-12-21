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

_METRO_RE = re.compile(r"\b(?:" + "|".join(map(re.escape, METRO_CITIES)) + r")\b", re.I)
_BC_RE = re.compile(r"\b(?:bc|b\.c\.|british columbia|canada)(?!\w)", re.I)
# Several Metro Vancouver city names exist elsewhere (Vancouver WA, Richmond VA).
_FOREIGN_RE = re.compile(
    r"\b(?:wa|va|ca|washington|virginia|california|usa|u\.s\.|united states|uk|england"
    r"|united kingdom|australia)(?!\w)", re.I)
_PROVINCES = {"AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT"}
_CANADA_RE = re.compile(r"\bcanada\b", re.I)
_REMOTE_RE = re.compile(r"\bremote\b", re.I)
# "Remote" with no country is only kept when the posting says Canada is fine.
_CANADA_OK_RE = re.compile(
    r"\b(?:based|located|resid\w+|live|living|work|working|remote\w*|eligible|authori[sz]ed|hiring)\b"
    r"[^.\n]{0,60}\bcanada\b", re.I)


def _text(markup: str) -> str:
    return BeautifulSoup(markup or "", "lxml").get_text("\n", strip=True)


def _is_local(place: str, country: str) -> bool:
    if not _METRO_RE.search(place):
        return False
    if country and country.upper() not in ("CA", "CAN", "CANADA"):
        return False
    return bool(_BC_RE.search(place)) or bool(country) or not _FOREIGN_RE.search(place)


def _location(places: list[str], *, country: str, workplace: str, description: str) -> str | None:
    """The part of a posting's location worth keeping, or None to skip it.
    ``workplace`` is the system's own remote/hybrid/on-site label, if it has one."""
    workplace = workplace.lower()
    local = [p for p in places if _is_local(p, country)]
    if local:
        label = {"remote": " (Remote)", "hybrid": " (Hybrid)"}.get(workplace, "")
        return "; ".join(dict.fromkeys(local)) + label

    if workplace != "remote" and not any(_REMOTE_RE.search(p) for p in places):
        return None
    if any(_CANADA_RE.search(p) for p in places) or country.upper() in ("CA", "CAN", "CANADA"):
        return "Remote (Canada)"
    return "Remote (Canada)" if _CANADA_OK_RE.search(description) else None


def _iso(value) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _greenhouse(fetcher: Fetcher, board: dict) -> list[dict]:
    data = fetcher.get_json(
        f"https://boards-api.greenhouse.io/v1/boards/{board['board']}/jobs", {"content": "true"})
    out = []
    for job in data["jobs"]:
        name = (job.get("location") or {}).get("name") or ""
        out.append({
            "id": job["id"], "url": job.get("absolute_url", ""), "title": job.get("title", ""),
            "places": re.split(r"\s*[;|]\s*", name),
            # Greenhouse sends the description as escaped HTML.
            "description": _text(html.unescape(job.get("content") or "")),
            # updated_at moves whenever the employer edits, so it isn't a posting date.
            "posted_at": _iso(job.get("first_published")),
        })
    return out


def _lever(fetcher: Fetcher, board: dict) -> list[dict]:
    data = fetcher.get_json(
        f"https://api.lever.co/v0/postings/{board['board']}", {"mode": "json"})
    out = []
    for job in data:
        cats = job.get("categories") or {}
        sections = [job.get("descriptionPlain") or ""]
        sections += [f"{s.get('text', '')}\n{_text(s.get('content', ''))}" for s in job.get("lists") or []]
        sections.append(job.get("additionalPlain") or "")
        pay = job.get("salaryRange") or {}
        created = job.get("createdAt")
        out.append({
            "id": job["id"], "url": job.get("hostedUrl", ""), "title": job.get("text", ""),
            "places": cats.get("allLocations") or [cats.get("location") or ""],
            # One country for the whole posting, so it can't vouch for a list of places.
            "country": (job.get("country") or "") if len(cats.get("allLocations") or []) < 2 else "",
            "workplace": job.get("workplaceType") or "",
            "description": "\n\n".join(s for s in sections if s.strip()),
            "posted_at": datetime.fromtimestamp(created / 1000, timezone.utc) if created else None,
            "salary_raw": _pay(pay.get("min"), pay.get("max"), pay.get("currency"), pay.get("interval")),
        })
    return out


def _ashby(fetcher: Fetcher, board: dict) -> list[dict]:
    data = fetcher.get_json(
        f"https://api.ashbyhq.com/posting-api/job-board/{board['board']}",
        {"includeCompensation": "true"})
    out = []
    for job in data["jobs"]:
        if job.get("isListed") is False:
            continue
        places = []
        for loc in [job, *(job.get("secondaryLocations") or [])]:
            address = loc.get("address") or {}
            address = address.get("postalAddress") or address
            parts = [loc.get("location"), address.get("addressRegion"), address.get("addressCountry")]
            places.append(", ".join(p for p in parts if p))
        out.append({
            "id": job["id"], "url": job.get("jobUrl", ""), "title": job.get("title", ""),
            "places": places,
            "workplace": job.get("workplaceType") or "",
            "description": job.get("descriptionPlain") or _text(job.get("descriptionHtml") or ""),
            "posted_at": _iso(job.get("publishedAt")),
            "salary_raw": (job.get("compensation") or {}).get("scrapeableCompensationSalarySummary"),
        })
    return out


def _adp(fetcher: Fetcher, board: dict) -> list[dict]:
    # ccId picks one of an employer's career centres, e.g. head office or stores.
    query = {"cid": board["board"], "ccId": board.get("center", "19000101_000001"),
             "lang": "en_CA", "locale": "en_CA"}
    jobs: dict[str, dict] = {}
    for _ in range(_ADP_MAX_PAGES):  # ADP sends about 20 at a time whatever $top says
        data = fetcher.get_json(_ADP_API, {**query, "$top": 20, "$skip": len(jobs)})
        page = {j["itemID"]: j for j in data.get("jobRequisitions") or [] if j.get("itemID")}
        if not page.keys() - jobs.keys():
            break
        jobs.update(page)
        if len(jobs) >= ((data.get("meta") or {}).get("totalNumber") or float("inf")):
            break

    out = []
    for item_id, job in jobs.items():
        places, country = [], ""
        for loc in job.get("requisitionLocations") or []:
            address = loc.get("address") or {}
            province = (address.get("countrySubdivisionLevel1") or {}).get("codeValue")
            country = country or ("CA" if province in _PROVINCES else "")
            places.append(", ".join(p for p in (address.get("cityName"), province) if p)
                          or (loc.get("nameCode") or {}).get("shortName") or "")
        title = job.get("requisitionTitle", "")
        workplace = next((w for w in ("remote", "hybrid") if w in title.lower()), "")
        if _location(places, country=country, workplace=workplace, description="") is None:
            continue  # the description takes a request each, so skip the rest early
        try:
            detail = fetcher.get_json(f"{_ADP_API}/{item_id}", query)
        except Exception as e:  # noqa: BLE001 - the listing is still useful without it
            log.warning("%s: no description for %s: %s", board["name"], title, e)
            detail = {}
        fields = {(f.get("nameCode") or {}).get("codeValue"): f.get("stringValue")
                  for f in (job.get("customFieldGroup") or {}).get("stringFields") or []}
        grade = job.get("payGradeRange") or {}
        low, high = grade.get("minimumRate") or {}, grade.get("maximumRate") or {}
        params = f"cid={query['cid']}&ccId={query['ccId']}&type=MP&lang=en_CA"
        if fields.get("ExternalJobID"):
            params += f"&jobId={fields['ExternalJobID']}"
        interval = "hourly" if "hour" in (fields.get("SalaryRange") or "").lower() else "yearly"
        out.append({
            "id": item_id, "url": f"{_ADP_JOB}?{params}", "title": title,
            "places": places, "country": country, "workplace": workplace,
            "description": _text(detail.get("requisitionDescription") or "") or title,
            "posted_at": _iso(job.get("postDate")),
            "salary_raw": _pay(low.get("amountValue"), high.get("amountValue"),
                               low.get("currencyCode") or high.get("currencyCode"), interval),
        })
    return out


def _pay(low, high, currency, interval) -> str | None:
    amounts = [f"{a:.2f}".removesuffix(".00") for a in (low, high) if a]
    if not amounts:
        return None
    unit = "hourly" if "hour" in (interval or "").lower() else "yearly"
    return f"{currency or ''} {' - '.join(amounts)} {unit}".strip()


_SYSTEMS = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby, "adp": _adp}


def fetch(cfg: dict) -> list[dict]:
    fetcher = Fetcher(min_interval=1.0)
    out: list[dict] = []
    for board in cfg.get("company_boards") or []:
        name = board.get("name") or board.get("board")
        read = _SYSTEMS.get(board.get("system"))
        if read is None or not board.get("board"):
            log.warning("%s: needs a board and a system (one of %s)", name, ", ".join(_SYSTEMS))
            continue
        try:
            jobs = read(fetcher, {**board, "name": name})
        except Exception as e:  # noqa: BLE001 - one employer's outage shouldn't lose the rest
            log.warning("%s (%s): fetch failed: %s", name, board["system"], e)
            continue
        kept = 0
        for job in jobs:
            location = _location(
                job["places"], country=job.get("country", ""),
                workplace=job.get("workplace", ""), description=job["description"])
            if location is None or not job["title"]:
                continue
            kept += 1
            out.append({
                "source": SOURCE,
                "external_id": f"{board['system']}:{board['board']}:{job['id']}",
                "url": job["url"],
                "title": job["title"],
                "company": name,
                "location": location,
                "description": job["description"],
                "posted_at": job["posted_at"],
                "salary_raw": job.get("salary_raw"),
            })
        log.info("%s (%s): %d postings, %d in reach", name, board["system"], len(jobs), kept)
    return out
