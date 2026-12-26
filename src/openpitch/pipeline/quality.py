"""Data-quality report for dashboard/readiness review.

The report is intentionally simple and deterministic: it reads the generated
company JSON plus the watchlist and surfaces coverage gaps before a dashboard is
treated as credible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from html import escape

from .. import serving_gate as gate
from .. import store
from ..lifecycle import eligible, info as lifecycle_info, metric_held, review_signals
from ..company_identity import ambiguous_names, canonical_alias_map, canonical_ranking, source_domain
from ..config import load_issuer_aliases, load_watchlist
from ..paths import config_dir, data_dir


CORE_METRICS = ("valuation", "arr", "total_funding", "round_amount", "headcount")
HIGH_PRIORITY_CATEGORIES = {
    "foundation-model",
    "ai-infra",
    "coding-agent",
    "enterprise-ai",
    "vertical-app",
    "data-eval",
    "generative-media",
    "robotics",
    "science",
    "consumer-ai",
}
# Categories where ARR is the expected headline metric and usually disclosed.
# Frontier labs, infra/chips, robotics and defense rarely publish ARR, so a
# missing ARR there is reality — not a fixable quality gap — and shouldn't warn.
ARR_EXPECTED_CATEGORIES = {
    "vertical-app",
    "enterprise-ai",
    "ai-agents",
    "coding-agent",
    "data-eval",
    "generative-media",
    "consumer-ai",
}
# A company that raised this much has a public post-money valuation somewhere; missing
# it is an ingestion failure (the Sierra case: $15.8B company ranked #75 on funding
# alone), not reality. Checked over ALL profiles — Sierra sat OUTSIDE the top 50,
# which is exactly why a top-50-scoped check could never catch this class.
FUNDING_VALUATION_FLOOR = 100_000_000
ROUND_VALUATION_FLOOR = 50_000_000


@dataclass(frozen=True)
class QualitySnapshot:
    generated_at: date
    total_profiles: int
    watchlist_size: int
    top50_size: int
    profiles_with_metrics: int
    top50_missing_valuation: list[str]
    top50_missing_arr: list[str]
    top50_no_metrics: list[str]
    unprofiled_high_priority: list[str]
    single_source_metrics: list[str]
    funded_no_valuation: list[str]
    discovery_backlog: int
    # Published figures the serving gate withholds as implausible: wrong numbers, as
    # opposed to the missing ones above. Shape failures are structural (a whole field
    # holding the wrong type), so they are counted per metric rather than listed.
    gate_withheld: list[str] = field(default_factory=list)
    gate_shape_withheld: dict[str, int] = field(default_factory=dict)
    gate_ran: bool = False         # off: no gate section, so no false "0 withheld"
    duplicate_aliases: int = 0
    identity_review: list[str] = field(default_factory=list)

    @property
    def critical_count(self) -> int:
        return (len(self.top50_no_metrics) + len(self.unprofiled_high_priority)
                + len(self.funded_no_valuation) + len(self.gate_withheld))

    @property
    def warning_count(self) -> int:
        return (
            len(self.top50_missing_valuation)
            + len(self.top50_missing_arr)
            + len(self.single_source_metrics)
            + len(self.identity_review)
        )


def _metric_number(company, metric: str) -> float:
    rv = company.metrics.get(metric)
    return float(rv.value) if rv and not metric_held(company, metric) and isinstance(rv.value, (int, float)) else 0.0


def _ranked_companies():
    issuers = canonical_ranking(store.read_all_companies(), load_issuer_aliases(), store.read_index_aliases())
    return sorted(
        (c for c in issuers if eligible(c)),
        key=lambda c: (-_metric_number(c, "valuation"), -_metric_number(c, "arr"), c.name),
    )


def _claim_source_count(company_id: str, metric: str) -> int:
    sources = set()
    for claim in store.read_claims(company_id):
        if claim.metric == metric and claim.source.type.value != "derived":
            sources.add((claim.source.name, claim.source.url, claim.source.published_at))
    return len(sources)


# Tier-1 outlets whose single report of a funding figure is reliable on its own —
# a lone story here is not a corroboration gap (same spirit as a lone filing).
TRUSTED_OUTLETS = (
    "bloomberg", "reuters", "cnbc", "wsj", "wall street journal", "techcrunch",
    "the information", "forbes", "fortune", "axios", "financial times",
    "business insider", "crunchbase", "new york times",
)


def _is_trusted_outlet(name: str) -> bool:
    n = (name or "").lower()
    return any(o in n for o in TRUSTED_OUTLETS)


def _under_corroborated(company_id: str, metric: str) -> bool:
    """A metric with <2 distinct public sources — UNLESS its lone source is
    authoritative: a filing (EDGAR), or a single tier-1 outlet (Bloomberg/Reuters/
    TechCrunch/…), which doesn't need a second source to be credible."""
    distinct, types = set(), set()
    for claim in store.read_claims(company_id):
        if claim.metric == metric and claim.source.type.value != "derived":
            distinct.add((claim.source.name, claim.source.url))
            types.add(claim.source.type.value)
    if len(distinct) >= 2:
        return False
    if "filing" in types:
        return False
    lone_name = next(iter(distinct))[0] if distinct else ""
    return not _is_trusted_outlet(lone_name)


def build_snapshot(top_n: int = 50) -> QualitySnapshot:
    raw = store.read_all_companies()
    aliases = load_issuer_aliases()
    previous = store.read_index_aliases()
    redirects = canonical_alias_map(raw, aliases, previous)
    companies = sorted(
        (c for c in raw if c.id not in redirects and eligible(c)),
        key=lambda c: (-_metric_number(c, "valuation"), -_metric_number(c, "arr"), c.name),
    )
    review = ambiguous_names(raw, aliases, previous)
    review += [f"{c.name}: malformed/non-dedicated issuer website quarantined from collection and links."
               for c in companies if c.website and source_domain(c.website) is None]
    for c in raw:
        if c.id in redirects:
            continue
        if record := lifecycle_info(c):
            review.append(f"{c.name}: lifecycle {record['state']} — {record['finding']}")
        if eligible(c):
            for signal in review_signals(c, store.read_claims(c.id)):
                review.append(f"{c.name}: possible completed lifecycle event, verify issuer and closing "
                              f"({signal['source_date']}, claim {signal['claim_id']}, {signal['source_url']})")
    discovered = config_dir() / "discovered.yaml"
    if discovered.exists():
        import yaml
        pending = (yaml.safe_load(discovered.read_text()) or {}).get("identity_review", {})
        for key, row in sorted(pending.items()):
            review.append(f"Deferred discovery: {key} — candidates {', '.join(row['candidates'])}")
    top = companies[:top_n]
    profiled_ids = {c.id for c in companies}
    watchlist = [c for c in load_watchlist() if c["id"] not in aliases
                 and c["id"] not in redirects]

    top50_missing_valuation = [c.name for c in top if "valuation" not in c.metrics or metric_held(c, "valuation")]
    # Only flag missing ARR where ARR is the expected, usually-disclosed headline
    # metric — not for frontier/infra/robotics/defense where it's rarely public.
    top50_missing_arr = [
        c.name for c in top
        if "arr" not in c.metrics and (c.category or "") in ARR_EXPECTED_CATEGORIES
    ]
    top50_no_metrics = [c.name for c in top if not c.metrics]
    # Critical = an unprofiled CURATED commitment. Auto-discovered candidates are a
    # funnel state, not a defect — counting them as critical made the report scream
    # "231 critical" the moment discovery broadened, which misreads as data errors.
    unprofiled_high_priority = [
        meta["name"]
        for meta in watchlist
        if meta["id"] not in profiled_ids
        and meta.get("category") in HIGH_PRIORITY_CATEGORIES
        and not meta.get("discovered")
    ]
    discovery_backlog = sum(
        1 for meta in watchlist
        if meta["id"] not in profiled_ids and meta.get("discovered")
    )

    single_source_metrics = []
    for c in top:
        for metric in CORE_METRICS:
            if metric in c.metrics and _under_corroborated(c.id, metric):
                single_source_metrics.append(f"{c.name}: {metric}")

    # ALL profiles, not top-N: the failure this catches is precisely a big company
    # ranked too LOW because its valuation is missing.
    funded_no_valuation = [
        c.name for c in companies
        if ("valuation" not in c.metrics or metric_held(c, "valuation"))
        and (_metric_number(c, "total_funding") >= FUNDING_VALUATION_FLOOR
             or _metric_number(c, "round_amount") >= ROUND_VALUATION_FLOOR)
    ]

    gate_ran = gate.enabled()
    gate_withheld: list[str] = []
    gate_shape_withheld: dict[str, int] = {}
    if gate_ran:
        for c in companies:
            for m, v in gate.guarded(c, store.read_claims).items():
                if v.action != gate.WITHHOLD:
                    continue
                if v.rule == "shape":
                    gate_shape_withheld[m] = gate_shape_withheld.get(m, 0) + 1
                else:
                    # Number-free reason: this report is published as quality.html.
                    gate_withheld.append(f"{c.name}: {m} ({v.rule}): {v.reason}")

    return QualitySnapshot(
        gate_withheld=gate_withheld,
        gate_shape_withheld=gate_shape_withheld,
        gate_ran=gate_ran,
        duplicate_aliases=len(redirects),
        identity_review=review,
        generated_at=date.today(),
        total_profiles=len(companies),
        watchlist_size=len(watchlist),
        top50_size=len(top),
        profiles_with_metrics=sum(bool(c.metrics) for c in companies),
        top50_missing_valuation=top50_missing_valuation,
        top50_missing_arr=top50_missing_arr,
        top50_no_metrics=top50_no_metrics,
        unprofiled_high_priority=unprofiled_high_priority,
        single_source_metrics=single_source_metrics,
        funded_no_valuation=funded_no_valuation,
        discovery_backlog=discovery_backlog,
    )


def _section(title: str, items: list[str], empty: str = "None.") -> list[str]:
    lines = [f"## {title}", ""]
    if items:
        lines.extend(f"- {item}" for item in items)
    else:
        lines.append(empty)
    lines.append("")
    return lines


def _shape_summary(snapshot: QualitySnapshot) -> str:
    """'latest_round: 354, notable_customers: 28', or 'none'."""
    return ", ".join(f"{m}: {n}" for m, n in sorted(snapshot.gate_shape_withheld.items())) or "none"


def render_markdown(snapshot: QualitySnapshot) -> str:
    lines = [
        f"# OpenPitch Data Quality Report - {snapshot.generated_at.isoformat()}",
        "",
        "## Summary",
        "",
        f"- Profiles generated (canonical private issuers): {snapshot.total_profiles}",
        f"- Historical alias profiles excluded from totals: {snapshot.duplicate_aliases}",
        f"- Watchlist candidates: {snapshot.watchlist_size}",
        f"- Top-50 cards: {snapshot.top50_size}",
        f"- Profiles with at least one metric: {snapshot.profiles_with_metrics}",
        f"- Critical issues: {snapshot.critical_count}",
        f"- Warnings: {snapshot.warning_count}",
        f"- Discovery backlog (auto-discovered, awaiting first pipeline run): {snapshot.discovery_backlog}",
        "",
    ]
    lines += _section("Top-50 Companies With No Metrics", snapshot.top50_no_metrics)
    lines += _section("Top-50 Missing Valuation", snapshot.top50_missing_valuation)
    lines += _section("Top-50 Missing ARR / Revenue", snapshot.top50_missing_arr)
    lines += _section("Curated High-Priority Watchlist Companies Not Profiled (critical)",
                      snapshot.unprofiled_high_priority)
    lines += _section("Funded But No Valuation (critical — ingestion gap)", snapshot.funded_no_valuation)
    if snapshot.gate_ran:
        lines += _section("Implausible Figures Withheld From Display (critical — wrong numbers)",
                          snapshot.gate_withheld)
        lines += [f"Malformed values withheld by the shape rule: {_shape_summary(snapshot)}.", ""]
    lines += _section("Unresolved Company Identity Matches (review, not merged)", snapshot.identity_review)
    lines += _section("Single-Source Core Metrics", snapshot.single_source_metrics)
    lines += [
        "## Review Rule",
        "",
        "Do not treat the dashboard as launch-ready while critical issues remain. "
        "Warnings may be acceptable for early demos if the affected cards show provenance and confidence.",
        "",
    ]
    return "\n".join(lines)


def render_html(snapshot: QualitySnapshot) -> str:
    def list_html(items: list[str]) -> str:
        if not items:
            return "<p>None.</p>"
        return "<ul>" + "".join(f"<li>{escape(item)}</li>" for item in items) + "</ul>"

    # Empty when the gate is off, so the page matches the pre-gate output exactly.
    gate_html = (
        f"\n  <h2>Implausible Figures Withheld From Display (critical)</h2>{list_html(snapshot.gate_withheld)}"
        f'\n  <p class="sub">Malformed values withheld by the shape rule: {escape(_shape_summary(snapshot))}.</p>'
        if snapshot.gate_ran else "")

    return f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <link rel="icon" href="data:image/svg+xml,%3Csvg%20width%3D%22400%22%20height%3D%22400%22%20viewBox%3D%220%200%20400%20400%22%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20role%3D%22img%22%20aria-label%3D%22OpenPitch%20icon%22%3E%3Crect%20width%3D%22400%22%20height%3D%22400%22%20rx%3D%2292%22%20fill%3D%22%2315130F%22%2F%3E%3Cpath%20transform%3D%22translate%2869.13%2C302.08%29%20scale%280.14583%2C-0.14583%29%22%20d%3D%22M729.52001953125%201420Q881.1199340820312%201420%201005.6598815917969%201367.239990234375Q1130.1998291015625%201314.47998046875%201220.3598022460938%201218.4999694824219Q1310.519775390625%201122.5199584960938%201359.259765625%20991.5799560546875Q1407.999755859375%20860.6399536132812%201407.999755859375%20704.719970703125Q1407.999755859375%20541.719970703125%201359.2197570800781%20408.0999755859375Q1310.4397583007812%20274.47998046875%201220.759765625%20178.8599853515625Q1131.0797729492188%2083.239990234375%201007.8797912597656%2031.6199951171875Q884.6798095703125%20-20%20736.3998413085938%20-20Q584.3599243164062%20-20%20459.5999755859375%2032.480010986328125Q334.84002685546875%2084.96002197265625%20244.96005249023438%20181.50003051757812Q155.080078125%20278.0400390625%20106.340087890625%20411.0000305175781Q57.60009765625%20543.9600219726562%2057.60009765625%20705.3599853515625Q57.60009765625%20864.8800048828125%20106.94009399414062%20996.260009765625Q156.28009033203125%201127.6400146484375%20246.52008056640625%201222.2000122070312Q336.76007080078125%201316.760009765625%20459.62005615234375%201368.3800048828125Q582.4800415039062%201420%20729.52001953125%201420ZM1138.16064453125%20502.720703125Q1138.16064453125%20646.440673828125%201113.7406311035156%20778.860595703125Q1089.3206176757812%20911.280517578125%201045.4405822753906%201023.4004211425781Q1001.560546875%201135.5203247070312%20941.7204895019531%201219.0202331542969Q881.8804321289062%201302.5201416015625%20811.2603454589844%201348.7400817871094Q740.6402587890625%201394.9600219726562%20662.64013671875%201394.9600219726562Q562.8798828125%201394.9600219726562%20487.09967041015625%201338.9599304199219Q411.3194580078125%201282.9598388671875%20368.9393310546875%201174.4396667480469Q326.5592041015625%201065.9194946289062%20326.5592041015625%20908.479248046875Q326.5592041015625%20762.519287109375%20350.9192199707031%20628.1993713378906Q375.27923583984375%20493.87945556640625%20419.43927001953125%20380.5795593261719Q463.59930419921875%20267.2796630859375%20523.099365234375%20182.93975830078125Q582.5994262695312%2098.599853515625%20653.9395141601562%2051.819915771484375Q725.2796020507812%205.03997802734375%20803.2797241210938%205.03997802734375Q905.3999633789062%205.03997802734375%20980.7401733398438%2060.2000732421875Q1056.0803833007812%20115.36016845703125%201097.1205139160156%20226.06033325195312Q1138.16064453125%20336.760498046875%201138.16064453125%20502.720703125Z%22%20fill%3D%22%23F6F1E7%22%2F%3E%3Ccircle%20cx%3D%22302.47%22%20cy%3D%22282.08%22%20r%3D%2220%22%20fill%3D%22%232F6BFF%22%2F%3E%3C%2Fsvg%3E">
  <title>OpenPitch Data Quality</title>
  <style>
    body{{margin:0;background:#0f1320;color:#e8ecf5;font:15px/1.5 -apple-system,Segoe UI,Roboto,sans-serif}}
    a{{color:#7fd1c1;text-decoration:none}} .wrap{{max-width:960px;margin:0 auto;padding:32px 20px}}
    h1{{font-size:26px;margin:0 0 4px}} h2{{font-size:18px;margin-top:28px}}
    .sub{{color:#9aa3b8;margin:0 0 22px}} .stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}}
    .stat{{background:#171c2e;border:1px solid #232a40;border-radius:8px;padding:12px}}
    .n{{font-size:24px;font-weight:700}} .k{{color:#9aa3b8;font-size:12px;text-transform:uppercase}}
    li{{margin:5px 0}} .warn{{color:#e3b341}}
  </style>
</head>
<body><div class="wrap">
  <a href="index.html">Back to dashboard</a>
  <h1>OpenPitch Data Quality</h1>
  <p class="sub">Generated {snapshot.generated_at.isoformat()}</p>
  <div class="stats">
    <div class="stat"><div class="n">{snapshot.total_profiles}</div><div class="k">Profiles</div></div>
    <div class="stat"><div class="n">{snapshot.top50_size}</div><div class="k">Top-50 Cards</div></div>
    <div class="stat"><div class="n">{snapshot.critical_count}</div><div class="k">Critical Issues</div></div>
    <div class="stat"><div class="n">{snapshot.warning_count}</div><div class="k">Warnings</div></div>
    <div class="stat"><div class="n">{snapshot.discovery_backlog}</div><div class="k">Discovery Backlog</div></div>
  </div>
  <h2>Top-50 Companies With No Metrics</h2>{list_html(snapshot.top50_no_metrics)}
  <h2>Top-50 Missing Valuation</h2>{list_html(snapshot.top50_missing_valuation)}
  <h2>Top-50 Missing ARR / Revenue</h2>{list_html(snapshot.top50_missing_arr)}
  <h2>Curated High-Priority Watchlist Companies Not Profiled</h2>{list_html(snapshot.unprofiled_high_priority)}
  <h2>Funded But No Valuation (critical)</h2>{list_html(snapshot.funded_no_valuation)}{gate_html}
  <p class="sub">Historical alias profiles excluded from totals: {snapshot.duplicate_aliases}</p>
  <h2>Unresolved Company Identity Matches (review, not merged)</h2>{list_html(snapshot.identity_review)}
  <h2>Single-Source Core Metrics</h2>{list_html(snapshot.single_source_metrics)}
</div></body></html>"""


def write_report() -> QualitySnapshot:
    snapshot = build_snapshot()
    out = data_dir() / "quality" / "report.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_markdown(snapshot))
    return snapshot
