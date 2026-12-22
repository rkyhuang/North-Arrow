from __future__ import annotations

import pytest

import html_render
import serve
from conftest import make_job


@pytest.mark.parametrize("url, linked", [
    ("https://example.com/job/1", True),
    ("HTTP://example.com/job/1", True),
    ("javascript:alert(1)", False),
    ("", False),
])
def test_only_web_addresses_become_links(url, linked):
    job = make_job(url=url, title="Planner", stage="applied")
    for html in (html_render.job_card(job), html_render._tracker_row(job, 1), serve._board_card(job, 7)):
        assert "Planner" in html
        assert ("<a href=" in html) is linked
        assert "javascript:" not in html
