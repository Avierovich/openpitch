"""Conservative funded-event observations, separate from aggregate metrics.

No source-publication date is misrepresented as a financing date; no sum of
potentially overlapping closes. A lower bound is at most a single supported
closed primary raise or explicit cumulative figure.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from .claim_validation import _ROUND_STAGE, _normal_stage, rejection_reason
from .company_identity import resolve_alias
from .models import Claim, Source
from .serving_gate import _SCALE, _USD_AMOUNT


class FundingReceipt(BaseModel):
    claim_id: str
    source: Source
    quote: str
    amount_usd: float | None = None


class FundingObservation(BaseModel):
    id: str
    company_id: str
    stage: str | None = None
    event_date: date | None = None
    reported_first: date | None = None
    reported_last: date | None = None
    scope: Literal["primary", "secondary", "mixed", "unknown", "cumulative"]
    status: Literal["reported_closed", "unconfirmed", "unclear"]
    amount_usd: float | None = None
    receipts: list[FundingReceipt] = Field(default_factory=list)
    overlap_uncertain: bool = True


class FundingLedger(BaseModel):
    company_id: str
    observations: list[FundingObservation]
    lower_bound_usd: float | None = None
    lower_bound_receipts: list[str] = Field(default_factory=list)
    method: str = "max_supported_closed_primary_or_explicit_cumulative; never sum overlapping observations"


_UNCONFIRMED = re.compile(r"\b(?:in talks|rumou?red|seeking|plans? to|aims? to|could raise|"
                          r"targeting|reportedly raising|is raising|expects? to raise)\b", re.I)
_CLOSED = re.compile(r"\b(?:raised|has raised|secured|closed|completed|announced)\b", re.I)
_SECONDARY = re.compile(r"\b(?:secondary|tender offer|existing shares|employee share sale)\b", re.I)
_EXPLICIT_CLOSE_DATE = re.compile(r"\b(?:closed|completed|raised)\s+on\s+(\d{4}-\d{2}-\d{2})\b", re.I)
_PRIMARY = re.compile(r"\b(?:primary|new shares|new capital)\b", re.I)
_TOTAL_BEFORE = re.compile(r"(?:total (?:funding|capital|financing|raised)|"
                           r"funding to date|raised (?:a )?total of|"
                           r"cumulative (?:funding|capital|financing))\s*(?:of|to|at|is|:|=|reached)?\s*$", re.I)
_TOTAL_AFTER = re.compile(r"^\s*(?:in )?(?:total (?:funding|capital|financing)|(?:raised|funding) to date|"
                          r"since (?:inception|founding))\b", re.I)
_ROUND_BEFORE = re.compile(r"\b(?:raised|secured|closed|completed|announced|raising)\s+(?:a |an )?$", re.I)
_ROUND_AFTER = re.compile(r"^\s*(?:(?:in |for |a |an |its )+)?(?:series\s+[a-z](?:\d+)?|"
                          r"seed|pre[- ]seed|funding round|financing round|investment round|round)\b", re.I)


def bound_money(claim: Claim, metric: str) -> bool:
    """Require the exact amount to bind lexically to scope. Fail closed on ambiguity.

    With one USD figure, an already validated scope suffices; multi-amount quotes
    require a nearby scope label (not just another number elsewhere in the quote).
    """
    matches = list(_USD_AMOUNT.finditer(claim.raw_text))
    value_matches = []
    for match in matches:
        n1, sc1, n2, sc2 = match.groups()
        n, scale = (n1, sc1) if n1 else (n2, sc2)
        amount = float(n.replace(",", "")) * _SCALE.get((scale or "").lower(), 1)
        if amount == claim.value:
            value_matches.append(match)
    if not value_matches:
        return False
    for match in value_matches:
        before = claim.raw_text[max(0, match.start() - 100):match.start()]
        after = claim.raw_text[match.end():match.end() + 80]
        total_bound = bool(_TOTAL_BEFORE.search(before) or _TOTAL_AFTER.search(after))
        round_bound = bool(_ROUND_BEFORE.search(before) or _ROUND_AFTER.search(after))
        if metric == "total_funding" and total_bound and not round_bound:
            return True
        if metric == "round_amount" and round_bound and not total_bound:
            return True
    return False


def build_ledger(company_id: str, claims: list[Claim], aliases: dict[str, str] | None = None) -> FundingLedger:
    aliases = aliases or {}
    canonical = resolve_alias(company_id, aliases)
    grouped: dict[tuple, FundingObservation] = {}
    for cl in sorted(claims, key=lambda c: c.id):
        if (resolve_alias(cl.company_id, aliases) != canonical
                or cl.metric not in {"round_amount", "total_funding", "latest_round"}):
            continue
        text = cl.raw_text
        stage_matches = {_normal_stage(m.group()): m.group() for m in _ROUND_STAGE.finditer(text)}
        stage = next(iter(stage_matches)) if len(stage_matches) == 1 else None
        # Secondary and mixed reports are kept as audit observations without
        # publishing a potentially mis-scoped amount.
        secondary, primary = bool(_SECONDARY.search(text)), bool(_PRIMARY.search(text))
        scope = ("cumulative" if cl.metric == "total_funding" else
                 "mixed" if secondary and primary else "secondary" if secondary else
                 "primary" if _CLOSED.search(text) or primary else "unknown")
        unconfirmed = bool(_UNCONFIRMED.search(text) or
                           {"unconfirmed", "rumored", "in_talks", "forward_looking"} & set(cl.qualifiers))
        status = ("unconfirmed" if unconfirmed else "reported_closed" if
                  _CLOSED.search(text) or cl.metric == "total_funding" else "unclear")
        amount = (float(cl.value) if cl.metric != "latest_round" and
                  scope in {"primary", "cumulative"} and rejection_reason(cl) is None and
                  bound_money(cl, cl.metric) else None)
        # Group identical stage/amount/status/scope regardless of syndicated report
        # date. Unknown dates and amounts never establish distinct financings.
        date_match = _EXPLICIT_CLOSE_DATE.search(text)
        event_date = None
        if date_match and status == "reported_closed":
            try:
                event_date = date.fromisoformat(date_match.group(1))
                if cl.source.published_at and event_date > cl.source.published_at:
                    event_date = None
            except ValueError:
                pass
        key = (canonical, stage, scope, status, amount, event_date)
        if key not in grouped:
            digest = hashlib.sha256(repr(key).encode()).hexdigest()[:16]
            grouped[key] = FundingObservation(id=f"fin_{digest}", company_id=canonical,
                                              stage=stage, scope=scope, status=status, event_date=event_date,
                                              amount_usd=amount)
        row = grouped[key]
        if cl.source.published_at:
            dates = [d for d in (row.reported_first, row.reported_last, cl.source.published_at) if d]
            row.reported_first, row.reported_last = min(dates), max(dates)
        row.receipts.append(FundingReceipt(claim_id=cl.id, source=cl.source,
                                           quote=cl.raw_text, amount_usd=amount))
    observations = sorted(grouped.values(), key=lambda r: r.id)
    candidates = [r for r in observations if r.status == "reported_closed" and
                  r.scope in {"cumulative", "primary"} and r.amount_usd is not None and not any(
                      re.search(r"\b(?:approximately|about|around|nearly|almost|up to|roughly)\b",
                                receipt.quote, re.I) for receipt in r.receipts)]
    winner = max(candidates, key=lambda r: (r.amount_usd, r.id)) if candidates else None
    return FundingLedger(company_id=canonical, observations=observations,
                         lower_bound_usd=winner.amount_usd if winner else None,
                         lower_bound_receipts=[r.claim_id for r in winner.receipts] if winner else [])
