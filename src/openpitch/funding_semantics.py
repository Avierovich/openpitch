"""Reject unambiguous funding mislabels, leaving source evidence intact for audit."""

from __future__ import annotations

import re

_TOTAL = re.compile(
    r"\b(?:total (?:funding|capital|financing|raised)|(?:funding|financing|raised) to date|"
    r"across (?:multiple|all|its|\d+) rounds|lifetime funding|since (?:inception|founding)|"
    r"brings? (?:its |the company's )?(?:total |cumulative )?(?:amount raised|funding|capital raised) to|"
    r"raised (?:a )?total of|cumulative (?:funding|capital|financing|funds raised))\b",
    re.I,
)
_ROUND = re.compile(
    r"\b(?:series [a-z](?:\d+)?|seed|pre-seed|financing|funding|investment) round\b|"
    r"\bseries [a-z](?:\d+)?\b|\bthis round\b",
    re.I,
)
_SECONDARY = re.compile(
    r"\b(?:tender offer|secondary (?:share )?(?:sale|transaction|purchase)|"
    r"employee share sale|existing shares)\b",
    re.I,
)
_PRIMARY = re.compile(r"\b(?:primary (?:funding|capital|investment)|new shares)\b", re.I)


def states_cumulative_funding(text: str | None) -> bool:
    """A bare 'raised X' headline does not establish the company's lifetime total."""
    return bool(_TOTAL.search((text or "").replace("_", " ")))


def funding_mislabel(metric: str, text: str | None) -> bool:
    """Only classify clear scope errors; do not infer a cumulative amount."""
    text = text or ""
    if metric not in {"round_amount", "total_funding"} or not text:
        return False
    if _SECONDARY.search(text) and not (_PRIMARY.search(text) or _TOTAL.search(text)):
        return True
    if metric == "total_funding":
        return not states_cumulative_funding(text)
    return metric == "round_amount" and bool(_TOTAL.search(text) and not _ROUND.search(text))
