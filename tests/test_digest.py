from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import db
import digest
import linkcheck
from conftest import make_job


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    yield c
    c.close()


def _add(conn, **overrides):
    job = make_job(**{"score": 0.9, **overrides})
    db.upsert(conn, job)
    return job


def _days_ago(n):
    return datetime.now(timezone.utc) - timedelta(days=n)


def _ids(jobs):
    return [j.id for j in jobs]


def test_removed_and_unlisted_postings_are_left_out(conn, cfg):
    live = _add(conn)
    removed = _add(conn)
    db.set_link_dead(conn, removed.id, True)
    _add(conn, scraped_at=_days_ago(20))
    primary, _near, _tracked = digest.select(conn, cfg)
    assert _ids(primary) == [live.id]


def test_emailed_posting_is_not_suggested_again(conn, cfg):
    first = _add(conn)
    db.mark_emailed(conn, [first.id])
    db.upsert(conn, make_job(source=first.source, external_id=first.external_id, score=0.9))
    second = _add(conn)
    assert _ids(digest.select(conn, cfg)[0]) == [second.id]

    cfg["delivery"]["repeat_listings"] = True
    assert set(_ids(digest.select(conn, cfg)[0])) == {first.id, second.id}


def test_kept_copy_of_an_emailed_duplicate_is_not_suggested(conn, cfg):
    emailed, keeper = _add(conn), _add(conn)
    db.mark_emailed(conn, [emailed.id])
    db.set_duplicate(conn, emailed.id, keeper.id)
    assert digest.select(conn, cfg)[0] == []


def test_verify_drops_closed_postings_and_fills_from_the_next(conn, cfg, monkeypatch):
    cfg["delivery"]["max_jobs_in_digest"] = 2
    closed = _add(conn, score=0.95)
    unknown = _add(conn, score=0.9)
    alive = _add(conn, score=0.85)
    results = {closed.url: True, unknown.url: None, alive.url: False}
    monkeypatch.setattr(linkcheck, "check_url", lambda url, blocked=None: results[url])
    primary, _near, _tracked = digest.select(conn, cfg, verify=True)
    assert _ids(primary) == [unknown.id, alive.id]
    assert db.get(conn, closed.id).link_dead is True


def test_old_unanswered_applications_leave_the_tracker(conn, cfg):
    recent = _add(conn, stage="applied", stage_at=_days_ago(10))
    _add(conn, stage="applied", stage_at=_days_ago(90))
    interviewing = _add(conn, stage="interviewing", stage_at=_days_ago(90))
    _primary, _near, tracked = digest.select(conn, cfg)
    assert set(_ids(tracked)) == {recent.id, interviewing.id}


@pytest.mark.parametrize("sent", [True, False])
def test_postings_count_as_emailed_only_if_the_email_sent(conn, cfg, monkeypatch, sent):
    job = _add(conn)
    cfg["delivery"]["send_email"] = True
    marked = []
    monkeypatch.setattr(digest.db, "connect", lambda: conn)
    monkeypatch.setattr(digest.db, "mark_emailed", lambda _conn, ids: marked.extend(ids))
    monkeypatch.setattr(linkcheck, "check_url", lambda url, blocked=None: False)
    monkeypatch.setattr(digest, "send_email", lambda *a: sent)
    digest.run(cfg, write=False)
    assert marked == ([job.id] if sent else [])


def test_older_database_gains_the_emailed_column(conn):
    conn.execute("ALTER TABLE jobs DROP COLUMN emailed_at")
    db.init_db(conn)
    job = _add(conn)
    db.mark_emailed(conn, [job.id])
    assert db.get(conn, job.id).emailed_at is not None


def test_same_job_advertised_again_much_later_is_suggested(conn, cfg):
    old, again = _add(conn), _add(conn)
    db.mark_emailed(conn, [old.id])
    conn.execute("UPDATE jobs SET emailed_at = ? WHERE id = ?", (_days_ago(200).isoformat(), old.id))
    db.set_duplicate(conn, old.id, again.id)
    assert _ids(digest.select(conn, cfg)[0]) == [again.id]


def test_second_digest_on_the_same_day_keeps_the_first_file(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(digest, "__file__", str(tmp_path / "digest.py"))
    first = digest.write_file("first", cfg)
    second = digest.write_file("second", cfg)
    assert first.read_text() == "first" and second.read_text() == "second"


def test_near_misses_are_checked_and_emailed_once(conn, cfg, monkeypatch):
    cfg["delivery"]["show_near_misses"] = True
    closed, live = _add(conn, score=0.4), _add(conn, score=0.3)
    results = {closed.url: True, live.url: False}
    monkeypatch.setattr(linkcheck, "check_url", lambda url, blocked=None: results[url])
    assert _ids(digest.select(conn, cfg, verify=True)[1]) == [live.id]
    db.mark_emailed(conn, [live.id])
    assert digest.select(conn, cfg)[1] == []
    assert _ids(digest.select(conn, cfg, include_emailed=True)[1]) == [live.id]


def test_a_failed_digest_releases_the_database(tmp_path, cfg, monkeypatch):
    path = tmp_path / "jobs.db"
    connect = db.connect
    monkeypatch.setattr(db, "connect", lambda: connect(path))

    def fail_mid_write(conn, *args, **kwargs):
        conn.execute("BEGIN EXCLUSIVE")
        raise RuntimeError("stopped")

    monkeypatch.setattr(digest, "select", fail_mid_write)
    with pytest.raises(RuntimeError) as error:  # keeps the traceback, and so the frame, alive
        digest.run(cfg)
    assert error.value
    db.backup_db(path, timeout=0.1)
