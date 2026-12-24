"""Reject unambiguous funding mislabels, leaving source evidence intact for audit."""

from __future__ import annotations

import re

_TOTAL = re.compile(
    r"\b(?:total (?:funding|capital|financing|raised)|(?:funding|financing|raised) to date|"
    r"across (?:multiple|all|its|\d+) rounds|(?:over|through|in) \d+ (?:funding )?rounds|lifetime funding|since (?:inception|founding))\b",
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
    return bool(_TOTAL.search(text or ""))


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



def funding_history_supported(metric: str, ids, claims_by_id: dict) -> bool:
    """Historical funding values are serveable only with valid retained evidence."""
    if metric not in {"total_funding", "round_amount"}:
        return True
    return bool(ids) and all(
        cid in claims_by_id and not funding_mislabel(metric, claims_by_id[cid].raw_text)
        for cid in ids
    )
