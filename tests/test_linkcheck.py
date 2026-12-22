from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import requests

import db
import linkcheck
from conftest import make_job


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    yield c
    c.close()


class _FakeResp:
    def __init__(self, status_code, text="", url="https://example.com/job/1"):
        self.status_code = status_code
        self.text = text
        self.url = url


def _fake_get(status_code, text="", url="https://example.com/job/1"):
    return lambda *a, **kw: _FakeResp(status_code, text, url)


def _boom(*a, **kw):
    raise requests.exceptions.ConnectionError("boom")


def test_check_url_404_is_dead(monkeypatch):
    monkeypatch.setattr(linkcheck.requests, "get", _fake_get(404))
    assert linkcheck.check_url("https://example.com/job/1") is True


def test_check_url_200_is_alive(monkeypatch):
    monkeypatch.setattr(linkcheck.requests, "get", _fake_get(200))
    assert linkcheck.check_url("https://example.com/job/1") is False


def test_check_url_bot_blocked_is_inconclusive(monkeypatch):
    """403 (or any other 4xx we don't explicitly trust) must not be treated as
    dead — an anti-scraping block looks identical to a real 403 and would
    otherwise wrongly bury a live posting."""
    monkeypatch.setattr(linkcheck.requests, "get", _fake_get(403))
    assert linkcheck.check_url("https://example.com/job/1") is None


def test_check_url_retries_once_when_rate_limited(monkeypatch):
    monkeypatch.setattr(linkcheck.time, "sleep", lambda seconds: None)
    responses = iter([_FakeResp(429), _FakeResp(404)])
    monkeypatch.setattr(linkcheck.requests, "get", lambda *a, **kw: next(responses))
    assert linkcheck.check_url("https://example.com/job/1") is True


def test_check_url_network_error_is_inconclusive(monkeypatch):
    monkeypatch.setattr(linkcheck.requests, "get", _boom)
    assert linkcheck.check_url("https://example.com/job/1") is None


def test_check_url_empty_url_is_inconclusive():
    assert linkcheck.check_url("") is None


@pytest.mark.parametrize("text", [
    "<p>No longer accepting applications</p>",
    "<p>Sorry, this position has been filled.</p>",
    "<h1>This job has expired</h1>",
    "<p>The posting is no longer available.</p>",
])
def test_check_url_page_that_says_closed_is_dead(monkeypatch, text):
    monkeypatch.setattr(linkcheck.requests, "get", _fake_get(200, text))
    assert linkcheck.check_url("https://example.com/job/1") is True


@pytest.mark.parametrize("text", [
    "<p>Applications are reviewed until the position is filled.</p>",
    "<p>Open until the position has been filled.</p>",
    "<p>This posting will remain open until filled. Closed on weekends.</p>",
    "<script>var msg = 'No longer accepting applications';</script><p>Apply now</p>",
])
def test_check_url_open_posting_wording_is_alive(monkeypatch, text):
    monkeypatch.setattr(linkcheck.requests, "get", _fake_get(200, text))
    assert linkcheck.check_url("https://example.com/job/1") is False


def test_check_url_linkedin_redirects(monkeypatch):
    expired = "https://ca.linkedin.com/jobs/planner-jobs?trk=expired_jd_redirect"
    monkeypatch.setattr(linkcheck.requests, "get", _fake_get(200, url=expired))
    assert linkcheck.check_url("https://www.linkedin.com/jobs/view/1") is True
    wall = "https://www.linkedin.com/authwall?trk=x"
    monkeypatch.setattr(linkcheck.requests, "get", _fake_get(200, url=wall))
    assert linkcheck.check_url("https://www.linkedin.com/jobs/view/1") is None


def test_run_marks_dead_job_and_never_rechecks_it(conn, cfg, monkeypatch):
    job = make_job()
    db.upsert(conn, job)
    calls = {"n": 0}

    def fake_check(url, blocked=None):
        calls["n"] += 1
        return True
    monkeypatch.setattr(linkcheck, "check_url", fake_check)

    stats = linkcheck.run(conn, cfg)
    assert stats == {"checked": 1, "dead": 1, "inconclusive": 0}
    assert db.get(conn, job.id).link_dead is True

    # A second run must skip it — link_dead jobs are never re-checked.
    stats2 = linkcheck.run(conn, cfg)
    assert stats2 == {"checked": 0, "dead": 0, "inconclusive": 0}
    assert calls["n"] == 1


def test_run_skips_jobs_checked_recently(conn, cfg, monkeypatch):
    job = make_job()
    db.upsert(conn, job)
    db.set_link_dead(conn, job.id, False)  # "confirmed alive just now"

    calls = {"n": 0}
    def fake_check(url, blocked=None):
        calls["n"] += 1
        return True
    monkeypatch.setattr(linkcheck, "check_url", fake_check)

    stats = linkcheck.run(conn, cfg)
    assert stats == {"checked": 0, "dead": 0, "inconclusive": 0}
    assert calls["n"] == 0


def test_run_rechecks_after_recheck_interval_elapses(conn, cfg, monkeypatch):
    job = make_job()
    db.upsert(conn, job)
    db.set_link_dead(conn, job.id, False)
    stale_check = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    conn.execute("UPDATE jobs SET link_checked_at = ? WHERE id = ?", (stale_check, job.id))
    conn.commit()

    monkeypatch.setattr(linkcheck, "check_url", lambda url, blocked=None: True)
    stats = linkcheck.run(conn, cfg)
    assert stats["checked"] == 1
    assert stats["dead"] == 1


def test_run_skips_dismissed_and_duplicate_jobs(conn, cfg, monkeypatch):
    dismissed = make_job()
    dup = make_job()
    keeper = make_job()
    for j in (dismissed, dup, keeper):
        db.upsert(conn, j)
    db.set_state(conn, dismissed.id, dismissed=True)
    db.set_duplicate(conn, dup.id, keeper.id)

    monkeypatch.setattr(linkcheck, "check_url", lambda url, blocked=None: True)
    stats = linkcheck.run(conn, cfg)
    assert stats["checked"] == 1  # only `keeper`


def test_run_inconclusive_keeps_verdict_but_counts_as_checked(conn, cfg, monkeypatch):
    job = make_job()
    db.upsert(conn, job)

    monkeypatch.setattr(linkcheck, "check_url", lambda url, blocked=None: None)
    stats = linkcheck.run(conn, cfg)
    assert stats == {"checked": 1, "dead": 0, "inconclusive": 1}
    fetched = db.get(conn, job.id)
    assert fetched.link_dead is False
    assert fetched.link_checked_at is not None


@pytest.mark.parametrize("html, closed", [
    ("<p>This position has\n      been filled.</p>", True),
    ("<p>No longer accepting&nbsp;applications</p>", True),
    ("<p>Open until the\n  position has been filled.</p>", False),
    ("<p>Accepted until the job posting has been closed.</p>", False),
    ("<p>Interviews begin once a position has been filled.</p>", False),
    ('<div style="display: none">This job is no longer available</div><p>Apply</p>', False),
    ("<div hidden>This job has expired</div><p>Apply</p>", False),
])
def test_says_closed(html, closed):
    assert linkcheck._says_closed(html) is closed


def test_rate_limited_site_is_skipped_for_the_rest_of_the_run(conn, cfg, monkeypatch):
    for n in range(3):
        db.upsert(conn, make_job(url=f"https://www.linkedin.com/jobs/view/{n}"))
    db.upsert(conn, make_job(url="https://example.com/job/1"))
    asked = []

    def fake_get(url, **kw):
        asked.append(url)
        return _FakeResp(429 if "linkedin" in url else 200, url=url)
    monkeypatch.setattr(linkcheck.requests, "get", fake_get)
    monkeypatch.setattr(linkcheck.time, "sleep", lambda seconds: None)
    linkcheck.run(conn, cfg)
    assert len([u for u in asked if "linkedin" in u]) == 2  # one try, one retry
    assert "https://example.com/job/1" in asked


def test_relisted_dead_job_is_checked_again(conn, cfg, monkeypatch):
    job = make_job()
    db.upsert(conn, job)
    db.set_link_dead(conn, job.id, True)
    monkeypatch.setattr(linkcheck, "check_url", lambda url, blocked=None: False)
    assert linkcheck.run(conn, cfg)["checked"] == 0
    db.upsert(conn, make_job(source=job.source, external_id=job.external_id))
    linkcheck.run(conn, cfg)
    assert db.get(conn, job.id).link_dead is False


def test_run_handles_a_checked_date_without_a_time_zone(conn, cfg, monkeypatch):
    never, naive = make_job(), make_job()
    for job in (never, naive):
        db.upsert(conn, job)
    conn.execute("UPDATE jobs SET link_checked_at = '2026-01-01T00:00:00' WHERE id = ?", (naive.id,))
    monkeypatch.setattr(linkcheck.requests, "get", _fake_get(200))
    assert linkcheck.run(conn, cfg)["checked"] == 2
