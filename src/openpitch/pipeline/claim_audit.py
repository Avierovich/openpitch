"""Read-only, deterministic repair projection from committed local receipts."""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import hashlib

from .. import serving_gate as gate
from ..claim_validation import rejection_reason
from .. import store
from ..company_identity import canonical_ranking
from ..config import load_issuer_aliases
from ..models import Claim, Company
from ..paths import data_dir


FAMILIES = {
    "valuation": {"valuation"},
    "funding": {"total_funding", "round_amount", "latest_round"},
    "operating_economics": {"arr", "mrr", "acv", "revenue_growth", "nrr"},
    "traction": {"subscribers", "notable_customers"},
    "people": {"headcount", "headcount_growth", "open_roles"},
}


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def audit(output: Path | None = None) -> dict:
    from .run import _reconcile_company
    from ..funding_ledger import build_ledger

    if output is not None:
        output = output.resolve()
        source = data_dir().resolve()
        if output == source or source in output.parents or output in source.parents or output.exists():
            raise ValueError("Projection requires a new directory outside the original database tree")
        output.mkdir(parents=True, exist_ok=False)

    companies = [Company.model_validate_json(p.read_text())
                 for p in sorted((data_dir() / "companies").glob("*.json"))]
    issuers = [c for c in canonical_ranking(companies, load_issuer_aliases(), store.read_index_aliases()) if not c.listing]
    top = sorted(issuers, key=lambda c: (
        -float(c.metrics["valuation"].value) if "valuation" in c.metrics and
        isinstance(c.metrics["valuation"].value, (float, int)) else 0, c.id))[:50]
    groups = {"all": {c.id for c in issuers}, "baseline_top50": {c.id for c in top}}
    totals = {key: Counter() for key in groups}
    reasons = Counter()
    for c in issuers:
        path = data_dir() / "claims" / f"{c.id}.json"
        if not path.exists():
            for key, ids in groups.items():
                if c.id in ids:
                    totals[key]["missing_receipt_files"] += 1
            continue
        claims = [Claim.model_validate(raw) for raw in json.loads(path.read_text())]
        raw = [cl for cl in claims if cl.source.type.value != "derived"]
        for cl in raw:
            if reason := rejection_reason(cl):
                reasons[reason] += 1
        before = gate.assess(c, claims)
        projected, receipts = _reconcile_company(
            {"id": c.id, "name": c.name, "category": c.category},
            raw, now=datetime.combine(c.last_updated, datetime.min.time()),
            as_of=c.last_updated, read_previous=False)
        after = gate.assess(projected, receipts)
        if output is not None:
            raw_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            ledger = build_ledger(c.id, raw, load_issuer_aliases())
            # Preserve the complete original profile in the source database and
            # write only a separate prospective replacement. No history/event append.
            projected = c.model_copy(update={"metrics": projected.metrics,
                                              "quarantined_claims": projected.quarantined_claims})
            _write(output / "profiles" / f"{c.id}.json", projected.model_dump(mode="json"))
            _write(output / "evidence" / f"{c.id}.json", {
                "original_receipts_sha256": raw_hash,
                "original_claim_ids": [cl.id for cl in claims],
                "new_derived_claims": [cl.model_dump(mode="json") for cl in receipts
                                       if cl.source.type.value == "derived" and cl.id not in {r.id for r in claims}],
                "quarantine": [{"claim_id": cl.id, "reason": reason} for cl in raw
                               if (reason := rejection_reason(cl))],
                "ledger": ledger.model_dump(mode="json"),
                "projected_withheld": {m: v.as_dict() for m, v in after.items()},
            })
        for key, ids in groups.items():
            if c.id not in ids:
                continue
            total = totals[key]
            total["profiles"] += 1
            for label, profile, verdicts in (("before", c, before), ("projected", projected, after)):
                held = {m for m, v in verdicts.items() if v.action == gate.WITHHOLD}
                available = set(profile.metrics) - held
                total[f"{label}_withheld"] += len(held)
                total[f"{label}_usable"] += len(available)
                total[f"{label}_profiles_with_usable"] += bool(available)
                total[f"{label}_profiles_3plus_fields"] += len(available) >= 3
                families = {f for f, members in FAMILIES.items() if members & available}
                total[f"{label}_profiles_3plus_families"] += len(families) >= 3
                for family in families:
                    total[f"{label}_family_{family}"] += 1
                for metric in ("valuation", "arr", "total_funding", "round_amount", "latest_round",
                               "headcount", "notable_customers"):
                    total[f"{label}_{metric}"] += metric in available
    report = {"mode": "isolated_projection" if output else "read_only_preview",
              "groups": {k: dict(v) for k, v in totals.items()},
              "rejected_claim_reasons": dict(reasons)}
    if output:
        _write(output / "manifest.json", report)
    return report
