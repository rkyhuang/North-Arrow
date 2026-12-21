from __future__ import annotations

import pytest

import enrichment
from conftest import make_job
from parsers.role_classifier import classify_role


@pytest.mark.parametrize("title, expected", [
    ("Store Planner", "ops_design"),
    ("Logistics Coordinator", "logistics_ops"),
    ("Supply Chain Analyst", "logistics_ops"),
    ("Urban Designer", "urban_design"),
])
def test_role_types(title, expected):
    assert classify_role(title) == expected


def test_prompt_uses_profile_fields_and_experience(cfg):
    cfg["profile"] = {"target_fields": ["planning", "logistics"],
                      "experience_level": "2 years in warehouses"}
    prompt = enrichment.build_prompt(make_job(), cfg)
    assert "FIELDS (planning; logistics)" in prompt
    assert "(2 years in warehouses):" in prompt


def test_prompt_falls_back_without_profile_fields(cfg):
    assert enrichment._DEFAULT_FIELDS in enrichment.build_prompt(make_job(), cfg)


def test_enrichment_accepts_logistics_role_type():
    assert enrichment._coerce({"role_type_guess": "logistics_ops"})["role_type_guess"] == "logistics_ops"


def test_stock_phrase_does_not_make_a_logistics_role():
    assert classify_role("Registered Nurse", "committed to continuous improvement") == "unknown"
