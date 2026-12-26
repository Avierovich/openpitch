"""Validation at the claim boundary, independent of the serving gate kill switch.

Unusable claims are preserved in raw claim storage for audit; only candidates that
pass this validator reach derivation and reconciliation. No invented conversions.
"""
from __future__ import annotations

import math
import re

from .config import load_metrics
from .funding_semantics import funding_mislabel
from .models import Claim
from .serving_gate import _cfg, _close, _quotes, _split_unit, _USD_AMOUNT

_ROUND_STAGE = re.compile(r"\b(?:pre[- ]?seed|seed|series\s+[a-z](?:\d+)?|"
                          r"bridge round|growth round|extension round)\b", re.I)
_VOLUME = re.compile(r"\b(?:gmv|gross merchandise value|tpv|total payment volume|payment volume|"
                     r"transaction volume|bookings|assets under management|aum|deposits)\b", re.I)
_RECURRING = re.compile(r"\b(?:arr|annual recurring|recurring revenue|mrr|acv|run[- ]rate|"
                        r"in revenue|revenue of|revenue reached|revenue hit|revenue was|revenue is)\b", re.I)
_PRIMARY_ROUND = re.compile(r"\b(?:rais(?:e[sd]?|ing)|raised|secur(?:ed|es)|funding|financing|"
                            r"investment|round)\b", re.I)
_FOREIGN_MARKER = re.compile(r"(?:\b(?:EUR|GBP|CNY|RMB|HKD|JPY|KRW|INR|AED|SAR|CAD|AUD)\b|"
                             r"€|£|¥|₹|HK\$|C\$|A\$)", re.I)


def _normal_stage(s: str) -> str:
    return re.sub(r"[\s-]+", "", s).casefold()


def evidence_has_stage(value: str, raw_text: str) -> bool:
    return bool(_ROUND_STAGE.fullmatch(value.strip()) and _normal_stage(value) in {
        _normal_stage(m.group()) for m in _ROUND_STAGE.finditer(raw_text or "")
    })


def volume_mislabel(metric: str, raw_text: str) -> bool:
    return (metric in {"arr", "mrr", "acv"} and bool(_VOLUME.search(raw_text))
            and not _RECURRING.search(raw_text))


def rejection_reason(claim: Claim) -> str | None:
    md = load_metrics().get(claim.metric)
    if md is None:
        return "unknown_metric"
    value, text, unit = claim.value, claim.raw_text or "", md.unit
    if not text.strip():
        return "missing_quote"
    if funding_mislabel(claim.metric, text):
        return "funding_scope"
    if volume_mislabel(claim.metric, text):
        return "volume_not_revenue"
    if claim.metric in {"arr", "mrr", "acv"} and "forward_looking" in claim.qualifiers:
        return "future_target"
    if unit == "object":
        # Latest round v2: a stage string actually stated in evidence; amounts
        # continue to live in the numeric round_amount metric.
        stage = value.get("stage") if isinstance(value, dict) else value
        if not isinstance(stage, str) or not evidence_has_stage(stage, text):
            return "round_stage_not_evidenced"
        # Do not carry arbitrary imported object keys into the headline.
        if isinstance(value, dict) and set(value) != {"stage"}:
            return "unsupported_round_object"
        return None
    if unit == "list":
        if (not isinstance(value, list) or not value or len(value) > 20
                or any(not isinstance(n, str) or not n.strip() or len(n) > 100
                       or n.casefold() not in text.casefold() for n in value)):
            return "customer_names_not_evidenced"
        # A name appearing in text is not enough. Require customer/contract context.
        if not re.search(r"\b(?:customers?|clients?|uses?|using|deployed|contract(?:ed|s)?|"
                         r"adopted|selected|purchased)\b", text, re.I):
            return "customer_relationship_not_evidenced"
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return "invalid_numeric_shape"
    if claim.metric in {"round_amount", "total_funding"} and len(list(_USD_AMOUNT.finditer(text))) > 1:
        from .funding_ledger import bound_money
        if not bound_money(claim, claim.metric):
            return "funding_amount_scope_ambiguous"
    if claim.metric == "round_amount" and not (_PRIMARY_ROUND.search(text.replace("_", " "))
                                               or _ROUND_STAGE.search(text)):
        return "round_context_missing"
    cfg = _cfg()
    if unit == "USD":
        currency, scale = _split_unit(claim.unit)
        bare, _, usd = _quotes(text)
        # Require a USD receipt if evidence names a foreign currency. Reject
        # ambiguous/foreign-only values instead of using a static FX guess.
        if (currency not in set(cfg["usd_units"]) or _FOREIGN_MARKER.search(text)):
            if not any(_close(v, value, cfg["face_tolerance"]) for v in usd):
                return "currency_or_unit_unverified"
        if scale > 1 and value < scale:
            applied = any(_close(n * scale, value, cfg["face_tolerance"]) for n in bare)
            if not applied or any(_close(n, value, cfg["face_tolerance"]) for n in bare):
                return "scale_not_normalized"
        if value < cfg["usd_floors"].get(claim.metric, 0):
            return "below_magnitude_floor"
    elif claim.unit:
        allowed = {"count": {"count", "people", "employees", "users", "customers", "roles", "jobs", "open positions",
                                      "businesses", "companies", "organizations", "members", "teams",
                                      "creators"},
                   "pct": {"pct", "%", "percent", "percentage"},
                   "x": {"x", "multiple"}}.get(unit, {unit})
        if claim.unit.strip().casefold() not in allowed:
            return "unit_mismatch"
    if unit == "count" and not float(value).is_integer():
        return "non_integer_count"
    bounds = cfg["bounds"].get(claim.metric)
    if bounds and not bounds[0] <= value <= bounds[1]:
        return "outside_bounds"
    return None
