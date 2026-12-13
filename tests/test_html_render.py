from html_render import report_html


def test_report_header_excludes_removed_jobs_from_scored_count(job_factory):
    active = job_factory(title="Fictional active posting")
    jobs = [
        active,
        job_factory(title="Fictional removed posting", link_dead=True),
        job_factory(title="Fictional duplicate posting", duplicate_of=active.id),
        job_factory(title="Fictional disqualified posting", disqualifier="Example reason"),
    ]

    rendered = report_html(jobs, {})

    assert (
        "1 scored · 1 disqualified · 1 duplicates · 0 stale · 1 removed"
        " — search and filter below"
    ) in rendered
