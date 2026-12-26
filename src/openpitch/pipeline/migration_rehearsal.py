"""Copied-data repair rehearsal, not a production migration command.

No network calls, no source mutation, no artificial history/events/digest.
Uses only local receipts and optionally the reviewed pilot manifest.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime
import hashlib
import json
import math
from pathlib import Path
import shutil

from .. import serving_gate as gate
from ..company_identity import canonical_ranking, canonical_alias_map
from ..config import load_issuer_aliases
from ..funding_ledger import build_ledger
from ..models import Claim, Company
from ..paths import data_dir
from .claim_audit import FAMILIES, _write
from .recovery_pilot import evaluate


def _hashes(root: Path, directories: tuple[str, ...]) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for directory in directories for p in sorted((root / directory).rglob("*")) if p.is_file()}


def _coverage(c: Company, claims: list[Claim]) -> dict:
    verdicts = gate.assess(c, claims)
    metrics = sorted(m for m in c.metrics if not gate.withheld(verdicts, m))
    return {"metrics": metrics, "withheld": len(c.metrics) - len(metrics),
            "families": sorted(f for f, keys in FAMILIES.items() if keys & set(metrics))}


def _rank_value(c: Company, cov: dict) -> float:
    rv = c.metrics.get("valuation")
    return float(rv.value) if rv and "valuation" in cov["metrics"] and isinstance(rv.value, (int, float)) else 0


def _summary(ids: list[str], coverage: dict) -> dict:
    rows = [coverage[cid] for cid in ids]
    return {"profiles": len(rows), "usable_fields": sum(len(r["metrics"]) for r in rows),
            "withheld_fields": sum(r["withheld"] for r in rows),
            "profiles_3plus_families": sum(len(r["families"]) >= 3 for r in rows),
            "families": dict(Counter(f for r in rows for f in r["families"]))}


def rehearse(destination: Path, pilot: Path | None = None) -> dict:
    from .run import _reconcile_company

    src = data_dir().resolve()
    destination = destination.resolve()
    if (destination.exists() or destination == src or src in destination.parents
            or destination in src.parents):
        raise ValueError("Destination must be a new directory outside original data tree")
    # Verify gate remains on for the actual rehearsal.
    if not gate.enabled():
        raise ValueError("Rehearsal requires the serving gate")
    before_hashes = _hashes(src, ("claims", "history", "events", "digest", "companies"))
    shutil.copytree(src, destination)
    aliases = load_issuer_aliases()
    all_profiles = [Company.model_validate_json(p.read_text()) for p in sorted((src / "companies").glob("*.json"))]
    issuers = [c for c in canonical_ranking(all_profiles, aliases) if not c.listing]
    additions = {}
    pilot_date = None
    if pilot:
        pilot_result = evaluate(pilot)
        pilot_date = date.fromisoformat(json.loads(pilot.read_text())["as_of"])
        additions = {row["company_id"]: [Claim.model_validate(r) for r in row["accepted_receipts"]]
                     for row in pilot_result["results"]}
    initial, repaired, recovered, profiles = {}, {}, {}, {}
    failures = []
    added = 0
    for c in issuers:
        path = src / "claims" / f"{c.id}.json"
        if not path.exists():
            failures.append({"id": c.id, "reason": "missing_receipt_file"})
            continue
        original_rows = json.loads(path.read_text())
        original = [Claim.model_validate(r) for r in original_rows]
        raw = [r for r in original if r.source.type.value != "derived"]
        meta = {"id": c.id, "name": c.name, "category": c.category}
        initial[c.id] = _coverage(c, original)
        # Repair old profile at its old processing date; replay reviewed evidence at
        # its own fixed evaluation date. Preserve published processing timestamps.
        old_at = datetime.combine(c.last_updated, datetime.min.time())
        base, claims = _reconcile_company(meta, raw, now=old_at, as_of=c.last_updated, read_previous=False)
        repaired[c.id] = _coverage(base, claims)
        reviewed = additions.get(c.id, [])
        if reviewed:
            now = datetime.combine(pilot_date, datetime.min.time())
            base, claims = _reconcile_company(meta, raw + reviewed, now=now, as_of=pilot_date, read_previous=False)
        recovered[c.id] = _coverage(base, claims)
        projected = c.model_copy(update={"metrics": base.metrics, "quarantined_claims": base.quarantined_claims})
        profiles[c.id] = projected
        existing_ids = {cl.id for cl in original}
        # Exact raw objects are retained, including invalid and old derivations.
        new_rows = [cl.model_dump(mode="json") for cl in claims if cl.id not in existing_ids]
        added += len(new_rows)
        _write(destination / "claims" / f"{c.id}.json", original_rows + new_rows)
        _write(destination / "companies" / f"{c.id}.json",
               projected.model_dump(mode="json", exclude={"listing"}))
        ledger = build_ledger(c.id, raw + reviewed, aliases)
        _write(destination / "funding-ledger" / f"{c.id}.json", ledger.model_dump(mode="json"))
        if json.loads((destination / "claims" / f"{c.id}.json").read_text())[:len(original_rows)] != original_rows:
            raise RuntimeError("Original receipt prefix changed")
    source_unchanged = before_hashes == _hashes(src, ("claims", "history", "events", "digest", "companies"))
    archival_unchanged = _hashes(src, ("history", "events", "digest")) == _hashes(destination, ("history", "events", "digest"))
    assert source_unchanged and archival_unchanged
    ids = list(initial)
    fixed_top = [c.id for c in sorted((c for c in issuers if c.id in initial),
                                    key=lambda c: (-_rank_value(c, initial[c.id]), c.id))[:50]]
    current_top = sorted(ids, key=lambda cid: (-_rank_value(profiles[cid], recovered[cid]), cid))[:50]
    # Rank metadata is recalculated on the same sanitized valuation ordering used
    # for the dashboard. No universe entries/exits are invented by a repair.
    rank = {cid: idx for idx, cid in enumerate(sorted(ids, key=lambda cid: (
        -_rank_value(profiles[cid], recovered[cid]), cid)), 1)}
    def attention(cid):
        c = profiles[cid]
        for metric in ("valuation", "total_funding", "round_amount"):
            if metric in recovered[cid]["metrics"]:
                value = c.metrics[metric].value
                if isinstance(value, (int, float)) and value > 0:
                    return math.log10(value)
        return 0.0

    maximum = max((attention(cid) for cid in ids), default=0)
    for cid, profile in profiles.items():
        profile.vc_attention_score = round(attention(cid) / maximum * 100, 1) if maximum else 0
        profile.universe_rank = rank[cid]
        profile.in_universe = rank[cid] <= 50
        _write(destination / "companies" / f"{cid}.json", profile.model_dump(mode="json", exclude={"listing"}))
    _write(destination / "universe.json", {"size": 50, "selected": current_top,
           "ranked": [{"id": cid, "rank": rank[cid], "score": profiles[cid].vc_attention_score}
                      for cid in sorted(rank, key=rank.get)],
           "entries": [], "exits": []})
    _write(destination / "index.json", {"companies": sorted(c.id for c in all_profiles),
           "issuer_aliases": canonical_alias_map(all_profiles, aliases)})
    report = {"mode": "copy_only_rehearsal_reviewed_evidence_replay" if pilot else "copy_only_rehearsal",
              "all": {key: _summary(ids, cov) for key, cov in (("before", initial), ("repaired", repaired), ("replayed", recovered))},
              "fixed_baseline_top50": {key: _summary(fixed_top, cov) for key, cov in (("before", initial), ("repaired", repaired), ("replayed", recovered))},
              "replayed_top50": _summary(current_top, recovered),
              "fixed_top50_ids": fixed_top, "replayed_top50_ids": current_top,
              "source_unchanged": source_unchanged, "archival_files_unchanged": archival_unchanged,
              "new_receipts_in_copy": added, "new_events": 0, "new_historical_rows": 0,
              "failures": failures, "pilot_profiles_with_receipts": len([v for v in additions.values() if v])}
    _write(destination / "quality" / "migration-rehearsal.json", report)
    return report
