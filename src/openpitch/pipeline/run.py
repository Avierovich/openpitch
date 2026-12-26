"""Pipeline orchestrator / CLI (FRD §7, §11).

Commands:
    openpitch seed             # build data/ from committed seed claims (offline, no key)
    openpitch run [--offline]  # live daily pass (collect→…→publish); needs LLM key + network
    openpitch build-dashboard  # render static company cards from committed data
    openpitch quality-report   # write data/quality/report.md

Each stage is fail-isolated: one company failing is logged, not fatal.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

import typer

from .. import store
from ..lifecycle import eligible
from ..company_identity import canonical_alias_map, resolve_alias
from ..claim_validation import rejection_reason
from ..config import load_issuer_aliases, load_metrics, load_public_listings, metric_keys
from ..models import Claim, Company, PublicListing, Source, SourceType, Speaker, SpeakerRole
from ..paths import data_dir
from ..reconcile.confidence import base_confidence
from ..reconcile.derive import derive_claims
from ..reconcile.engine import reconcile
from .history_repair import eligible_history_baseline
from .publish import publish_company, write_digest_for
from .score import select_universe

app = typer.Typer(add_completion=False, help="OpenPitch pipeline.")


# ── seed loading (offline, hand-authored, sourced) ───────────────────────────


def _claim_from_seed(rec: dict, now: datetime) -> Claim:
    src = rec["source"]
    source = Source(
        type=SourceType(src["type"]), name=src["name"], url=src.get("url"),
        locator=src.get("locator"),
        published_at=date.fromisoformat(src["published_at"]) if src.get("published_at") else None,
    )
    speaker = Speaker(role=SpeakerRole(rec.get("speaker_role", "unknown")))
    cid = "clm_" + hashlib.sha256(
        f"{rec['company_id']}|{rec['metric']}|{rec['value']}|{source.name}".encode()
    ).hexdigest()[:10]
    claim = Claim(
        id=cid, company_id=rec["company_id"], metric=rec["metric"], value=rec["value"],
        unit=rec.get("unit"), raw_text=rec.get("raw_text", ""),
        qualifiers=rec.get("qualifiers", []), speaker=speaker, source=source,
        extracted_at=now, extractor_model="seed", base_confidence=0.0,
    )
    claim.base_confidence = round(base_confidence(claim), 4)
    return claim


def _load_seed(now: datetime) -> dict[str, tuple[dict, list[Claim]]]:
    path = data_dir() / "seed" / "claims.json"
    if not path.exists():
        return {}
    payload = json.loads(path.read_text())
    groups: dict[str, tuple[dict, list[Claim]]] = {}
    for entry in payload.get("companies", []):
        from ..config import apply_taxonomy
        meta = {k: entry[k] for k in ("id", "name") if k in entry}
        meta.update({"category": entry.get("category"), "domain": entry.get("domain"),
                     "aliases": entry.get("aliases", []), "segment": entry.get("segment", "global")})
        meta = apply_taxonomy(meta)
        claims = [_claim_from_seed({**c, "company_id": entry["id"]}, now) for c in entry.get("claims", [])]
        groups[entry["id"]] = (meta, claims)
    return groups


# ── shared assembly ──────────────────────────────────────────────────────────


def _reconcile_company(meta: dict, claims: list[Claim], *, now: datetime, as_of: date, read_previous: bool = True) -> tuple[Company, list[Claim]]:
    defs = load_metrics()
    # Preserve original source receipts, including rejected historical claims.
    # Revalidate at every run, including cached and previously committed receipts.
    active = []
    rejected = Counter()
    for c in claims:
        if rejection_reason(c) is None:
            active.append(c)
        else:
            rejected[c.metric] += 1
    derived = derive_claims(active, now=now, as_of=as_of)
    all_claims = claims + derived
    by_metric: dict[str, list[Claim]] = defaultdict(list)
    for c in active + [c for c in derived if rejection_reason(c) is None]:
        by_metric[c.metric].append(c)

    # Plausibility floor for valuation claims. Post-money >= the round raised is an
    # identity; vs cumulative funding it is not (down rounds exist), so only drop
    # below a deep-distress fraction of total raised. Kills scraped junk like a lone
    # "$5.6M Valuation" next to $250M raised — which would otherwise headline.
    # ponytail: 0.25 is a heuristic floor; make it config if a real sub-25% distress
    # case ever shows up in the universe.
    def _vals(metric):
        return [float(c.value) for c in by_metric.get(metric, [])
                if isinstance(c.value, (int, float))]

    floors = [*_vals("round_amount"), *(0.25 * v for v in _vals("total_funding"))]
    if floors and by_metric.get("valuation"):
        floor = max(floors)
        by_metric["valuation"] = [c for c in by_metric["valuation"]
                                  if not (isinstance(c.value, (int, float)) and float(c.value) < floor)]

    metrics = {}
    for metric, cl in by_metric.items():
        md = defs.get(metric)
        if not md:
            continue
        rv = reconcile(
            metric, cl, as_of=as_of, tau=md.tau, tolerance=md.cluster_tolerance,
            unit=md.unit, previous=eligible_history_baseline(meta["id"], metric, all_claims)
            if read_previous else None,
            history_ref=f"history/{meta['id']}/{metric}.jsonl",
        )
        if rv:
            metrics[metric] = rv

    company = Company(
        id=meta["id"], name=meta["name"], category=meta.get("category"),
        subcategory=meta.get("subcategory"), specialty=meta.get("specialty"),
        summary=meta.get("summary"),
        segment=meta.get("segment"), website=meta.get("domain"),
        aliases=meta.get("aliases", []),
        in_universe=True, metrics=metrics, quarantined_claims=dict(rejected), last_updated=as_of,
    )
    return company, all_claims


def _gap_fill(meta: dict, company_stub: Company, claims: list[Claim], *, metric: str,
              llm, keys: list[str], cache: dict, now: datetime, diagnostics: dict | None = None) -> list[Claim]:
    """Targeted article-body hunt for one missing headline metric (see sources/article.py).

    Cache-checked BEFORE fetching bodies, so repeat runs skip both the article GETs and
    the LLM call. Metric-parameterized: adding an ARR hunt later is one trigger line.
    """
    from . import extract_cache
    from .extract import extract_claims_batch
    from .sources import article
    from .recovery_pilot import OFFICIAL_TERMS
    if metric in OFFICIAL_TERMS:
        from .official_recovery import recover
        from ..company_identity import source_domain
        from ..config import load_issuer_domains
        # Newly discovered syntactically valid domains are not yet verified
        # issuer identities. Curated watchlist or explicitly reviewed mapping only.
        domain = source_domain(company_stub.website)
        if meta.get("discovered") and load_issuer_domains().get(domain) != company_stub.id:
            return []
        have = {c.id for c in claims}
        return [c for c in recover(company_stub, metric, as_of=now.date(), known_claims=claims, stats=diagnostics) if c.id not in have]

    terms = {"valuation": article.VALUATION_TERMS, "arr": article.ARR_TERMS,
             "total_funding": article.TOTAL_FUNDING_TERMS,
             "latest_round": article.ROUND_TERMS, "round_amount": article.ROUND_TERMS}[metric]
    cands = article.fetch_candidates(company_stub, terms=terms)
    reused, to_fetch = extract_cache.split(cands, meta["id"], cache)
    filled = article.fetch_bodies(to_fetch)
    new = (extract_claims_batch(filled, company_stub, llm=llm, metric_keys=keys,
                                now=now, per_item_chars=article.BODY_CAP, include_rejected=True) if filled else [])
    extract_cache.record(cache, meta["id"], filled, new)
    have = {c.id for c in claims}
    return [c for c in reused + new if c.id not in have]


def _gap_target(company: Company, claims: list[Claim], *, as_of: date, gap_state: dict | None = None) -> str | None:
    """One search per eligible company; withheld values count as missing."""
    from .. import serving_gate as gate
    from .quality import ARR_EXPECTED_CATEGORIES
    from .gap_queue import eligible as gap_eligible

    verdicts = gate.assess(company, claims)
    usable = {m for m in company.metrics if not (m in verdicts and verdicts[m].action == gate.WITHHOLD)}
    if ("valuation" not in usable and usable & {"total_funding", "round_amount"}
            and gap_eligible(gap_state or {}, company.id, "valuation", as_of)):
        return "valuation"
    # No indiscriminate enrichment of the discovery backlog. Rotate among
    # gaps so an undisclosed cumulative total cannot starve other metrics.
    if "valuation" not in usable:
        return None
    from ..company_identity import source_domain
    from .claim_audit import FAMILIES
    if source_domain(company.website):
        families = {f for f, members in FAMILIES.items() if usable & members}
        missing_independent = [metric for family, metric in (
            ("people", "headcount"), ("traction", "subscribers"), ("operating_economics", "revenue_growth"))
            if family not in families and gap_eligible(gap_state or {}, company.id, metric, as_of)]
        if len(families) < 3 and missing_independent:
            return missing_independent[as_of.toordinal() % len(missing_independent)]
    eligible = ["total_funding", "round_amount", "latest_round"]
    if company.category in ARR_EXPECTED_CATEGORIES:
        eligible.append("arr")
    missing = [m for m in eligible if m not in usable and gap_eligible(gap_state or {}, company.id, m, as_of)]
    return missing[as_of.toordinal() % len(missing)] if missing else None


def _finalize(pairs: list[tuple[Company, list[Claim]]], *, now: datetime, as_of: date) -> int:
    """Score the universe, publish each company, write universe + digest.

    Scoring is GLOBAL: rank over the union of all committed companies plus this
    run's, so incremental runs (e.g. `run --companies 2`) produce one consistent
    ranking instead of duplicate ranks per batch.
    """
    all_by_id = {c.id: c for c in store.read_all_companies()}
    listings = load_public_listings()
    for cid, listing in listings.items():
        if cid in all_by_id:
            all_by_id[cid].listing = PublicListing.model_validate(listing)
    # Older seed claims must not overwrite a graduated company's archived profile.
    pairs = [(c, claims) for c, claims in pairs
             if eligible(c) and (c.id not in all_by_id or eligible(all_by_id[c.id]))]
    for company, _ in pairs:
        if company.id in listings:
            company.listing = PublicListing.model_validate(listings[company.id])
    new_by_id = {c.id: c for c, _ in pairs}
    all_by_id.update(new_by_id)  # this run's freshly-reconciled objects win
    everyone = list(all_by_id.values())

    prev = store.read_universe() or {}
    previous_aliases = store.read_index_aliases()
    universe = select_universe(everyone, prev_ids=prev.get("selected"), previous_aliases=previous_aliases)  # mutates rank/score
    store.write_universe(universe)
    store.write_index(list(all_by_id.keys()), canonical_alias_map(everyone, load_issuer_aliases(), previous_aliases))

    # Persist refreshed rank/score for companies NOT in this run (run companies
    # are written by publish_company below, which also emits events).
    for cid, c in all_by_id.items():
        if cid not in new_by_id:
            store.write_company(c)

    all_events = []
    for company, claims in pairs:
        try:
            all_events.extend(publish_company(company, claims, now=now))
        except Exception as exc:  # noqa: BLE001 — fail-isolate per company
            typer.echo(f"  ! {company.id}: publish failed: {exc}")
    write_digest_for(as_of.isoformat(), all_events)
    return len(all_events)


# ── commands ─────────────────────────────────────────────────────────────────


@app.command()
def seed() -> None:
    """Build the data/ database from committed seed claims (offline, no key)."""
    # Deterministic timestamp so re-running on the same day is idempotent
    # (clean git diffs — the data/ tree is the database).
    as_of = date.today()
    now = datetime.combine(as_of, datetime.min.time())
    groups = _load_seed(now)
    if not groups:
        typer.echo("No seed found at data/seed/claims.json")
        raise typer.Exit(1)
    pairs = [_reconcile_company(meta, claims, now=now, as_of=as_of) for meta, claims in groups.values()]
    n_events = _finalize(pairs, now=now, as_of=as_of)
    typer.echo(f"Seeded {len(pairs)} companies; {n_events} events; wrote data/.")


@app.command()
def run(
    offline: bool = typer.Option(False, help="Skip network sources; use seed only."),
    companies: int = typer.Option(0, help="Limit to the first N watchlist companies (0 = all)."),
    ids: str = typer.Option("", help="Comma-separated company ids to run instead of the full watchlist."),
    transcriptions: int = typer.Option(3, help="Maximum podcast audio transcriptions per company."),
    max_source_items: int = typer.Option(15, help="Maximum source items to extract per company."),
    skip_podcasts: bool = typer.Option(False, help="Skip podcast RSS sources for broad/fast runs."),
    extract_sleep: float = typer.Option(0.0, help="Seconds to sleep after each extraction batch."),
    no_cache: bool = typer.Option(False, "--no-cache", help="Re-extract every item, ignoring the extraction cache."),
    gap_fill: bool = typer.Option(True, "--gap-fill/--no-gap-fill",
                                  help="Bounded second-pass article hunt for missing or withheld headline metrics."),
    max_gap_fills: int = typer.Option(12, min=0, help="Maximum targeted searches per run."),
    max_runtime_minutes: int = typer.Option(
        0, help="Stop collecting after N minutes and publish what finished (0 = no limit)."),
) -> None:
    """Live daily pass: collect → transcribe → extract → derive → reconcile → publish."""
    if offline:
        return seed()
    now = datetime.now()
    as_of = now.date()
    from ..config import load_watchlist
    from . import extract_cache, gap_queue
    from .extract import extract_claims_batch
    from .llm import get_provider
    from .sources import ADAPTERS
    from .transcribe import transcribe
    from .runtime import OperationTimeout, bounded_call

    def _chunks(seq, n):
        for i in range(0, len(seq), n):
            yield seq[i : i + n]

    def _interleave_by_type(items):
        # ponytail: round-robin across source types so one flood (e.g. 100 EDGAR
        # items for a private co) can't eat the whole max_source_items budget and
        # starve the high-yield news/web items. Preserves per-type order.
        from collections import OrderedDict
        buckets: dict = OrderedDict()
        for it in items:
            buckets.setdefault(it.source_type, []).append(it)
        out, queues = [], list(buckets.values())
        while queues:
            queues = [q for q in queues if q]
            for q in queues:
                out.append(q.pop(0))
        return out

    llm = get_provider()
    keys = metric_keys()
    watchlist = load_watchlist()
    redirects = {**store.issuer_redirects(), **load_issuer_aliases()}
    available = {meta["id"] for meta in watchlist}
    # Skip historical aliases for ALL run modes, including explicit --ids; if a
    # reviewed target isn't in the watchlist, do not silently drop the only record.
    watchlist = [meta for meta in watchlist
                 if resolve_alias(meta["id"], redirects) == meta["id"]
                 or resolve_alias(meta["id"], redirects) not in available]
    if ids.strip():
        wanted = set()
        for cid in (x.strip() for x in ids.split(",") if x.strip()):
            canonical = resolve_alias(cid, redirects)
            wanted.add(canonical if canonical in available else cid)
        watchlist = [meta for meta in watchlist if meta["id"] in wanted]
    if companies > 0:
        watchlist = watchlist[:companies]
    if max_runtime_minutes > 0 and not ids.strip():
        from .refresh_queue import refresh_order
        profiles = {c.id: c for c in store.read_all_companies()}
        watchlist = refresh_order(watchlist, as_of=as_of, load_company=profiles.get)
    cache = {} if no_cache else extract_cache.load()
    cached_total = 0
    pairs: list[tuple[Company, list[Claim]]] = []
    processed = 0
    extract_failures = 0
    gap_attempts = 0
    timeouts = 0
    attempted = []
    gap_state = gap_queue.load() if gap_fill else {}
    # A hosted runner kills a too-long job, and this loop only persists anything in
    # _finalize() at the very end — so an over-budget run used to throw away hours of
    # work and publish NOTHING (the daily job did exactly that for 37 days straight).
    # Stop collecting at the budget and publish what finished; the next run resumes
    # cheaply because extracted items are cached.
    deadline = time.monotonic() + max_runtime_minutes * 60 if max_runtime_minutes > 0 else None
    for meta in watchlist:
        if deadline and time.monotonic() > deadline:
            typer.echo(f"! runtime budget ({max_runtime_minutes}m) reached — publishing "
                       f"{len(pairs)} of {len(watchlist)} companies; the rest refresh next run.")
            break
        # A slow issuer cannot consume the remaining global budget.
        company_deadline = min(deadline, time.monotonic() + 180) if deadline else None
        attempted.append(meta["id"])
        timed_out = False
        typer.echo(f"· {meta['id']}")
        company_stub = Company(id=meta["id"], name=meta["name"], last_updated=as_of,
                               aliases=meta.get("aliases", []), website=meta.get("domain"),
                               category=meta.get("category"), summary=meta.get("summary"))
        items = []
        for adapter in ADAPTERS:
            if skip_podcasts and adapter.__name__.endswith("podcast_rss"):
                continue
            try:
                items.extend(bounded_call(company_deadline, 30, adapter.fetch, company_stub))
            except OperationTimeout as exc:
                timed_out = True
                timeouts += 1
                typer.echo(f"  ! {meta['id']}/{adapter.__name__}: {exc}")
                if time.monotonic() >= company_deadline:
                    break
            except Exception as exc:  # noqa: BLE001
                typer.echo(f"  ! {meta['id']}/{adapter.__name__}: {exc}")
        # Bound audio transcriptions per company (others fall back to show-notes text).
        transcribe_budget = max(0, transcriptions)
        text_items: list = []
        for it in items:
            if it.needs_transcription and it.audio_url and transcribe_budget > 0:
                try:
                    it = bounded_call(company_deadline, 45, transcribe, it)
                except OperationTimeout as exc:
                    timed_out = True
                    timeouts += 1
                    typer.echo(f"  ! {meta['id']}/transcription: {exc}")
                transcribe_budget -= 1
            if it.text:
                text_items.append(it)
        if max_source_items > 0:
            text_items = _interleave_by_type(text_items)[:max_source_items]
        # Reuse cached claims for unchanged source items; only extract the rest (quota saver).
        reused, to_extract = extract_cache.split(text_items, meta["id"], cache)
        cached_total += len(text_items) - len(to_extract)
        new_claims: list[Claim] = []
        # Batch many source items per LLM call (free-tier-quota lever, FRD §7).
        failed = False
        for chunk in _chunks(to_extract, 15):
            try:
                extracted = bounded_call(company_deadline, 75, extract_claims_batch, chunk, company_stub,
                                         llm=llm, metric_keys=keys, now=now, include_rejected=True)
                new_claims.extend(extracted)
                # Never mark a failed batch as processed with zero claims.
                extract_cache.record(cache, meta["id"], chunk, extracted)
            except OperationTimeout as exc:
                timed_out = failed = True
                timeouts += 1
                extract_failures += 1
                typer.echo(f"  ! extract {meta['id']}: {exc}")
                break
            except Exception as exc:  # noqa: BLE001
                failed = True
                extract_failures += 1
                typer.echo(f"  ! extract {meta['id']}: {str(exc)[:120]}")
            if extract_sleep > 0:
                try:
                    bounded_call(company_deadline, extract_sleep + 1, time.sleep, extract_sleep)
                except OperationTimeout:
                    timed_out = failed = True
                    timeouts += 1
                    break
        claims = reused + new_claims
        # Merge previously-stored claims so coverage never regresses when a source
        # ages out of its feed window (publish overwrites claims/<id>.json with this
        # run's set). Claim ids are content-stable, so dupes collapse; freshness is
        # handled by confidence decay, not by dropping old evidence.
        have = {c.id for c in claims}
        claims += [c for c in store.read_claims(meta["id"])
                   if c.id not in have and c.source.type.value != "derived"]
        if not claims:
            continue
        company, all_claims = _reconcile_company(meta, claims, now=now, as_of=as_of)
        if gap_fill and not timed_out and gap_attempts < max_gap_fills and (not company_deadline or time.monotonic() < company_deadline):
            target = None
            try:
                target = _gap_target(company, all_claims, as_of=as_of, gap_state=gap_state)
                if target:
                    gap_attempts += 1
                    diagnostics = {}
                    extra = bounded_call(company_deadline, 60, _gap_fill, meta, company_stub, claims, metric=target,
                                         llm=llm, keys=keys, cache=cache, now=now, diagnostics=diagnostics)
                    if extra:
                        claims += extra
                        company, all_claims = _reconcile_company(meta, claims, now=now, as_of=as_of)
                    from .. import serving_gate as gate
                    usable = target in company.metrics and not gate.withheld(gate.assess(company, all_claims), target)
                    gap_queue.record(gap_state, company.id, target, as_of,
                                     "verified" if usable else "no_verified_evidence", diagnostics=diagnostics)
                    gap_queue.save(gap_state)
            except OperationTimeout as exc:
                timeouts += 1
                if target:
                    gap_queue.record(gap_state, company.id, target, as_of, "attempt_failed")
                    gap_queue.save(gap_state)
                typer.echo(f"  ! gap-fill {meta['id']}/{target}: {exc}")
            except Exception as exc:  # noqa: BLE001 — gap-fill is best-effort
                if target:
                    gap_queue.record(gap_state, company.id, target, as_of, "attempt_failed")
                    try:
                        gap_queue.save(gap_state)
                    except OSError:
                        pass
                typer.echo(f"  ! gap-fill {meta['id']}/{target}: {str(exc)[:120]}")
        # Reusing historical claims after an empty/failed source pass is not
        # evidence of freshness. Keep previous processing date for such profiles.
        previous = store.read_company(meta["id"])
        if not text_items or failed or timed_out:
            if previous:
                company.last_updated = previous.last_updated
            elif failed or timed_out:
                continue
            else:
                # A profile can be reconstructed from already stored claims.
                # Its provenance date, not today's run, is the freshness ceiling.
                company.last_updated = max(cl.extracted_at.date() for cl in claims)
        else:
            processed += 1
        pairs.append((company, all_claims))
    if not no_cache:
        extract_cache.save(cache)
    n_events = _finalize(pairs, now=now, as_of=as_of)
    # Separate data collection from rendering/seed/recompute timestamps.
    # Failed/empty live attempts never upgrade the last verified nonempty pass.
    status_path = data_dir() / "refresh-status.json"
    status = json.loads(status_path.read_text()) if status_path.exists() else {}
    if processed:
        status["last_nonempty_source_pass"] = {
            "date": as_of.isoformat(), "profiles_processed": processed}
    status["last_attempt"] = {"date": as_of.isoformat(), "profiles_processed": processed,
                              "extraction_failures": extract_failures,
                              "operation_timeouts": timeouts, "attempted_ids": attempted}
    if max_runtime_minutes > 0 and not ids.strip():
        # Persist scheduling attempts separately from factual freshness.
        cursor = status.get("collection_attempts", {})
        cursor.update({cid: now.isoformat() for cid in attempted})
        status["collection_attempts"] = cursor
    store._write_json(status_path, status)
    typer.echo(f"Run complete: {len(pairs)} companies; {n_events} events; {cached_total} items from cache.")
    if not processed:
        typer.echo("! No profiles completed a nonempty source pass; data freshness not advanced.")


@app.command()
def recompute() -> None:
    """Re-resolve all committed companies from stored claims — re-apply engine logic, no network/LLM."""
    as_of = date.today()
    now = datetime.combine(as_of, datetime.min.time())
    pairs = []
    for c in store.read_all_companies():
        claims = [cl for cl in store.read_claims(c.id) if cl.source.type.value != "derived"]
        if not claims:
            continue
        from ..config import apply_taxonomy
        meta = apply_taxonomy({"id": c.id, "name": c.name, "category": c.category,
                               "subcategory": c.subcategory, "specialty": c.specialty,
                               "summary": c.summary,
                               "segment": c.segment, "domain": c.website, "aliases": c.aliases})
        pairs.append(_reconcile_company(meta, claims, now=now, as_of=as_of))
    n = _finalize(pairs, now=now, as_of=as_of)
    typer.echo(f"Recomputed {len(pairs)} companies from committed claims; {n} events.")


@app.command()
def audit_claims(output: Path | None = typer.Option(None, "--projection-dir",
                                       help="Optional new directory outside source data.")) -> None:
    """Local-only read-only preview of a claim repair; never advances freshness or emits events."""
    from .claim_audit import audit

    typer.echo(json.dumps(audit(output), indent=2, sort_keys=True))


@app.command()
def evaluate_recovery(manifest: Path) -> None:
    """Evaluate reviewed source evidence in memory; no writes or network."""
    from .recovery_pilot import evaluate

    typer.echo(json.dumps(evaluate(manifest), indent=2, sort_keys=True))


@app.command()
def audit_history(output: Path | None = typer.Option(None, "--overlay-dir")) -> None:
    """Inventory suspect historical receipts, with optional separate mask overlay."""
    from .history_repair import inventory

    typer.echo(json.dumps(inventory(output), indent=2, sort_keys=True))


@app.command()
def rehearse_migration(destination: Path, pilot: Path | None = typer.Option(None, "--pilot")) -> None:
    """Reconcile a new copy of data from local receipts; preserve original archive."""
    from .migration_rehearsal import rehearse

    typer.echo(json.dumps(rehearse(destination, pilot), indent=2, sort_keys=True))


@app.command()
def quality_repair(expected_base: str = typer.Option(..., "--expected-base"),
                   pilot: Path = typer.Option(..., "--pilot")) -> None:
    """Validate and stage approved copy-only migration at exact checkout base."""
    from .quality_release import apply

    typer.echo(json.dumps(apply(expected_base, pilot), indent=2, sort_keys=True))


@app.command()
def discover() -> None:
    """Find AI startups (funding news + per-sector knowledge backfill) and add new ones to
    config/discovered.yaml (needs LLM key)."""
    from .discover import backfill, discover as run_discover, merge_discovered
    from .llm import get_provider

    llm = get_provider()
    total, added = 0, 0
    for label, fn in (("news", run_discover), ("backfill", backfill)):
        try:
            found = fn(llm=llm)
        except Exception as exc:
            from .llm import is_provider_unavailable
            if not is_provider_unavailable(exc):
                raise
            typer.echo(f"  ! discover/{label}: provider unavailable")
            continue
        # Save the news pass before the longer backfill, so a deadline
        # cannot discard work from a previous completed stage.
        total += len(found)
        added += merge_discovered(found)
    typer.echo(f"Discovered {total} candidates; {added} new added to config/discovered.yaml")


@app.command()
def classify(all: bool = typer.Option(False, "--all", help="Re-classify everyone, not just new companies.")) -> None:
    """Assign a controlled main category + subcategory + specialty + summary to every
    company (one LLM pass) and write config/taxonomy.yaml. Re-runnable (needs LLM key)."""
    from ..config import load_taxonomy, load_watchlist
    from .classify import classify as run_classify, write_taxonomy
    from .llm import get_provider

    # Classify the union of watchlist + already-profiled companies. "Done" = already
    # has a summary (the newest field), so re-runs fill gaps / new arrivals; --all redoes all.
    load_taxonomy.cache_clear()
    done = set() if all else {cid for cid, t in load_taxonomy().get("companies", {}).items() if t.get("summary")}
    seen, companies = set(), []
    for m in load_watchlist():
        cid = m.get("id")
        if cid and cid not in seen and cid not in done:
            seen.add(cid)
            companies.append({"id": cid, "name": m.get("name", cid),
                              "category": m.get("category"), "domain": m.get("domain")})
    if not companies:
        typer.echo("All companies already classified; nothing to do.")
        return
    classified = run_classify(companies, llm=get_provider(), on_batch=write_taxonomy)
    n = len(classified)
    load_taxonomy.cache_clear()
    typer.echo(f"Classified {n}/{len(companies)} companies; wrote config/taxonomy.yaml")


@app.command()
def build_dashboard() -> None:
    """Render the static dashboard/company cards from committed data (FRD §9)."""
    from .dashboard import build

    out = build()
    typer.echo(f"Dashboard written to {out}")


@app.command()
def quality_report() -> None:
    """Write a data-quality report for launch/dashboard review."""
    from .quality import write_report

    snapshot = write_report()
    typer.echo(
        "Quality report written to "
        f"{data_dir() / 'quality' / 'report.md'} "
        f"({snapshot.critical_count} critical, {snapshot.warning_count} warnings)."
    )


if __name__ == "__main__":
    app()
