from __future__ import annotations

import html

import pytest
import requests

import linkcheck
from scrape import raw_to_job
from scrapers import source_company_boards as boards
from scrapers.base import Fetcher


def _fetch(monkeypatch, cfg, board, respond):
    """Run fetch() for one employer, with respond(url, params) as the network."""
    monkeypatch.setattr(Fetcher, "get_json", lambda self, url, params=None: respond(url, params or {}))
    return boards.fetch({**cfg, "company_boards": [board]})


@pytest.mark.parametrize("places, country, workplace, description, expected", [
    (["Vancouver, British Columbia, Canada"], "", "", "", "Vancouver, British Columbia, Canada"),
    (["North Vancouver, BC (Corporate)"], "CA", "hybrid", "", "North Vancouver, BC (Corporate) (Hybrid)"),
    (["Vancouver"], "", "", "", "Vancouver"),
    (["Toronto, Ontario, Canada", "Vancouver, BC"], "", "", "", "Vancouver, BC"),
    (["Remote - Canada"], "", "", "", "Remote (Canada)"),
    (["Toronto, ON"], "CA", "remote", "", "Remote (Canada)"),
    (["Remote"], "", "", "You can be based anywhere in the US or Canada.", "Remote (Canada)"),
    # Same city names elsewhere, and remote jobs that never mention Canada.
    (["Vancouver, WA"], "", "", "", None),
    (["Richmond, Virginia"], "", "", "", None),
    (["Surrey, England"], "", "", "", None),
    (["Vancouver"], "US", "", "", None),
    (["Toronto, Ontario, Canada"], "", "", "", None),
    (["San Francisco, New York or Remote"], "", "", "", None),
    (["Remote"], "", "", "We opened a Canada office in 2024.", None),
    ([""], "", "", "", None),
])
def test_only_reachable_places_are_kept(places, country, workplace, description, expected):
    assert boards._location(places, country=country, workplace=workplace,
                            description=description) == expected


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
                 "workplaceType": "hybrid", "createdAt": 1790359545028, "descriptionPlain": "Improve things.",
                 "categories": {"location": "North Vancouver, BC", "allLocations": ["North Vancouver, BC"]},
                 "lists": [{"text": "Compensation:", "content": "<li>CAD$82,000 - CAD$108,000</li>"}],
                 "additionalPlain": "Benefits."}]
    [raw] = _fetch(monkeypatch, cfg, {"name": "Acme", "system": "lever", "board": "acme"}, respond)
    job = raw_to_job(raw, cfg)
    assert job.location_normalized == "Hybrid"
    assert (job.salary_min, job.salary_max) == (82000, 108000)
    assert "Improve things." in job.description and "Benefits." in job.description


def test_ashby_uses_every_location_and_skips_unlisted(monkeypatch, cfg):
    def respond(url, params):
        base = {"jobUrl": "https://jobs.ashbyhq.com/acme/x", "descriptionPlain": "Text", "workplaceType": "OnSite",
                "publishedAt": "2026-12-01T10:00:00.000+00:00", "location": "New York",
                "address": {"postalAddress": {"addressCountry": "USA"}},
                "secondaryLocations": [{"location": "Vancouver", "address": {
                    "addressRegion": "British Columbia", "addressCountry": "Canada"}}]}
        return {"jobs": [{**base, "id": "1", "title": "Ops", "isListed": True},
                         {**base, "id": "2", "title": "Hidden", "isListed": False}]}
    [job] = _fetch(monkeypatch, cfg, {"name": "Acme", "system": "ashby", "board": "acme"}, respond)
    assert job["title"] == "Ops"
    assert job["location"] == "Vancouver, British Columbia, Canada"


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


def test_adp_only_opens_reachable_jobs_and_survives_a_failed_one(monkeypatch, cfg):
    opened = []

    def respond(url, params):
        if "/job-requisitions/" in url:
            opened.append(url)
            raise requests.ConnectionError("down")
        return {"jobRequisitions": [_adp_job(1, "Edmonton", "AB"), _adp_job(2),
                                    _adp_job(3, "Toronto", "ON", "Buyer (Remote)")]}
    jobs = _fetch(monkeypatch, cfg, {"name": "Co-op", "system": "adp", "board": "cid"}, respond)
    assert [j["location"] for j in jobs] == ["Vancouver, BC", "Remote (Canada)"]
    assert len(opened) == 2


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
    ([_Response(404)], 1),
])
def test_get_json_retries_only_what_may_recover(monkeypatch, replies, calls):
    monkeypatch.setattr("scrapers.base.time.sleep", lambda s: None)
    fetcher, made = Fetcher(min_interval=0), []
    monkeypatch.setattr(fetcher.session, "get", lambda *a, **k: made.append(1) or replies[len(made) - 1])
    if replies[-1].status_code == 404:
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
