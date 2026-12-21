"""Confirms whether a job posting's URL is still actually live, via a real
HTTP request — distinct from html_render.is_stale's "hasn't been re-listed by
its source in N days" inference. A posting can go stale by that heuristic
while still being live (a slow-moving source), or vice versa; this checks the
one thing that actually matters: does the link still resolve.

Run it via `python scrape.py --check-links` (checks a batch across the whole
DB without scraping); it also runs automatically, at a smaller batch size, at
the end of every `scrape.py --all`/`--source` call — see scrape.py's
_check_links_batch. Both just call `run(conn, cfg)` below.

Many job sites keep a closed posting's page up and just add a "no longer
accepting applications" notice, so a page that loads fine is also read for that
kind of wording.

Confirmed-dead jobs get `link_dead` set and are only re-checked if their source
lists them again. Every check stamps `link_checked_at`, and the posting isn't
re-checked until recheck_after_days passes. A network error, timeout, or an
ambiguous status (e.g. 403 — bot-blocked, not necessarily gone) never changes the
verdict, so a one-off hiccup can't bury a live posting.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

import db

log = logging.getLogger("linkcheck")

TIMEOUT = 10
RATE_LIMIT_WAIT = 5  # LinkedIn returns 429 after a few quick requests, then recovers
_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; NorthArrowLinkCheck/1.0)"}
# Status codes that reliably mean "this posting is gone", not just "the site
# had a hiccup" or "a bot wall" — kept narrow on purpose so a flaky server or
# an anti-scraping block never wrongly buries a live posting.
_DEAD_STATUS = {404, 410}
# Wording that only appears once a posting has closed. Full phrases on purpose:
# a loose match here would hide a live job.
_NOUN = r"\b(?:job|position|posting|vacancy|opportunity)"
_CLOSED_RE = re.compile(
    r"no longer accepting applications"
    rf"|{_NOUN} (?:has been|is now) (?:closed|filled|removed)\b"
    rf"|{_NOUN} (?:is no longer (?:available|active|open|posted)|has expired)\b",
    re.I,
)
# "Open until the position has been filled" is normal wording on a live job.
_CONDITIONAL_RE = re.compile(r"\b(?:until|till|unless|once|when|after|if)\b[^.!?:;]{0,60}$", re.I)
_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
# Where LinkedIn sends visitors when a posting has expired.
_EXPIRED_URL = "expired_jd_redirect"
# Greenhouse sends visitors of a closed job to the company's job list instead.
_GREENHOUSE_CLOSED_RE = re.compile(r"greenhouse\.io/[^?#]*\?(?:[^#]*&)?error=true", re.I)
# Landing on a sign-in page says nothing about the posting itself.
_LOGIN_URL_RE = re.compile(r"/(?:authwall|login|signin|signup|uas/login)\b", re.I)


def _host(url: str) -> str:
    return urlsplit(url or "").netloc.lower()


def _says_closed(html: str) -> bool:
    soup = BeautifulSoup(html, "lxml")
    # Scripts often carry every message a site could show, not the one shown.
    for tag in soup(["script", "style", "template", "noscript"]):
        tag.decompose()
    for tag in [*soup.find_all(style=_HIDDEN_STYLE_RE), *soup.find_all(hidden=True),
                *soup.find_all(attrs={"aria-hidden": "true"})]:
        tag.extract()
    text = " ".join(soup.get_text(" ").split())
    return any(not _CONDITIONAL_RE.search(text[:m.start()])
               for m in _CLOSED_RE.finditer(text))


def check_url(url: str, blocked: set[str] | None = None) -> bool | None:
    """True = confirmed dead, False = confirmed alive, None = inconclusive.
    Callers should leave inconclusive jobs untouched rather than guessing. A site still
    rate-limiting after one retry is added to `blocked`."""
    if not url:
        return None
    try:
        resp = requests.get(url, timeout=TIMEOUT, allow_redirects=True, headers=_HEADERS)
        if resp.status_code == 429:
            time.sleep(RATE_LIMIT_WAIT)
            resp = requests.get(url, timeout=TIMEOUT, allow_redirects=True, headers=_HEADERS)
    except requests.RequestException as e:
        log.debug("link check inconclusive for %s: %s", url, e)
        return None
    if resp.status_code in _DEAD_STATUS:
        return True
    if resp.status_code == 429 and blocked is not None:
        blocked.add(_host(url))
    if resp.status_code >= 400:
        return None  # e.g. 403 bot-blocked, 429 rate-limited — can't tell, don't guess
    if _EXPIRED_URL in resp.url or _GREENHOUSE_CLOSED_RE.search(resp.url):
        return True
    if _LOGIN_URL_RE.search(resp.url):
        return None
    return _says_closed(resp.text)


def aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def relisted(job) -> bool:
    """True if the source has listed this posting again since it was found dead,
    which makes that verdict worth checking again."""
    return bool(job.link_dead and job.link_checked_at and job.scraped_at
                and aware(job.scraped_at) > aware(job.link_checked_at))


def _due_for_check(job, cutoff: datetime, recheck_after_days: int) -> bool:
    if not job.url:
        return False
    if job.link_dead:
        return relisted(job)
    if job.link_checked_at is None:
        return True
    return aware(job.link_checked_at) < cutoff - timedelta(days=recheck_after_days)


def check_job(conn, job, blocked: set[str]) -> bool | None:
    """Check one posting now and record the result. Same return as check_url.
    Sites in `blocked` are skipped, so one rate limit doesn't slow every check."""
    if _host(job.url) in blocked:
        return None
    result = check_url(job.url, blocked)
    # An inconclusive check keeps the old verdict but still counts as a turn, so
    # sites that always block us don't hold up everyone else's checks.
    db.set_link_dead(conn, job.id, job.link_dead if result is None else result)
    if result is not None:
        job.link_dead = result
    if result:
        log.info("posting confirmed dead: %s (%s @ %s)", job.id, job.title, job.company)
    return result


def run(conn, cfg: dict, *, batch_size: int = 50) -> dict:
    """Check a bounded batch of postings due for a (re)check, oldest-checked
    (or never-checked) first. Skips dismissed/duplicate jobs — already out of
    the queue, not worth spending a request on."""
    link_cfg = cfg.get("link_check", {})
    recheck_after_days = link_cfg.get("recheck_after_days", 7)
    cutoff = datetime.now(timezone.utc)

    jobs = db.query(conn, include_dismissed=False, include_duplicates=False)
    due = [j for j in jobs if _due_for_check(j, cutoff, recheck_after_days)]
    due.sort(key=lambda j: j.link_checked_at or datetime.min.replace(tzinfo=timezone.utc))
    blocked: set[str] = set()

    stats = {"checked": 0, "dead": 0, "inconclusive": 0}
    for job in due:
        if stats["checked"] == batch_size:
            break
        if _host(job.url) in blocked:
            continue
        result = check_job(conn, job, blocked)
        stats["checked"] += 1
        if result is True:
            stats["dead"] += 1
        elif result is None:
            stats["inconclusive"] += 1
    return stats
