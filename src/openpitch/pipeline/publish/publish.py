"""Persist a company's resolved data + emit events + build the digest (FRD §7)."""

from __future__ import annotations

from datetime import datetime

from ... import store
from ... import serving_gate as gate
from ...claim_validation import rejection_reason
from ..history_repair import claim_issue
from ...funding_ledger import build_ledger
from ...paths import data_dir
from ...models import Claim, Company, Event, Source
from .events import detect_events


def _sources_by_metric(claims: list[Claim]) -> dict[str, list[Source]]:
    out: dict[str, list[Source]] = {}
    for c in claims:
        out.setdefault(c.metric, [])
        if c.source.type.value != "derived" and not rejection_reason(c) and c.source not in out[c.metric]:
            out[c.metric].append(c.source)
    return out


def publish_company(
    company: Company, claims: list[Claim], *, now: datetime
) -> list[Event]:
    """Persist a company profile + claims + history, and return emitted events."""
    prev = store.read_company(company.id)
    prev_metrics = prev.metrics if prev else {}
    active = company.metrics
    if gate.enabled():
        # A revalidation/correction is not a new economic event. Require
        # previous/current evidence to pass; a numeric change based exclusively
        # on material already published before the prior profile update is not news.
        by_id = {c.id: c for c in claims}
        prev_ok = {}
        verdicts = gate.assess(company, claims)
        for metric, rv in prev_metrics.items():
            if rv.supporting_claims and not any(claim_issue(cid, by_id) for cid in rv.supporting_claims):
                prev_ok[metric] = rv
        prev_metrics = prev_ok
        active = {}
        for metric, rv in company.metrics.items():
            if gate.withheld(verdicts, metric) or not rv.supporting_claims or any(
                    claim_issue(cid, by_id) for cid in rv.supporting_claims):
                continue
            if prev and metric in prev.metrics and metric not in prev_metrics:
                continue
            if prev and metric in prev_metrics and rv.value != prev_metrics[metric].value:
                dates = [by_id[cid].source.published_at for cid in rv.supporting_claims if cid in by_id]
                if not any(d and d > prev.last_updated for d in dates):
                    continue
            active[metric] = rv

    events = detect_events(
        company.id, company.name, prev_metrics, active,
        sources_by_metric=_sources_by_metric(claims), now=now,
    )

    store.write_claims(company.id, claims)
    store.write_company(company)
    ledger = build_ledger(company.id, claims)
    store._write_json(data_dir() / "funding-ledger" / f"{company.id}.json", ledger.model_dump(mode="json"))

    # Append history only when a metric's value changed since the last snapshot.
    for metric, rv in company.metrics.items():
        last = store.last_history(company.id, metric)
        if last is None or last.value != rv.value or last.confidence != rv.confidence:
            store.append_history(company.id, metric, rv)

    store.append_events(events)
    return events


def write_digest_for(day: str, events: list[Event]) -> str:
    """Render + persist the 'what moved today' digest; returns the markdown."""
    lines = [f"# What moved — {day}", ""]
    if not events:
        lines.append("_No material changes today._")
    else:
        by_company: dict[str, list[Event]] = {}
        for e in events:
            by_company.setdefault(e.company_name or e.company_id, []).append(e)
        for company, evs in sorted(by_company.items()):
            lines.append(f"## {company}")
            for e in evs:
                band = "high" if e.confidence >= 0.75 else "medium" if e.confidence >= 0.5 else "low"
                from ...mcp_server.tools import _gate_events
                served = _gate_events([e.model_dump(mode="json")])[0]
                lines.append(f"- **{e.type.value}** — {served['summary']} _(confidence: {band})_")
            lines.append("")
    md = "\n".join(lines)
    store.write_digest(day, md)
    return md
