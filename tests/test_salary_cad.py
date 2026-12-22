from __future__ import annotations

import pytest

from parsers.salary_cad import parse_salary


def test_k_range():
    assert parse_salary("Salary: $75K - $95K annually") == (75000, 95000, "$75K - $95K")


def test_full_number_range():
    lo, hi, raw = parse_salary("$75,000 - $95,000 per year")
    assert (lo, hi) == (75000, 95000)


def test_single_k_plus():
    lo, hi, raw = parse_salary("Starting at $80K+")
    assert (lo, hi) == (80000, None)


def test_hourly_range_annualizes():
    lo, hi, raw = parse_salary("$35 - $45/hour")
    assert lo == int(35 * 2080)
    assert hi == int(45 * 2080)


def test_hourly_single_annualizes():
    lo, hi, raw = parse_salary("$40/hr")
    assert lo == int(40 * 2080)
    assert hi is None


def test_non_cad_currency_is_skipped():
    assert parse_salary("$90,000 USD") == (None, None, None)
    assert parse_salary("GBP 45,000") == (None, None, None)
    assert parse_salary("salary of £45,000") == (None, None, None)
    assert parse_salary("€45,000 per year") == (None, None, None)


def test_no_salary_mentioned():
    assert parse_salary("Join our growing team of designers.") == (None, None, None)


def test_empty_text():
    assert parse_salary("") == (None, None, None)
    assert parse_salary(None) == (None, None, None)


@pytest.mark.parametrize("text", [
    "$5K",       # below plausible floor as an annual salary
    "$999K",     # above plausible ceiling
])
def test_implausible_values_are_dropped(text):
    lo, hi, raw = parse_salary(text)
    assert lo is None and hi is None


@pytest.mark.parametrize("text", [
    "manage a 50,000 sq ft warehouse",
    "over 30,000 employees worldwide",
    "competitive pay at our 60,000 square foot facility",
    "slotting for 12,000 SKUs",
])
def test_other_numbers_are_not_pay(text):
    assert parse_salary(text) == (None, None, None)


@pytest.mark.parametrize("text, expected", [
    ("CAD 80000 - 95000 yearly", (80000, 95000)),  # as Indeed and LinkedIn give it
    ("CAD 40 - 50 hourly", (83200, 104000)),
    ("CAD 80000 yearly", (80000, None)),
    ("$85,500 - $99,200", (85500, 99200)),
    ("$45.00 to $55.00 hourly", (93600, 114400)),
    ("50,000 sq ft site. Salary: 80,000 to 90,000", (80000, 90000)),
])
def test_common_pay_formats(text, expected):
    assert parse_salary(text)[:2] == expected


@pytest.mark.parametrize("text, expected", [
    ("The salary range for this role is CAD$82,000 - CAD$108,000", (82000, 108000)),
    ("CAD 82,000 to CAD 108,000 per year", (82000, 108000)),
    ("C$40.00 - C$50.00 per hour", (83200, 104000)),
])
def test_range_that_repeats_the_currency(text, expected):
    assert parse_salary(text)[:2] == expected


@pytest.mark.parametrize("text, expected", [
    ("$60,000 CAD - $90,000 CAD", (60000, 90000)),
    ("up to CAD 90000 yearly", (None, 90000)),
    ("SGD 90000 - 120000 yearly", (None, None)),
    ("NZ$90,000", (None, None)),
])
def test_less_common_pay_formats(text, expected):
    assert parse_salary(text)[:2] == expected


def test_a_requisition_number_is_not_the_salary():
    assert parse_salary("Requisition 48213. Compensation $90,000")[:2] == (90000, None)
    assert parse_salary("Job ID: 102345 Salary: $60,000 per year")[:2] == (60000, None)


@pytest.mark.parametrize("text, expected", [
    ("$75-95K", (75_000, 95_000)),
    ("$75 - $95k per year", (75_000, 95_000)),
    ("$75-95,000", (75_000, 95_000)),
    ("$75,000-$95K", (75_000, 95_000)),
    ("$95-75K", (None, None)),            # backwards, so not a range
    ("$75-95,000 sq ft", (None, None)),
    ("Salary: $85,000 per year. Manage projects of $50-100K.", (85_000, None)),
    ("Manage projects of $50-100K. Salary: $85,000 per year.", (85_000, None)),
    ("Starting at $85,000. You will manage budgets of $50-100K.", (85_000, None)),
    ("Salary 85,000 per year. Manage $50-100K projects.", (85_000, None)),
    ("Project Manager\nManage project budgets of $25-40K for events.", (None, None)),
    ("Manage annual budgets of $25-40K.", (None, None)),
    ("We offer $72,000. Oversee grants of $25-40K annually.", (72_000, None)),
    ("Compensation for this full time permanent role is $85,000. Projects $50-100K", (85_000, None)),
    ("The pay is $75-95K plus benefits. Life insurance coverage of $50,000.", (75_000, 95_000)),
    ("Salary $75-95K. Manage a budget of $200,000.", (75_000, 95_000)),
    ("Salary: $75-95K. Great team and culture here. Compensation: $75-95K per year.", (75_000, 95_000)),
    ("$75-95K Project Coordinator, Vancouver", (75_000, 95_000)),
    ("Planner\nFull-time contract\n$75-95K", (75_000, 95_000)),
    ("Salary for this contract: $75-95K", (75_000, 95_000)),
    ("A town of $35-45,000 residents", (None, None)),
    ("Project Manager $75-95K", (75_000, 95_000)),
    ("The starting salary for this position is $60–80k and covers junior levels", (60_000, 80_000)),
])
def test_ranges_that_shorten_one_figure(text, expected):
    assert parse_salary(text)[:2] == expected
