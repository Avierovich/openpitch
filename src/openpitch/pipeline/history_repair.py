"""Read-only historical supersession inventory. Never mutate append-only receipts.

Overlay is keyed by content hash, not line number. Mask suspect history rows in
a future reviewed serving release without losing the original source records.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import hashlib
import json

from ..claim_validation import rejection_reason
from ..models import Claim, ResolvedValue
from ..paths import data_dir


def history_id(company_id: str, metric: str, row: dict) -> str:
    key = json.dumps([company_id, metric, row], sort_keys=True, separators=(",", ":"))
    return "hist_" + hashlib.sha256(key.encode()).hexdigest()


def claim_issue(claim_id: str, by_id: dict[str, Claim], trail: frozenset[str] = frozenset()) -> str | None:
    if claim_id in trail:
        return "cyclic_derivation"
    claim = by_id.get(claim_id)
    if not claim:
        return "receipt_missing"
    if issue := rejection_reason(claim):
        return issue
    if claim.source.type.value == "derived":
        if not claim.derivation or not claim.derivation.inputs:
            return "derivation_inputs_missing"
        for input_id in claim.derivation.inputs:
            if issue := claim_issue(input_id, by_id, trail | {claim_id}):
                return "derived_from_" + issue
    return None


def history_review(company_id: str, metric: str, rows: list[dict], claims: list[Claim]) -> list[dict]:
    by_id = {cl.id: cl for cl in claims}
    revisions = []
    for row in rows:
        support = row.get("supporting_claims") or []
        issues = sorted({issue for cid in support if (issue := claim_issue(cid, by_id))})
        if not support:
            issues.append("support_missing")
        if any(cid in by_id and by_id[cid].metric != metric for cid in support):
            issues.append("receipt_metric_mismatch")
        if issues:
            revisions.append({"history_id": history_id(company_id, metric, row),
                              "as_of": row.get("as_of"), "company_id": company_id,
                              "metric": metric, "supporting_claim_ids": support,
                              "reasons": issues, "action": "withhold_pending_review",
                              "superseded_by": None})
    return revisions


def masked_history(company_id: str, metric: str, rows: list[dict], overlay: list[dict]) -> list[dict]:
    """Pure projection helper. A mask does not replace a historical value."""
    reviews = {r["history_id"]: r for r in overlay if r["action"] == "withhold_pending_review"}
    return [{**row, "value": None, "status": "withheld", "history_review": reviews[key]}
            if (key := history_id(company_id, metric, row)) in reviews else dict(row)
            for row in rows]


def inventory(output: Path | None = None) -> dict:
    root = data_dir().resolve()
    if output:
        output = output.resolve()
        if output.exists() or output == root or root in output.parents or output in root.parents:
            raise ValueError("Output must be a new directory outside the original database")
        output.mkdir(parents=True)
    totals, reasons = Counter(), Counter()
    for directory in sorted((root / "history").glob("*")):
        if not directory.is_dir():
            continue
        cid = directory.name
        claim_path = root / "claims" / f"{cid}.json"
        claims = [Claim.model_validate(c) for c in json.loads(claim_path.read_text())] if claim_path.exists() else []
        overlay = []
        for path in sorted(directory.glob("*.jsonl")):
            rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
            changes = history_review(cid, path.stem, rows, claims)
            overlay.extend(changes)
            totals["history_rows"] += len(rows)
            totals["rows_pending_review"] += len(changes)
            for row in changes:
                reasons.update(row["reasons"])
        if overlay:
            totals["companies_pending_review"] += 1
            if output:
                (output / f"{cid}.json").write_text(json.dumps(overlay, indent=2, sort_keys=True) + "\n")
    return {"mode": "read_only_overlay", "counts": dict(totals), "reasons": dict(reasons)}


def served_history(company_id: str, metric: str) -> list[dict]:
    """Public history view: never alter raw storage; fail closed on evidence errors."""
    from .. import store
    from ..serving_gate import enabled

    try:
        rows = store.read_history(company_id, metric)
    except Exception:
        return []
    if not enabled():
        return rows
    try:
        reviews = history_review(company_id, metric, rows, store.read_claims(company_id))
        return masked_history(company_id, metric, rows, reviews)
    except Exception:
        return [{**r, "value": None, "status": "withheld",
                 "history_review": {"reasons": ["evidence_unavailable"]}} for r in rows]



def eligible_history_baseline(company_id: str, metric: str, claims: list[Claim]) -> ResolvedValue | None:
    """Latest receipt-backed numeric history, never a quarantined comparison.

    Raw history remains intact for audit and append deduplication.  Use the
    exact same evidence review as public charts; failed or missing evidence
    cannot become the previous value in a newly reconciled profile.
    """
    from math import isfinite

    from .. import store

    try:
        rows = store.read_history(company_id, metric)
        # Usually the most recent row is valid. Check in append order without
        # hashing/reviewing every old snapshot unnecessarily.
        for row in reversed(rows):
            value = row.get("value")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
                continue
            if history_review(company_id, metric, [row], claims):
                continue
            return ResolvedValue(
                metric=metric, value=value, as_of=row["as_of"],
                estimate_type=row["estimate_type"], confidence=row["confidence"],
                supporting_claims=row["supporting_claims"],
            )
    except (KeyError, ValueError, TypeError, OSError, AttributeError):
        # Malformed history or missing receipt data cannot produce a delta.
        return None
    return None

def event_history_issue(event: dict, history: list[dict]) -> str | None:
    """Only present event values that have eligible historical snapshots.
    A missing historical receipt is not proof of false data.
    """
    payload = event.get("payload") or {}
    day = str(event.get("detected_at", ""))[:10]
    for key in ("previous", "current"):
        value = payload.get(key)
        if value is None:
            continue
        seen = [r for r in history if r.get("value") == value and str(r.get("as_of", "")) <= day]
        if not seen:
            return "historical_evidence_unavailable_or_rejected"
    return None
