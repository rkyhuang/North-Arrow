from __future__ import annotations

import pytest

import dedup
from conftest import make_job

_LONG_DESC = "Design public realm streetscapes and lead community engagement. " * 5


def test_same_title_and_company_across_sources_group_together(cfg):
    a = make_job(source="pibc", title="Urban Designer", company="City of Vancouver",
                 location_normalized="Vancouver")
    b = make_job(source="indeed", title="Urban Designer", company="City of Vancouver",
                 location_normalized="Vancouver")
    groups = dedup.find_groups([a, b], cfg)
    assert len(groups) == 1
    assert {j.id for j in groups[0]} == {a.id, b.id}


def test_different_titles_do_not_group(cfg):
    a = make_job(title="Urban Designer", company="City of Vancouver")
    b = make_job(title="Structural Engineer", company="City of Vancouver")
    assert dedup.find_groups([a, b], cfg) == []


def test_same_title_different_company_and_weak_description_does_not_group(cfg):
    a = make_job(title="Urban Designer", company="City of Vancouver", description="short")
    b = make_job(title="Urban Designer", company="Totally Different Firm", description="short")
    assert dedup.find_groups([a, b], cfg) == []


def test_same_title_no_company_but_strong_description_match_groups(cfg):
    # Aggregators sometimes blank the company or show a reseller's name —
    # a strong description match alone should still be enough to merge.
    a = make_job(title="Urban Designer", company="", description=_LONG_DESC,
                 location_normalized="Vancouver")
    b = make_job(title="Urban Designer", company="", description=_LONG_DESC,
                 location_normalized="Vancouver")
    groups = dedup.find_groups([a, b], cfg)
    assert len(groups) == 1


def test_same_title_and_company_but_different_location_and_weak_description_does_not_group(cfg):
    # Two genuinely different reqs at the same employer/title shouldn't merge
    # just because the title+company match.
    a = make_job(title="Urban Designer", company="Acme", location_normalized="Vancouver",
                 description="short a")
    b = make_job(title="Urban Designer", company="Acme", location_normalized="Other",
                 description="short b")
    assert dedup.find_groups([a, b], cfg) == []


def test_pick_keeper_prefers_source_priority_order(cfg):
    aggregator = make_job(source="indeed", score=0.9)
    direct = make_job(source="vancouver_gov", score=0.5)
    keeper = dedup.pick_keeper([aggregator, direct], cfg)
    assert keeper.id == direct.id


def test_pick_keeper_falls_back_to_score_when_priority_ties(cfg):
    a = make_job(source="unranked_source_a", score=0.4)
    b = make_job(source="unranked_source_b", score=0.9)
    keeper = dedup.pick_keeper([a, b], cfg)
    assert keeper.id == b.id


def test_pick_keeper_tiebreaks_on_id_for_stability(cfg):
    a = make_job(source="vancouver_gov", external_id="a", score=0.5)
    b = make_job(source="vancouver_gov", external_id="b", score=0.5)
    expected = min(a.id, b.id)
    keeper = dedup.pick_keeper([a, b], cfg)
    assert keeper.id == expected


def test_closed_copy_does_not_hide_a_live_one(cfg):
    from datetime import datetime, timedelta, timezone
    old = datetime.now(timezone.utc) - timedelta(days=20)
    live = make_job(source="indeed")
    assert dedup.pick_keeper([make_job(source="pibc", link_dead=True), live], cfg) is live
    assert dedup.pick_keeper([make_job(source="pibc", scraped_at=old), live], cfg) is live
    applied = make_job(source="pibc", link_dead=True, stage="applied")
    assert dedup.pick_keeper([applied, live], cfg) is applied


@pytest.mark.parametrize("state", [{"stage": "applied"}, {"dismissed": True}])
def test_a_preferred_source_does_not_undo_what_you_did(cfg, state):
    cfg = {**cfg, "dedup": {**cfg.get("dedup", {}), "source_priority": ["company_boards", "linkedin"]}}
    mine = make_job(source="linkedin", **state)
    assert dedup.pick_keeper([make_job(source="company_boards"), mine], cfg) is mine


def test_an_out_of_reach_copy_does_not_hide_a_reachable_one(cfg):
    cfg = {**cfg, "dedup": {**cfg.get("dedup", {}), "source_priority": ["company_boards", "linkedin"]}}
    near = make_job(source="linkedin")
    far = make_job(source="company_boards", disqualifier="out_of_metro")
    assert dedup.pick_keeper([far, near], cfg) is near


def test_distinct_requisitions_survive_a_cross_source_bridge(cfg):
    street = 'Plan public streets, sidewalks and community spaces for walkable neighborhoods. ' * 5
    utility = 'Manage wastewater treatment permits, pumping infrastructure and sewage operations. ' * 5
    a = make_job(source='city', external_id='101', description=street)
    b = make_job(source='city', external_id='102', description=utility)
    copy = make_job(source='jobbank', external_id='201', description=street)

    for jobs in ([a, b, copy], [copy, b, a], [b, copy, a]):
        groups = dedup.find_groups(jobs, cfg)
        assert [{j.id for j in group} for group in groups] == [{a.id, copy.id}]


def test_same_source_repost_with_matching_description_still_groups(cfg):
    a = make_job(source='city', external_id='101', description=_LONG_DESC)
    b = make_job(source='city', external_id='102', description=_LONG_DESC)
    assert [{j.id for j in group} for group in dedup.find_groups([a, b], cfg)] == [{a.id, b.id}]


def test_different_descriptions_without_bridge_are_not_grouped(cfg):
    a = make_job(source='city', external_id='101', description='Design public parks and urban streetscapes. ' * 8)
    b = make_job(source='city', external_id='102', description='Maintain wastewater pumps and sewage treatment plants. ' * 8)
    assert dedup.find_groups([a, b], cfg) == []


def test_short_descriptions_do_not_block_a_repost(cfg):
    a = make_job(source='city', external_id='101', description='Urban design')
    b = make_job(source='city', external_id='102', description='Public works')
    assert [{j.id for j in group} for group in dedup.find_groups([a, b], cfg)] == [{a.id, b.id}]
