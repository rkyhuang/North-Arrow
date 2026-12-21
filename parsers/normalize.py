"""Normalize a raw location string + detect remote/hybrid and Vancouver metro.

``location_normalized`` is one of: Vancouver | Remote | Hybrid | Other | Unknown.
``is_remote`` is True for fully-remote roles (used by the commute estimator).
Metro detection drives the out-of-metro disqualifier in the scorer.
"""
from __future__ import annotations

import re

# Cities/areas that count as "Vancouver metro" for this search — the full
# Metro Vancouver Regional District, not just the City of Vancouver, since
# these are all genuinely commutable even if some rides are long.
METRO_CITIES = [
    "vancouver", "burnaby", "new westminster", "new west", "richmond",
    "north vancouver", "west vancouver", "coquitlam", "port moody",
    "port coquitlam", "surrey", "delta", "tsawwassen", "ladner",
    "langley", "maple ridge", "pitt meadows", "white rock",
    "bowen island", "anmore", "belcarra", "lions bay",
]
_METRO = METRO_CITIES + ["metro vancouver", "lower mainland"]
_REMOTE = ["remote", "work from home", "wfh", "anywhere", "fully remote"]
_HYBRID = ["hybrid", "flexible location", "partially remote"]


# Places that are clearly somewhere else. A hybrid job is only ruled out when its
# location names one of these; some sources put the employer's name in the
# location field, so unrecognised text isn't proof of another city.
_ELSEWHERE_RE = re.compile(
    r"\b(?:alberta|saskatchewan|manitoba|ontario|quebec|québec|new brunswick|nova scotia"
    r"|newfoundland|prince edward island|yukon|nunavut|northwest territories"
    r"|calgary|edmonton|toronto|mississauga|ottawa|montreal|montréal|winnipeg|halifax"
    r"|victoria|nanaimo|kelowna|kamloops|prince george|vernon|penticton|abbotsford"
    r"|chilliwack|squamish|whistler|united states|usa)\b"
    r"|,\s*(?:ab|sk|mb|on|qc|nb|ns|nl|pe|yt|nt|nu)\b"
)
# "Hybrid" as a way of working, not "hybrid vehicles" or "not a hybrid role".
_HYBRID_WORK_RE = re.compile(
    r"(?<!not )(?<!not a )(?<!non-)(?<!no )(?<!isn't )(?<!isn't a )\bhybrid\b"
    r"(?![\s-]+(?:and electric|electric|or electric|vehicles?|cars?|trucks?|bus(?:es)?|fleets?|engines?|clouds?|apps?)\b)"
)


def _has(text: str, terms: list[str]) -> bool:
    return any(t in text for t in terms)


def normalize_location(location: str, description: str = "") -> tuple[str, bool]:
    loc = (location or "").lower().strip()
    desc = (description or "").lower()

    is_remote = _has(loc, _REMOTE) or "fully remote" in desc
    is_hybrid = _has(loc, _HYBRID) or bool(_HYBRID_WORK_RE.search(desc))

    if not loc:
        return "Unknown", is_remote

    in_metro = _has(loc, _METRO)

    if is_remote and not in_metro:
        return "Remote", True
    # Hybrid still means office days, so a hybrid job in another city is out.
    if is_hybrid and (in_metro or not _ELSEWHERE_RE.search(loc)):
        return "Hybrid", False
    if "vancouver" in loc:
        return "Vancouver", is_remote
    if in_metro:
        return "Vancouver", is_remote  # treat metro municipalities as Vancouver-area
    if is_remote:
        return "Remote", True
    return "Other", is_remote
