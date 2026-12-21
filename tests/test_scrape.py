from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import scrape
import db
from conftest import make_job


def test_bad_item_is_skipped_without_aborting_the_rest_of_the_source(monkeypatch, cfg):
    """Regression test for #30: one malformed raw item used to raise
    uncaught out of the per-item loop, aborting every remaining item from
    that source (and any sources after it in the same run)."""
    good_1 = {
        "source": "testsrc", "external_id": "1", "url": "https://example.com/1",
        "title": "Urban Designer", "company": "Acme", "location": "Vancouver, BC",
        "description": "Design streetscapes.",
    }
    # Missing "source" — raw_to_job's `raw["source"]` KeyErrors immediately.
    bad = {"external_id": "2", "url": "https://example.com/2"}
    good_2 = {
        "source": "testsrc", "external_id": "3", "url": "https://example.com/3",
        "title": "Landscape Architect", "company": "Acme", "location": "Vancouver, BC",
        "description": "Design parks.",
    }

    real_connect = db.connect
    monkeypatch.setattr(scrape, "SOURCES", {"testsrc": lambda cfg: [good_1, bad, good_2]})
    monkeypatch.setattr(db, "connect", lambda *a, **kw: real_connect(":memory:"))
    cfg["enrichment"]["enabled"] = False

    stats = scrape.run(["testsrc"], cfg, dry_run=True)

    assert stats["fetched"] == 3
    # Both good items made it through as previews; the bad one was skipped.
    assert len(stats["previews"]) == 2
    titles = {job.title for _is_new, job in stats["previews"]}
    assert titles == {"Urban Designer", "Landscape Architect"}


def test_a_dedup_failure_does_not_lose_the_run(monkeypatch, cfg):
    def fail(conn, cfg):
        raise RuntimeError("bad dedup")

    connect = db.connect
    checked = []
    monkeypatch.setattr(scrape, "SOURCES", {"testsrc": lambda cfg: []})
    monkeypatch.setattr(db, "connect", lambda *a, **kw: connect(":memory:"))
    monkeypatch.setattr(scrape.dedup, "run", fail)
    monkeypatch.setattr(scrape.linkcheck, "run", lambda conn, cfg, batch_size: (
        checked.append(1) or {"checked": 0, "dead": 0}))
    assert scrape.run(["testsrc"], cfg)["duplicates"] == 0
    assert checked == [1]


def test_salary_falls_back_to_the_description(cfg):
    raw = {"source": "testsrc", "external_id": "1", "title": "Planner", "company": "Acme",
           "location": "Vancouver, BC", "description": "Salary: $80,000 - $90,000"}
    assert scrape.raw_to_job({**raw, "salary_raw": "CAD 5000 monthly"}, cfg).salary_min == 80000
    assert scrape.raw_to_job({**raw, "salary_raw": "USD 90000 yearly"}, cfg).salary_min is None


@pytest.mark.parametrize("key, calls, errors", [(None, 0, 1), ("test-key", 2, 0)])
def test_a_missing_key_is_reported_once(monkeypatch, cfg, caplog, key, calls, errors):
    raws = [{"source": "testsrc", "external_id": str(n), "title": "Planner", "company": f"Firm {n}",
             "location": "Vancouver, BC", "description": ""} for n in range(2)]
    connect, enriched = db.connect, []
    monkeypatch.setattr(scrape, "SOURCES", {"testsrc": lambda cfg: raws})
    monkeypatch.setattr(db, "connect", lambda *a, **kw: connect(":memory:"))
    monkeypatch.setattr(scrape.config, "env", lambda name, default=None, **kw: key)
    monkeypatch.setattr(scrape.enrichment, "enrich", lambda job, cfg: enriched.append(job) or {})
    cfg["enrichment"]["enabled"] = True
    cfg["link_check"] = {"enabled": False}
    assert scrape.run(["testsrc"], cfg)["new"] == 2
    assert len(enriched) == calls
    assert caplog.text.count("ANTHROPIC_API_KEY") == errors


@pytest.mark.parametrize("days_ago, expected", [
    (7, 192),            # a normal week keeps the configured window
    (20, 21 * 24),       # a gap is covered, plus a day
    (200, 45 * 24),      # but not without limit
    (None, 192),         # first ever run
])
def test_search_window_covers_the_time_since_the_last_run(cfg, days_ago, expected):
    conn = db.connect(":memory:")
    db.init_db(conn)
    cfg["jobspy"] = {"hours_old": 192}
    if days_ago is not None:
        when = datetime.now(timezone.utc) - timedelta(days=days_ago)
        db.upsert(conn, make_job(source="indeed", scraped_at=when))
    db.upsert(conn, make_job(source="pibc"))  # other sources don't count
    hours = scrape._lookback_cfg(conn, "indeed", cfg)["jobspy"]["hours_old"]
    assert abs(hours - expected) <= 1
    assert cfg["jobspy"]["hours_old"] == 192


def test_backup_still_happens_when_the_digest_fails(monkeypatch, cfg):
    import digest

    def fail(cfg):
        raise RuntimeError("bad digest")

    backups = []
    monkeypatch.setattr("sys.argv", ["scrape.py", "--all", "--digest"])
    monkeypatch.setattr(scrape.config, "load_config", lambda: cfg)
    monkeypatch.setattr(scrape, "run", lambda sources, cfg: dict.fromkeys(
        ("fetched", "new", "updated", "enriched", "duplicates", "links_checked", "links_dead"), 0))
    monkeypatch.setattr(digest, "run", fail)
    monkeypatch.setattr(db, "backup_db", lambda: backups.append(1))
    with pytest.raises(RuntimeError):
        scrape.main()
    assert backups == [1]
