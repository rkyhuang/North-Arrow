"""CLI entry point: scrape -> parse/normalize -> commute -> enrich -> score -> store.

Usage:
    python scrape.py --all                run every enabled source (see config.yaml sources:)
    python scrape.py --source pibc         run a single source by name
    python scrape.py --all --digest        scrape everything, then build + email the digest
    python scrape.py --rescore             re-score stored jobs after a config/weights change (no scraping)
    python scrape.py --reenrich            force fresh Haiku enrichment on every stored job, then rescore
                                            (costs an API call per job — use after adding an enrichment field)
    python scrape.py --reenrich-missing    enrich only jobs that never got enriched (e.g. an API outage/
                                            billing lapse), leaving already-enriched jobs untouched — cheaper
                                            than --reenrich when you're just backfilling failures
    python scrape.py --dedup               re-run cross-source duplicate detection only (no scraping)
    python scrape.py --check-links         check a larger batch of postings for dead links only (no scraping)
    python scrape.py --all --dry-run       scrape + score, but write nothing and call no LLM;
                                            print a ranked preview of what a real run would store
    python scrape.py --backup              snapshot jobs.db to backups/ and exit

Every --all/--source scrape re-runs dedup.py at the end automatically (so the
DB stays clean without a separate step), checks a small batch of postings for
dead links (see linkcheck.py), and then snapshots jobs.db to backups/, giving
application-tracking data (stages/notes) a rolling two-week safety net.
"""
from __future__ import annotations

import argparse
import logging
import math
from datetime import datetime, timezone

import config
import db
import commute
import scorer
import enrichment
import dedup
import linkcheck
import logutil
from models import Job

_ENRICH_FIELDS = (
    "has_design_autonomy", "has_mixed_role", "has_variety", "is_admin_heavy",
    "is_drafting_only", "is_hierarchical", "has_values_alignment", "skills_leverage",
    "autonomy_evidence", "fit_summary", "seniority", "required_years",
    "required_credentials", "qualification", "missing_requirements",
)
from parsers.salary_cad import names_foreign_currency, parse_salary
from parsers.role_classifier import classify_role
from parsers.employment_classifier import classify_employment_type, employment_type_from_label
from parsers.org_classifier import classify_org
from parsers.normalize import normalize_location

logutil.setup_logging()
log = logging.getLogger("scrape")

# Registry of available sources -> their fetch(cfg) callables.
from scrapers import (
    source_indeed, source_linkedin, source_pibc, source_csla, source_vancouver,
    source_municipal_taleo, source_north_shore, source_port_moody,
    source_coquitlam, source_concrete_cashmere, source_jobbank, source_eluta,
    source_bcjobs, source_ubc_workday, source_icbc, source_company_boards,
)

SOURCES = {
    "pibc": source_pibc.fetch,
    "csla": source_csla.fetch,
    "jobbank": source_jobbank.fetch,
    "eluta": source_eluta.fetch,
    "bcjobs": source_bcjobs.fetch,
    "indeed": source_indeed.fetch,       # via JobSpy — see scrapers/_jobspy_common.py
    "linkedin": source_linkedin.fetch,   # via JobSpy — see scrapers/_jobspy_common.py
    "vancouver_gov": source_vancouver.fetch,
    "municipal_taleo": source_municipal_taleo.fetch,  # Burnaby/New West/Richmond + SFU
    "north_shore": source_north_shore.fetch,
    "port_moody": source_port_moody.fetch,
    "coquitlam": source_coquitlam.fetch,
    "concrete_cashmere": source_concrete_cashmere.fetch,
    "ubc_workday": source_ubc_workday.fetch,
    "icbc": source_icbc.fetch,
    "company_boards": source_company_boards.fetch,  # employers named in config company_boards
    # archinect / idealist / more firm_direct targets land in later phases
}


def raw_to_job(raw: dict, cfg: dict) -> Job:
    """Convert a scraper's raw dict into a parsed, commute-scored Job (unscored)."""
    title = raw.get("title", "")
    company = raw.get("company", "")
    location = raw.get("location", "")
    description = raw.get("description", "")
    blob = f"{title}\n{description}"

    stated = raw.get("salary_raw") or ""
    salary_min, salary_max, salary_raw = parse_salary(stated)
    if not (salary_min or salary_max) and not names_foreign_currency(stated):
        salary_min, salary_max, salary_raw = parse_salary(blob)
    role_type = classify_role(title, description)
    employment_type = (employment_type_from_label(raw.get("job_type"))
                       or classify_employment_type(title, description))
    org_type, org_size = classify_org(company, description)
    loc_norm, is_remote = normalize_location(location, description)
    com = commute.estimate(location, loc_norm, is_remote, cfg)

    return Job(
        source=raw["source"],
        external_id=str(raw["external_id"]),
        url=raw.get("url", ""),
        title=title,
        company=company,
        location=location,
        location_normalized=loc_norm,
        is_remote=com.is_remote,
        location_lat=com.lat,
        location_lng=com.lng,
        nearest_station=com.nearest_station,
        commute_min=com.commute_min,
        salary_min=salary_min,
        salary_max=salary_max,
        salary_raw=salary_raw,
        role_type=role_type,
        employment_type=employment_type,
        org_type=org_type,
        org_size=org_size,
        posted_at=raw.get("posted_at"),
        description=description,
        # commute score is stashed in the breakdown until the Phase 3 scorer runs
        score_breakdown={"commute": com.score},
    )


def _should_enrich(job: Job, cfg: dict) -> bool:
    """Skip the API call where it wouldn't change anything worth paying for."""
    if not cfg.get("enrichment", {}).get("enabled"):
        return False
    if job.location_normalized == "Other" and not job.is_remote:
        return False
    return True


def _apply_enrichment(job: Job, data: dict) -> None:
    for k in _ENRICH_FIELDS:
        if k in ("skills_leverage", "required_credentials", "missing_requirements"):
            if data.get(k):
                setattr(job, k, data[k])
        elif k in data:
            setattr(job, k, data[k])
    # The LLM read the full description, so prefer its guesses over keyword ones.
    if data.get("role_type_guess"):
        job.role_type = data["role_type_guess"]
    if data.get("employment_type_guess"):
        job.employment_type = data["employment_type_guess"]
    if data.get("org_type_guess"):
        job.org_type = data["org_type_guess"]
    if data.get("org_size_guess"):
        job.org_size = data["org_size_guess"]
    job.enriched = True


def _maybe_enrich(conn, job: Job, cfg: dict, stats: dict, *, force: bool = False,
                  allow_api: bool = True) -> None:
    existing = None if force else db.get(conn, job.id)
    if existing and existing.enriched:
        # Reuse prior enrichment — daily re-runs only pay for genuinely new jobs.
        for k in (*_ENRICH_FIELDS, "role_type", "employment_type", "org_type", "org_size"):
            setattr(job, k, getattr(existing, k))
        job.enriched = True
        return
    if not allow_api:
        # Dry run: never hit the API; a new job just goes unenriched in the preview.
        return
    if not _should_enrich(job, cfg):
        return
    data = enrichment.enrich(job, cfg)
    if data:
        _apply_enrichment(job, data)
        stats["enriched"] += 1


def add_job(conn, raw: dict, cfg: dict, *, force_enrich: bool = False) -> Job:
    """Run a single raw posting through the full pipeline: parse -> enrich -> score
    -> store -> dedup. Shared by addjob.py (manual entries) and discover.py
    (open-web discovery finds)."""
    job = raw_to_job(raw, cfg)
    _maybe_enrich(conn, job, cfg, {"enriched": 0}, force=force_enrich)
    job.score, job.score_breakdown, job.disqualifier = scorer.score_job(job, cfg)
    db.upsert(conn, job)
    dedup.run(conn, cfg)
    return job


def _lookback_cfg(conn, source: str, cfg: dict) -> dict:
    """cfg with jobspy.hours_old widened to cover the time since this source last
    returned postings, so weeks with the computer off don't leave a hole. The
    extra day covers postings the site was slow to index."""
    last = db.last_scraped_at(conn, source)
    if last is None:
        return cfg
    jobspy = cfg.get("jobspy", {})
    usual = jobspy.get("hours_old", 168)
    gap = math.ceil((datetime.now(timezone.utc) - last).total_seconds() / 3600) + 24
    hours = max(usual, min(gap, jobspy.get("max_lookback_days", 45) * 24))
    return {**cfg, "jobspy": {**jobspy, "hours_old": hours}}


def _match_feeds(conn) -> int:
    """Close stored company_boards postings their employer's feed no longer has, and
    reopen any it lists again. Returns how many were closed."""
    closed = 0
    for job in db.query(conn, include_dismissed=True, include_duplicates=True):
        if job.source != source_company_boards.SOURCE:
            continue
        for prefix, open_ids in source_company_boards.listed.items():
            gone = job.external_id not in open_ids
            if job.external_id.startswith(prefix) and gone != bool(job.link_dead):
                db.set_link_dead(conn, job.id, gone)
                closed += gone
    return closed


def _without_missing_key(cfg: dict) -> dict:
    """cfg with enrichment switched off when its API key isn't set, so the run says so
    once instead of failing on every job. Skipped jobs are enriched by a later run."""
    if not cfg.get("enrichment", {}).get("enabled") or config.env("ANTHROPIC_API_KEY"):
        return cfg
    log.error("ANTHROPIC_API_KEY is not set in .env, so jobs will be scored without enrichment")
    return {**cfg, "enrichment": {**cfg["enrichment"], "enabled": False}}


def run(sources: list[str], cfg: dict, *, dry_run: bool = False) -> dict:
    if not dry_run:
        cfg = _without_missing_key(cfg)
    conn = db.connect()
    db.init_db(conn)
    stats = {"fetched": 0, "new": 0, "updated": 0, "enriched": 0, "duplicates": 0,
              "links_checked": 0, "links_dead": 0}
    previews: list[tuple[bool, Job]] = []
    for name in sources:
        fetch = SOURCES.get(name)
        if not fetch:
            log.warning("unknown/unimplemented source: %s", name)
            continue
        log.info("running source: %s", name)
        try:
            raws = fetch(_lookback_cfg(conn, name, cfg))
        except Exception as e:  # noqa: BLE001
            log.error("source %s crashed: %s", name, e)
            continue
        for raw in raws:
            stats["fetched"] += 1
            try:
                job = raw_to_job(raw, cfg)
                _maybe_enrich(conn, job, cfg, stats, allow_api=not dry_run)
                job.score, job.score_breakdown, job.disqualifier = scorer.score_job(job, cfg)
                if dry_run:
                    is_new = db.get(conn, job.id) is None
                    previews.append((is_new, job))
                else:
                    is_new = db.upsert(conn, job)
            except Exception as e:  # noqa: BLE001
                log.error("skipping %s item %r: %s", name, raw.get("external_id"), e)
                continue
            stats["new" if is_new else "updated"] += 1
        if name == source_company_boards.SOURCE and not dry_run:
            log.info("company boards: %d posting(s) taken down", _match_feeds(conn))
    if not dry_run:
        try:
            stats["duplicates"] = dedup.run(conn, cfg)["duplicates"]
        except Exception:  # noqa: BLE001 - what was scraped is already saved
            log.exception("duplicate detection failed, so this run may list a job twice")
        # Small batch per scrape, not the whole backlog — keeps a routine daily
        # run from turning into hundreds of extra HTTP requests. --check-links
        # runs a bigger batch on demand; see main().
        link_cfg = cfg.get("link_check", {})
        if link_cfg.get("enabled", True):
            link_stats = linkcheck.run(conn, cfg, batch_size=link_cfg.get("per_scrape_batch_size", 20))
            stats["links_checked"] = link_stats["checked"]
            stats["links_dead"] = link_stats["dead"]
    conn.close()
    stats["previews"] = previews
    return stats


def rescore(cfg: dict) -> int:
    """Re-score every stored job in place (no re-scraping). Use after tuning
    config weights or running enrichment."""
    conn = db.connect()
    db.init_db(conn)
    jobs = db.query(conn, include_dismissed=True)
    for job in jobs:
        score, breakdown, disq = scorer.score_job(job, cfg)
        db.update_score(conn, job.id, score, breakdown, disq)
    conn.close()
    return len(jobs)


def reenrich(cfg: dict) -> dict:
    """Force fresh Haiku enrichment for every stored job (no re-scraping),
    bypassing the usual reuse-prior-enrichment shortcut. Use after adding or
    changing an enrichment field so already-stored jobs benefit too, not just
    newly-scraped ones."""
    conn = db.connect()
    db.init_db(conn)
    jobs = db.query(conn, include_dismissed=True)
    stats = {"enriched": 0, "skipped": 0}
    for job in jobs:
        if not _should_enrich(job, cfg):
            stats["skipped"] += 1
        else:
            data = enrichment.enrich(job, cfg)
            if data:
                _apply_enrichment(job, data)
                stats["enriched"] += 1
        job.score, job.score_breakdown, job.disqualifier = scorer.score_job(job, cfg)
        db.upsert(conn, job)
    conn.close()
    return stats


def reenrich_missing(cfg: dict) -> dict:
    """Enrich only stored jobs that never got enriched at all (e.g. ones that
    landed during an API outage or billing lapse), leaving already-enriched
    jobs untouched. Cheaper than --reenrich when the goal is just backfilling
    failures rather than refreshing everything after a prompt change."""
    conn = db.connect()
    db.init_db(conn)
    jobs = [j for j in db.query(conn, include_dismissed=True) if not j.enriched]
    stats = {"enriched": 0, "skipped": 0}
    for job in jobs:
        if not _should_enrich(job, cfg):
            stats["skipped"] += 1
            continue
        data = enrichment.enrich(job, cfg)
        if data:
            _apply_enrichment(job, data)
            stats["enriched"] += 1
        job.score, job.score_breakdown, job.disqualifier = scorer.score_job(job, cfg)
        db.upsert(conn, job)
    conn.close()
    return stats


def _enrich_state(job: Job, cfg: dict) -> str:
    """How enrichment would resolve for this job on a real run."""
    if job.enriched:
        return "cached"
    if _should_enrich(job, cfg):
        return "would-call"
    return "skip"


def _print_dry_run(stats: dict, cfg: dict) -> None:
    """Print a ranked preview of what a real scrape would have stored — no DB
    writes, no LLM calls. Uses cached enrichment where available so scores match
    what a real run would produce (minus enrichment for genuinely new jobs)."""
    previews = stats["previews"]
    rows = sorted(previews, key=lambda t: t[1].score, reverse=True)
    print(f"\nDRY RUN - {len(rows)} job(s) fetched, nothing written to the DB.\n")
    header = (f"{'score':>5}  {'new':<3}  {'enrich':<10}  {'qual':<12}  "
              f"{'role_type':<16}  {'source':<16}  {'company':<22}  title")
    print(header)
    print("-" * len(header))
    for is_new, job in rows:
        flag = "NEW" if is_new else ""
        dq = "  [DQ]" if job.disqualifier else ""
        company = (job.company or "")[:22]
        title = (job.title or "")[:40]
        print(f"{job.score:5.2f}  {flag:<3}  {_enrich_state(job, cfg):<10}  "
              f"{(job.qualification or '-'):<12}  {(job.role_type or '-'):<16}  "
              f"{job.source:<16}  {company:<22}  {title}{dq}")
    would_enrich = sum(1 for _, j in previews if _enrich_state(j, cfg) == "would-call")
    print(f"\nSummary: fetched={stats['fetched']} would-be-new={stats['new']} "
          f"would-update={stats['updated']} would-call-LLM={would_enrich}")
    print("(dry run: no DB write, no dedup, no backup, no digest, no LLM calls)")


def _refresh_html_report(cfg: dict) -> None:
    """Regenerate digests/report.html so it never goes stale between manual
    `show.py --html` runs. Cheap (no network calls), so safe to run after
    every scrape/rescore/reenrich/dedup."""
    import show
    conn = db.connect()
    path = show.write_html_report(conn, cfg)
    conn.close()
    log.info("refreshed HTML report at %s", path)


def main() -> None:
    cfg = config.load_config()
    enabled = [s for s, on in cfg.get("sources", {}).items() if on]

    ap = argparse.ArgumentParser(description="Scrape and store design-field jobs.")
    ap.add_argument("--source", help="run a single source by name")
    ap.add_argument("--all", action="store_true", help="run all enabled sources")
    ap.add_argument("--rescore", action="store_true",
                    help="re-score stored jobs without scraping")
    ap.add_argument("--reenrich", action="store_true",
                    help="force fresh Haiku enrichment for every stored job, "
                         "then rescore (costs an API call per job)")
    ap.add_argument("--reenrich-missing", action="store_true",
                    help="enrich only jobs that never got enriched (e.g. an API outage), "
                         "leaving already-enriched jobs untouched")
    ap.add_argument("--dedup", action="store_true",
                    help="re-run cross-source duplicate detection only (no scraping)")
    ap.add_argument("--check-links", action="store_true",
                    help="check a larger batch of postings for dead links only (no scraping); "
                         "see link_check.check_batch_size in config.yaml")
    ap.add_argument("--digest", action="store_true",
                    help="build + deliver the digest after scraping")
    ap.add_argument("--dry-run", action="store_true",
                    help="scrape + score but write nothing and call no LLM; "
                         "print a ranked preview of what a real run would store")
    ap.add_argument("--backup", action="store_true",
                    help="snapshot jobs.db to backups/ and exit (no scraping)")
    args = ap.parse_args()

    if args.backup:
        dest = db.backup_db()
        log.info("backed up DB to %s" if dest else "no DB to back up yet", dest)
        return

    if args.rescore:
        n = rescore(cfg)
        log.info("rescored %d jobs", n)
        _refresh_html_report(cfg)
        return

    if args.reenrich:
        stats = reenrich(cfg)
        log.info("re-enriched %(enriched)d jobs (%(skipped)d skipped, "
                 "disqualified regardless)", stats)
        _refresh_html_report(cfg)
        return

    if args.reenrich_missing:
        stats = reenrich_missing(cfg)
        log.info("enriched %(enriched)d previously-unenriched jobs (%(skipped)d skipped)", stats)
        _refresh_html_report(cfg)
        return

    if args.dedup:
        conn = db.connect()
        db.init_db(conn)
        stats = dedup.run(conn, cfg)
        conn.close()
        log.info("found %(groups)d duplicate group(s), marked %(duplicates)d "
                 "job(s) as duplicates", stats)
        _refresh_html_report(cfg)
        return

    if args.check_links:
        conn = db.connect()
        db.init_db(conn)
        link_cfg = cfg.get("link_check", {})
        stats = linkcheck.run(conn, cfg, batch_size=link_cfg.get("check_batch_size", 200))
        conn.close()
        log.info("checked %(checked)d posting(s): %(dead)d confirmed dead, "
                 "%(inconclusive)d inconclusive", stats)
        _refresh_html_report(cfg)
        return

    if args.source:
        sources = [args.source]
    elif args.all:
        sources = list(SOURCES.keys())
    else:
        sources = [s for s in enabled if s in SOURCES] or list(SOURCES.keys())

    if args.dry_run:
        if args.digest:
            log.warning("--digest ignored under --dry-run (nothing is stored)")
        stats = run(sources, cfg, dry_run=True)
        _print_dry_run(stats, cfg)
        return

    stats = run(sources, cfg)
    log.info("done: fetched=%(fetched)d new=%(new)d updated=%(updated)d "
             "enriched=%(enriched)d duplicates=%(duplicates)d "
             "links_checked=%(links_checked)d links_dead=%(links_dead)d", stats)

    try:
        if args.digest:
            import digest
            digest.run(cfg)
        _refresh_html_report(cfg)
    finally:
        dest = db.backup_db()
        if dest:
            log.info("backed up DB to %s", dest)


if __name__ == "__main__":
    main()
