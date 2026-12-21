from __future__ import annotations

import pytest

import html_render
from conftest import make_job


@pytest.mark.parametrize("url, linked", [
    ("https://example.com/job/1", True),
    ("HTTP://example.com/job/1", True),
    ("javascript:alert(1)", False),
    ("", False),
])
def test_only_web_addresses_become_links(url, linked):
    card = html_render.job_card(make_job(url=url, title="Planner"))
    assert "Planner" in card
    assert ("<a href=" in card) is linked
    assert "javascript:" not in card
