from __future__ import annotations

import html

import pytest
import requests

import db
import linkcheck
import scrape
from scrape import raw_to_job
from scrapers import source_company_boards as boards
from scrapers.base import Fetcher


def _fetch(monkeypatch, cfg, board, respond):
    """Run fetch() for one employer, with respond(url, params) as the network."""
    monkeypatch.setattr(Fetcher, "get_json", lambda self, url, params=None: respond(url, params or {}))
    return boards.fetch({**cfg, "company_boards": [board]})


@pytest.mark.parametrize("place, expected", [
    ("Vancouver, British Columbia, Canada", True),
    ("North Vancouver, BC (Corporate)", True),
    ("Vancouver", True),
    ("Vancouver, CA", True),
    ("Burnaby, Canada", True),
    ("Vancouver (VAN)", True),
    ("Delta DC", True),
    ("Richmond Hill, Ontario, Canada", False),
    ("Richmond Hill", False),
    ("Vancouver Island, BC", False),
    ("Vancouver, WA", False),
    ("US-WA-Vancouver", False),
    ("Richmond, Virginia", False),
    ("Richmond, TX", False),
    ("Richmond, CA", False),
    ("Delta, CO", False),
    ("Surrey, GB", False),
    ("Surrey, England", False),
    ("Toronto, Ontario, Canada", False),
    ("", False),
])
def test_is_local(place, expected):
    assert boards._is_local(place) is expected


CANADA = "Remote (Canada)"


@pytest.mark.parametrize("places, extra, expected", [
    (["North Vancouver, BC (Corporate)"], {"workplace": "hybrid"}, "North Vancouver, BC (Corporate) (Hybrid)"),
    (["Toronto, ON; Vancouver, BC"], {}, "Vancouver, BC"),
    (["Burnaby or Remote (US only)"], {}, "Burnaby"),
    (["Remote - Canada"], {}, CANADA),
    (["Remote, US or Canada"], {}, CANADA),
    (["Remote - British Columbia"], {}, CANADA),
    (["Toronto, ON (Remote)"], {}, CANADA),
    (["Toronto", "Montreal"], {"country": "CA", "workplace": "remote"}, CANADA),
    (["Remote"], {"description": "You can be based anywhere in the US or Canada."}, CANADA),
    # Remote jobs that rule Canada out or never offer it.
    (["Remote"], {"description": "Our offices are located in Canada and Spain."}, None),
    (["Remote"], {"description": "We work with retailers across the US and Canada."}, None),
    (["Remote - US"], {"description": "Remote across the US and Canada."}, None),
    (["Remote"], {"description": "We are not able to hire candidates based in Canada."}, None),
    (["Austin"], {"country": "US", "workplace": "remote", "description": "Live in Canada"}, None),
    (["San Francisco, New York or Remote"], {}, None),
    (["Toronto, Ontario, Canada"], {}, None),
])
def test_location(places, extra, expected):
    assert boards._location(places, **extra) == expected


def test_text_keeps_a_sentence_on_one_line():
    assert boards._text("<p>Based in <strong>Canada</strong></p><ul><li>One</li><li>Two<br>Three</li></ul>") \
        == "Based in Canada\nOne\nTwo\nThree"


def test_greenhouse(monkeypatch, cfg):
    def respond(url, params):
        assert url == "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
        return {"jobs": [
            {"id": 1, "title": "Planner", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1",
             "location": {"name": "Toronto, Ontario, Canada; Vancouver, British Columbia, Canada"},
             "content": html.escape("<p>Plan &amp; build</p>"),
             "first_published": "2026-12-01T10:00:00-05:00", "updated_at": "2026-12-20T10:00:00-05:00"},
            {"id": 2, "title": "Sales", "location": {"name": "New York"}, "content": ""},
        ]}
    [job] = _fetch(monkeypatch, cfg, {"name": "Acme", "system": "greenhouse", "board": "acme"}, respond)
    assert job["company"] == "Acme"
    assert job["external_id"] == "greenhouse:acme:1"
    assert job["location"] == "Vancouver, British Columbia, Canada"
    assert job["description"] == "Plan & build"
    assert job["posted_at"].day == 1


def test_lever_reads_pay_and_hybrid(monkeypatch, cfg):
    def respond(url, params):
        return [{"id": "a1", "text": "Analyst", "hostedUrl": "https://jobs.lever.co/acme/a1", "country": "CA",
                 "workplaceType": "hybrid", "createdAt": 1790359545028, "descriptionPlain": "Improve our seasonal collections.",
                 "categories": {"commitment": "Full-time", "location": "North Vancouver, BC", "allLocations": ["North Vancouver, BC"]},
                 "lists": [{"text": "Compensation:", "content": "<li>CAD$82,000 - CAD$108,000</li>"}],
                 "additionalPlain": "Benefits."}]
    [raw] = _fetch(monkeypatch, cfg, {"name": "Acme", "system": "lever", "board": "acme"}, respond)
    job = raw_to_job(raw, cfg)
    assert job.location_normalized == "Hybrid"
    assert job.employment_type == "full_time"  # not "seasonal"
    assert (job.salary_min, job.salary_max) == (82000, 108000)
    assert "Improve our seasonal" in job.description and "Benefits." in job.description


def test_ashby_uses_every_location_and_skips_unlisted(monkeypatch, cfg):
    def respond(url, params):
        base = {"jobUrl": "https://jobs.ashbyhq.com/acme/x", "descriptionPlain": "Text", "workplaceType": "OnSite", "employmentType": "FullTime",
                "publishedAt": "2026-12-01T10:00:00.000+00:00", "location": "New York",
                "address": {"postalAddress": {"addressCountry": "USA"}},
                "secondaryLocations": [{"location": "Head Office", "address": {
                    "addressLocality": "Vancouver", "addressRegion": "British Columbia",
                    "addressCountry": "Canada"}}],
                "compensation": {"scrapeableCompensationSalarySummary": "$81K - $87K", "summaryComponents": [
                    {"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD",
                     "minValue": 81000, "maxValue": 87000}]}}
        return {"jobs": [{**base, "id": "1", "title": "Ops", "isListed": True},
                         {**base, "id": "2", "title": "Hidden", "isListed": False}]}
    [job] = _fetch(monkeypatch, cfg, {"name": "Acme", "system": "ashby", "board": "acme"}, respond)
    assert job["title"] == "Ops"
    assert job["location"] == "Head Office, Vancouver, British Columbia, Canada"
    assert job["description"].startswith("Job type: Full Time\n")
    assert raw_to_job(job, cfg).salary_min is None  # US dollars aren't recorded as Canadian


def _adp_job(n, city="Vancouver", province="BC", title="Planner"):
    return {"itemID": f"9_{n}", "requisitionTitle": title, "postDate": "2026-12-02T03:06:00",
            "requisitionLocations": [{"address": {
                "cityName": city, "countrySubdivisionLevel1": {"codeValue": province}}}],
            "payGradeRange": {"minimumRate": {"amountValue": 75500.0, "currencyCode": "CAD"},
                              "maximumRate": {"amountValue": 90000.0, "currencyCode": "CAD"}},
            "customFieldGroup": {"stringFields": [
                {"nameCode": {"codeValue": "ExternalJobID"}, "stringValue": str(500 + n)},
                {"nameCode": {"codeValue": "SalaryRange"}, "stringValue": "75500.00 to 90000.00 (CAD) Annually"}]}}


@pytest.mark.parametrize("first_row", [0, 1])
def test_adp_reads_every_page_once(monkeypatch, cfg, first_row):
    """Accounts differ on whether $skip counts from 0 or 1, so both must work."""
    listing = [_adp_job(n) for n in range(45)]

    def respond(url, params):
        if "/job-requisitions/" in url:
            return {"requisitionDescription": "<p>Lay out stores</p>"}
        start = max(0, params["$skip"] - first_row)
        return {"jobRequisitions": listing[start:start + 20], "meta": {"totalNumber": 45}}
    jobs = _fetch(monkeypatch, cfg, {"name": "Co-op", "system": "adp", "board": "cid", "center": "7_2"}, respond)
    assert len(jobs) == len({j["external_id"] for j in jobs}) == 45
    assert jobs[0]["description"] == "Lay out stores"
    assert jobs[0]["url"].endswith("cid=cid&ccId=7_2&type=MP&lang=en_CA&jobId=500")
    assert raw_to_job(jobs[0], cfg).salary_max == 90000


@pytest.mark.parametrize("label, description, expected", [
    ("Full Time", "Provide relief coverage as needed for seasonal launches.", "full_time"),
    ("Temporary Full-Time", "", "temporary"),
    ("Part-time", "Benefits for full-time staff.", "part_time"),
    ("Corporate", "This is a casual role.", "casual"),
    (None, "This is a full-time role.", "full_time"),
])
def test_stated_job_type_beats_the_description(cfg, label, description, expected):
    raw = {"source": "x", "external_id": "1", "title": "Planner", "description": description, "job_type": label}
    assert raw_to_job(raw, cfg).employment_type == expected


def test_adp_only_opens_reachable_jobs(monkeypatch, cfg):
    opened = []
    unnamed = _adp_job(4, None)
    unnamed["requisitionLocations"][0]["nameCode"] = {"shortName": "Vancouver, BC, CA"}
    unclear = _adp_job(5, None)
    unclear["requisitionLocations"][0]["nameCode"] = {"shortName": "Remote"}

    def respond(url, params):
        if "/job-requisitions/" in url:
            opened.append(url)
            return {"requisitionDescription": "<p>You can live anywhere in Canada.</p>"}
        return {"jobRequisitions": [_adp_job(1, "Edmonton", "AB"), _adp_job(2),
                                    _adp_job(3, "Toronto", "ON", "Buyer (Remote)"), unnamed, unclear]}
    jobs = _fetch(monkeypatch, cfg, {"name": "Co-op", "system": "adp", "board": "cid"}, respond)
    assert [j["location"] for j in jobs] == ["Vancouver, BC", CANADA, "Vancouver, BC, CA", CANADA]
    assert len(opened) == 4


def test_a_bad_adp_posting_is_skipped_but_still_counts_as_open(monkeypatch, cfg):
    def respond(url, params):
        if url.endswith("9_1"):
            raise requests.ConnectionError("down")
        if "/job-requisitions/" in url:
            return {"requisitionDescription": "Text"}
        return {"jobRequisitions": [_adp_job(1), _adp_job(2, title=None), _adp_job(3)]}
    [job] = _fetch(monkeypatch, cfg, {"name": "Co-op", "system": "adp", "board": "cid"}, respond)
    assert job["external_id"] == "adp:cid:19000101_000001:9_3"
    assert boards.listed == {
        "adp:cid:19000101_000001:": {f"adp:cid:19000101_000001:9_{n}" for n in (1, 2, 3)}}


def test_stored_postings_follow_the_feed(monkeypatch, cfg, tmp_path, job_factory):
    conn = db.connect(tmp_path / "jobs.db")
    db.init_db(conn)
    jobs = {i: job_factory(source=src, external_id=i) for src, i in [
        ("company_boards", "lever:acme:open"), ("company_boards", "lever:acme:gone"),
        ("company_boards", "lever:down:1"), ("linkedin", "lever:acme:other")]}
    for job in jobs.values():
        db.upsert(conn, job)
    monkeypatch.setattr(boards, "listed", {"lever:acme:": {"lever:acme:open"}})
    assert scrape._match_feeds(conn) == 1
    assert [i for i, j in jobs.items() if db.get(conn, j.id).link_dead] == ["lever:acme:gone"]

    monkeypatch.setattr(boards, "listed", {"lever:acme:": {"lever:acme:open", "lever:acme:gone"}})
    assert scrape._match_feeds(conn) == 0
    assert not db.get(conn, jobs["lever:acme:gone"].id).link_dead


def test_one_broken_employer_does_not_lose_the_others(monkeypatch, cfg):
    def respond(self, url, params=None):
        if "/gone/" in url:
            raise requests.HTTPError("404")
        return {"jobs": [{"id": 1, "title": "Planner", "location": {"name": "Burnaby, BC"}}]}
    monkeypatch.setattr(Fetcher, "get_json", respond)
    jobs = boards.fetch({**cfg, "company_boards": [
        {"name": "Gone", "system": "greenhouse", "board": "gone"},
        {"name": "Typo", "system": "greenhose", "board": "x"},
        {"name": "Fine", "system": "greenhouse", "board": "fine"}]})
    assert [j["company"] for j in jobs] == ["Fine"]


def test_nothing_configured_fetches_nothing(cfg):
    assert boards.fetch({**cfg, "company_boards": None}) == []


class _Response:
    def __init__(self, status, data=None):
        self.status_code, self._data, self.url = status, data, "https://x.test"

    def json(self):
        if self._data is None:
            raise ValueError("not JSON")
        return self._data


@pytest.mark.parametrize("replies, calls", [
    ([_Response(200), _Response(200, {"ok": 1})], 2),  # Lever sometimes answers with HTML first
    ([_Response(429), _Response(200, {"ok": 1})], 2),
    ([requests.exceptions.ChunkedEncodingError("cut off"), _Response(200, {"ok": 1})], 2),
    ([_Response(404)], 1),
])
def test_get_json_retries_only_what_may_recover(monkeypatch, replies, calls):
    monkeypatch.setattr("scrapers.base.time.sleep", lambda s: None)
    fetcher, made = Fetcher(min_interval=0), []

    def get(*args, **kwargs):
        made.append(1)
        reply = replies[len(made) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(fetcher.session, "get", get)
    if len(replies) == 1:
        with pytest.raises(requests.HTTPError):
            fetcher.get_json("https://x.test")
    else:
        assert fetcher.get_json("https://x.test") == {"ok": 1}
    assert len(made) == calls


@pytest.mark.parametrize("landed, dead", [
    ("https://job-boards.greenhouse.io/acme?error=true", True),
    ("https://job-boards.greenhouse.io/acme/jobs/1", False),
])
def test_closed_greenhouse_job_is_dead(monkeypatch, landed, dead):
    page = type("R", (), {"status_code": 200, "url": landed, "text": "<p>Jobs</p>"})()
    monkeypatch.setattr(linkcheck.requests, "get", lambda *a, **k: page)
    assert linkcheck.check_url("https://job-boards.greenhouse.io/acme/jobs/1") is dead
