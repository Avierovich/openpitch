"""Read-only evaluation of reviewed source receipts; no automatic publication.

Candidate acquisition queries use a strict host rather than raw LLM domain
metadata. Human-reviewed excerpts form a small reproducible evaluation fixture,
not a new company-specific production whitelist.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse

from .. import serving_gate as gate
from ..claim_validation import rejection_reason
from ..models import Claim, Company, Source, SourceType, Speaker, SpeakerRole
from ..paths import data_dir
from ..reconcile.confidence import base_confidence
from .claim_audit import FAMILIES


from ..company_identity import source_domain as issuer_host


OFFICIAL_TERMS = {
    "headcount": '"employees" OR "staff" OR "team"',
    "revenue_growth": '"revenue growth" OR "annualized revenue" OR "annualised revenue"',
    "subscribers": '"members" OR "customers" OR "users"',
}


def plan_queries(name: str, website: str | None) -> list[str]:
    host = issuer_host(website)
    if not host:
        return [f'"{name}" official website investor company announcement']
    return [f'site:{host} "{name}" ({terms})' for terms in OFFICIAL_TERMS.values()]


def candidate_claim(company: Company, host: str, row: dict, as_of: date) -> Claim:
    """Conservative reviewed pilot path, stricter than generic extraction.

    An exact integer employee/member count needs the count+unit phrase; revenue
    growth must bind percentage to revenue, not volume. No lower bounds as points.
    """
    source_url = urlparse(row["url"])
    source_host = source_url.hostname or ""
    if source_url.scheme != "https" or source_url.username or source_url.password:
        raise ValueError("not a safe issuer URL")
    if issuer_host(host) != host or not (source_host == host or source_host.endswith("." + host)):
        raise ValueError("not an approved issuer domain")
    published = date.fromisoformat(row["published_at"])
    if not 0 <= (as_of - published).days <= 366:
        raise ValueError("date outside current pilot window")
    quote = row["quote"]
    metric, value = row["metric"], row["value"]
    if type(value) is not int or re.search(r"\b(?:more than|over|approximately|about|nearly|up to)\s+\$?\d", quote, re.I):
        raise ValueError("not an exact point")
    number = rf"(?<![\d,])(?:{value}|{value:,})(?![\d,])"
    if metric == "headcount":
        expression = number + r"\s+(?:employees|staff)(?:\b|$)"
    elif metric == "subscribers":
        expression = number + r"\s+(?:members|customers|users)(?:\b|$)"
    elif metric == "revenue_growth":
        expression = r"\brevenue,?\s+(?:growing|up)\s+" + number + r"\s*%\s+year-over-year"
    elif metric == "round_amount":
        # Only exact single-figure primary funding; never the mixed total.
        expression = r"\bclosed on \$" + str(value // 1_000_000) + r" million of Series [A-Z] primary funding"
        if value % 1_000_000:
            raise ValueError("unverified money scale")
    else:
        raise ValueError("unsupported reviewed pilot metric")
    if not re.search(expression, quote, re.I):
        raise ValueError("amount, metric or reporting period not bound")
    raw = f"{company.id}|{row['url']}|{metric}|{quote}|{published}"
    claim = Claim(id="clm_pilot_" + hashlib.sha256(raw.encode()).hexdigest()[:16],
                  company_id=company.id, metric=metric, value=value, unit=row["unit"],
                  raw_text=quote, speaker=Speaker(role=SpeakerRole.UNKNOWN),
                  source=Source(type=SourceType.WEB, name=company.name, url=row["url"],
                                published_at=published),
                  extracted_at=datetime.combine(as_of, datetime.min.time()),
                  extractor_model="official-source-reviewed-pilot-v1", base_confidence=0)
    claim.base_confidence = round(base_confidence(claim), 4)
    if reason := rejection_reason(claim):
        raise ValueError(reason)
    return claim


def _families(metrics: set[str]) -> list[str]:
    return sorted(f for f, fields in FAMILIES.items() if fields & metrics)


def evaluate(manifest: Path) -> dict:
    from .run import _reconcile_company

    doc = json.loads(manifest.read_text())
    as_of = date.fromisoformat(doc["as_of"])
    results = []
    for row in doc["companies"]:
        cid = row["id"]
        c = Company.model_validate_json((data_dir() / "companies" / f"{cid}.json").read_text())
        raw = [Claim.model_validate(r) for r in json.loads((data_dir() / "claims" / f"{cid}.json").read_text())
               if r["source"]["type"] != "derived"]
        meta = {"id": cid, "name": c.name, "category": c.category}
        # Hold comparison date constant; never age baseline solely due to pilot.
        now = datetime.combine(as_of, datetime.min.time())
        base, receipts = _reconcile_company(meta, raw, now=now, as_of=as_of, read_previous=False)
        base_verdicts = gate.assess(base, receipts)
        base_metrics = {m for m in base.metrics if not gate.withheld(base_verdicts, m)}
        approved, checks = [], []
        for item in row["candidates"]:
            check = {"metric": item["metric"], "decision": item["decision"]}
            if item["decision"] == "eligible":
                try:
                    claim = candidate_claim(c, row["issuer_domain"], item, as_of)
                    approved.append(claim)
                    check["claim_id"] = claim.id
                except ValueError as e:
                    check["decision"] = str(e)
            checks.append(check)
        projected, receipts = _reconcile_company(meta, raw + approved, now=now, as_of=as_of,
                                                  read_previous=False)
        verdicts = gate.assess(projected, receipts)
        accepted = {m for m in projected.metrics if not gate.withheld(verdicts, m)}
        results.append({"company_id": cid, "baseline_families": _families(base_metrics),
                        "projected_families": _families(accepted),
                        "new_fields": sorted(accepted - base_metrics),
                        "new_family_fields": sorted(m for m in accepted - base_metrics
                                                    if any(m in fields and f not in _families(base_metrics)
                                                           for f, fields in FAMILIES.items())),
                        "accepted_receipts": [cl.model_dump(mode="json") for cl in approved],
                        "resolved_selected_pilot_claim_ids": sorted({cl.id for cl in approved if any(
                            cl.id in rv.supporting_claims and m in accepted for m, rv in projected.metrics.items())}),
                        "checks": checks, "queries": plan_queries(c.name, row["issuer_domain"]),
                        "source_metadata_malformed": bool(c.website and not issuer_host(c.website)),
                        "notes": row.get("notes")})
    return {"scope": doc["scope"], "profiles": len(results),
            "baseline_profiles_3plus_families": sum(len(r["baseline_families"]) >= 3 for r in results),
            "projected_profiles_3plus_families": sum(len(r["projected_families"]) >= 3 for r in results),
            "added_fields": sum(len(r["new_fields"]) for r in results),
            "results": results}
