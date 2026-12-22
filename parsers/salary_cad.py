"""Extract an annual CAD salary range from free text.

Assumes CAD unless USD/GBP/EUR is explicitly signalled. Hourly rates are
annualized at 2080 h/yr. Returns (min, max, raw_match) where any field may be
None. Conservative: only emits numbers that land in a plausible comp range.
"""
from __future__ import annotations

import re

_NON_CAD = re.compile(r"\b(?:USD|GBP|EUR|AUD|NZD|SGD|HKD|CHF|JPY|INR|MXN)\b|\b(?:US|AU|NZ|HK|S|A)\$|[£€]", re.I)

_AMOUNT = r"\$?\s*(\d{2,3},\d{3}|\d{5,6}|\d{2,3}(?=\s*[Kk]\b))(?:\.\d{1,2})?\s*([Kk]\b)?"
# "CAD$82,000 - CAD$108,000" repeats the currency before the second amount.
_CUR = r"(?:(?:CAD|CDN|CA|C)\s*(?=[$\d]))?"
_AFTER = r"(?:\s*(?:CAD|CDN))?"  # "$60,000 CAD - $90,000 CAD"
_RANGE = re.compile(rf"(?<![\d,.]){_AMOUNT}{_AFTER}\s*(?:[-–—]|to)\s*{_CUR}{_AMOUNT}(?![\d,])", re.I)
_SINGLE = re.compile(rf"(?<![\d,.]){_AMOUNT}(?![\d,])", re.I)
# "$75-95K" and "$75-95,000": the first figure is in thousands too.
_SHORT_RANGE = re.compile(
    rf"(?<![\d,.])\$\s*(\d{{2,3}})\s*(?:[-–—]|to)\s*{_CUR}\$?\s*(\d{{2,3}},\d{{3}}|\d{{2,3}}(?=\s*K\b))\s*(K\b)?(?![\d,])", re.I)
# Hourly: $35/hr, $35.50 per hour, $35-$45/hour, CAD 40 - 50 hourly
_RATE = r"(?:\$|\bCAD)\s*(\d{1,3}(?:\.\d{1,2})?)"
_PER_HOUR = r"\s*(?:(?:/|per|an)\s*h(?:ou)?r?\b|hour(?:ly)?\b)"
_HOURLY_RANGE = re.compile(rf"{_RATE}\s*(?:[-–—]|to)\s*{_CUR}\$?\s*(\d{{1,3}}(?:\.\d{{1,2}})?){_PER_HOUR}", re.I)
_HOURLY_SINGLE = re.compile(rf"{_RATE}{_PER_HOUR}", re.I)
# A number only counts as pay with a dollar sign, or one of these close by.
# Otherwise "a 50,000 sq ft warehouse" reads as a $50,000 salary.
_PAY_CUE = re.compile(r"\bCAD\b|salary|\bpay\b|compensation|wage|per year|per annum|annual|yearly|/\s*y", re.I)
_NOT_PAY = re.compile(r"\+?\s*(?:sq|square|sf\b|ft\b|m2|skus?\b|units|items|employees|people|staff|members|customers|students|pallets)", re.I)
_CUE_WINDOW = 30
# "budgets of $25-40K", "$50-100K projects", "$35-45,000 residents"
_BUDGET_BEFORE = re.compile(
    r"\b(?:budgets?|grants?|projects?|funding|contracts|donations?)\s+"
    r"(?:(?:ranging )?(?:of|from|between|worth)|valued at|in the range of)\s*$", re.I)
_BUDGET_AFTER = re.compile(
    r"\+?\s*(?:in\s+)?(?:(?:annual|project|capital)\s+)?"
    r"(?:budgets?|grants?|projects|funding|contracts|donations|residents|visitors)\b", re.I)

_UP_TO = re.compile(r"\b(?:up to|maximum(?: of)?)\s*(?:CAD|CDN|CA|C)?\s*$", re.I)

_HOURS_PER_YEAR = 2080
_MIN_PLAUSIBLE = 25_000
_MAX_PLAUSIBLE = 400_000


def _plausible(n: int | None) -> int | None:
    if n is None:
        return None
    return n if _MIN_PLAUSIBLE <= n <= _MAX_PLAUSIBLE else None


def _annual(number: str, k: str | None) -> int | None:
    n = int(number.replace(",", ""))
    return _plausible(n * 1000 if k and n < 1000 else n)


def _near_pay_cue(text: str, m: re.Match) -> bool:
    return bool(_PAY_CUE.search(text[max(0, m.start() - _CUE_WINDOW):m.end() + _CUE_WINDOW]))


def _is_budget(text: str, m: re.Match) -> bool:
    return bool(_BUDGET_BEFORE.search(text[:m.start()]) or _BUDGET_AFTER.match(text, m.end()))


def _is_pay(text: str, m: re.Match) -> bool:
    if _NOT_PAY.match(text, m.end()):
        return False
    if "$" in m.group(0):
        return True
    return _near_pay_cue(text, m)


def _is_money(text: str, m: re.Match) -> bool:
    return "$" in m.group(0) or bool(re.search(r"\bCAD\s*$", text[:m.start()], re.I))


def _as_range(text: str, m: re.Match, value: int) -> tuple[int | None, int | None, str]:
    """A lone figure is the least a job pays, unless it says "up to"."""
    if _UP_TO.search(text[:m.start()]):
        return None, value, m.group(0).strip()
    return value, None, m.group(0).strip()


def names_foreign_currency(text: str) -> bool:
    return bool(_NON_CAD.search(text or ""))


def parse_salary(text: str) -> tuple[int | None, int | None, str | None]:
    if not text:
        return None, None, None
    if _NON_CAD.search(text):
        # Foreign currency stated — don't pretend it's CAD; skip numeric parse.
        return None, None, None

    # Hourly first (so "$40/hr" isn't misread as an annual "$40K"-ish number).
    m = _HOURLY_RANGE.search(text)
    if m:
        lo = _plausible(int(float(m.group(1)) * _HOURS_PER_YEAR))
        hi = _plausible(int(float(m.group(2)) * _HOURS_PER_YEAR))
        if lo or hi:
            return lo, hi, m.group(0).strip()
    m = _HOURLY_SINGLE.search(text)
    if m:
        val = _plausible(int(float(m.group(1)) * _HOURS_PER_YEAR))
        if val:
            return _as_range(text, m, val)

    for m in _RANGE.finditer(text):
        if _is_pay(text, m):
            # "75 - 95K" style ranges put the K on one side only.
            k = m.group(2) or m.group(4)
            lo, hi = _annual(m.group(1), k), _annual(m.group(3), k)
            if lo or hi:
                return lo, hi, m.group(0).strip()

    shorts = list(_SHORT_RANGE.finditer(text))
    # Not the "95K" inside "$75-95K", which would be the top of a range read as the pay.
    singles = [m for m in _SINGLE.finditer(text) if _is_pay(text, m) and _annual(m.group(1), m.group(2))
               and not any(r.start() <= m.start() < r.end() for r in shorts)]
    for m in shorts:
        lo, hi = _annual(m.group(1), "K"), _annual(m.group(2), m.group(3))
        # Without pay wording beside it, a range only counts if there is no other figure.
        if (lo and hi and lo <= hi and not _is_budget(text, m) and _is_pay(text, m)
                and (_near_pay_cue(text, m) or not singles)):
            return lo, hi, m.group(0).strip()

    if not singles:
        return None, None, None
    # Figures marked as money first, so a requisition number isn't taken as the pay.
    m = min(singles, key=lambda m: not _is_money(text, m))
    return _as_range(text, m, _annual(m.group(1), m.group(2)))
