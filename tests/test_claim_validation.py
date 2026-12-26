"""Regression tests for the typed claim boundary and quarantine."""
from datetime import date, datetime

from openpitch.claim_validation import rejection_reason
from openpitch.models import Company, SourceType
from openpitch.pipeline.extract import extract_claims
from openpitch.pipeline.llm import MockLLM
from openpitch.pipeline.run import _gap_target, _reconcile_company
from openpitch.pipeline.sources.base import RawItem

NOW = datetime(2026, 12, 26)
COMPANY = Company(id="acme", name="Acme AI", category="enterprise-ai", last_updated=NOW.date())


def claims(*rows):
    item = RawItem(company_id="acme", source_type=SourceType.NEWS,
                   source_name="Reuters", title="Acme", text="Acme",
                   url="https://example.com/acme", published_at=NOW.date()).finalize()
    return extract_claims(item, COMPANY, llm=MockLLM({"claims": list(rows)}),
                          metric_keys=["total_funding", "round_amount", "latest_round",
                                       "notable_customers", "valuation", "arr"],
                          now=NOW, include_rejected=True)


def test_typed_claims_are_reconciled_not_numeric():
    raw = claims(
        {"metric": "latest_round", "round_stage": "Series B", "raw_text": "Acme raised a Series B"},
        {"metric": "notable_customers", "customer_names": ["Apple", "Google"],
         "raw_text": "Acme customers include Apple and Google"},
        {"metric": "latest_round", "value": 50_000_000, "raw_text": "$50M Series B"},
        {"metric": "notable_customers", "value": 4, "raw_text": "4 customers"},
    )
    company, archived = _reconcile_company({"id": "acme", "name": "Acme"}, raw,
                                          now=NOW, as_of=NOW.date(), read_previous=False)
    assert len(archived) == 4
    assert company.metrics["latest_round"].value == "Series B"
    assert company.metrics["notable_customers"].value == {"names": ["Apple", "Google"]}
    assert company.quarantined_claims == {"latest_round": 1, "notable_customers": 1}


def test_funding_scope_and_currency_withhold_but_preserve_receipts():
    raw = claims(
        {"metric": "total_funding", "value": 50_000_000, "raw_text": "raised $50M in a Series B"},
        {"metric": "round_amount", "value": 50_000_000, "raw_text": "raised $50M in a Series B"},
        {"metric": "total_funding", "value": 80_000_000, "raw_text": "total funding of $80M"},
        {"metric": "round_amount", "value": 200_000_000, "unit": "HKD", "raw_text": "raised HK$200M"},
    )
    assert [rejection_reason(c) for c in raw] == ["funding_scope", None, None, "currency_or_unit_unverified"]
    company, archived = _reconcile_company({"id": "acme", "name": "Acme"}, raw,
                                          now=NOW, as_of=NOW.date(), read_previous=False)
    assert len(archived) >= 4
    assert company.metrics["total_funding"].value == 80_000_000
    assert company.metrics["round_amount"].value == 50_000_000


def test_gap_target_uses_verified_fields_and_rotates():
    raw = claims({"metric": "round_amount", "value": 50_000_000, "raw_text": "raised $50M in a Series B"})
    company, archived = _reconcile_company({"id": "acme", "name": "Acme"}, raw,
                                          now=NOW, as_of=NOW.date(), read_previous=False)
    assert _gap_target(company, archived, as_of=NOW.date()) == "valuation"
    raw += claims({"metric": "valuation", "value": 500_000_000, "raw_text": "valued at $500M"})
    company, archived = _reconcile_company({"id": "acme", "name": "Acme", "category": "enterprise-ai"},
                                          raw, now=NOW, as_of=NOW.date(), read_previous=False)
    assert {_gap_target(company, archived, as_of=date(2026, 12, day)) for day in range(1, 10)} == {
        "total_funding", "latest_round", "arr"
    }


def test_batch_typed_extraction():
    from openpitch.pipeline.extract import extract_claims_batch
    item = RawItem(company_id="acme", source_type=SourceType.NEWS, source_name="Reuters",
                   text="Acme completed Series B and clients include Apple",
                   url="https://example.com/acme", published_at=NOW.date()).finalize()
    result = extract_claims_batch([item], COMPANY, llm=MockLLM({"claims": [
        {"item_index": 0, "metric": "latest_round", "round_stage": "Series B",
         "raw_text": "Acme completed Series B"},
        {"item_index": 0, "metric": "notable_customers", "customer_names": ["Apple"],
         "raw_text": "clients include Apple"},
    ]}), metric_keys=["latest_round", "notable_customers"], now=NOW)
    assert [cl.value for cl in result] == ["Series B", {"names": ["Apple"]}]


def test_multi_amount_scope_binding_and_foreign_currency():
    quote = "Acme raised $50M in a Series B; total funding of $80M"
    raw = claims(
        {"metric": "round_amount", "value": 50_000_000, "raw_text": quote},
        {"metric": "round_amount", "value": 80_000_000, "raw_text": quote},
        {"metric": "total_funding", "value": 50_000_000, "raw_text": quote},
        {"metric": "total_funding", "value": 80_000_000, "raw_text": quote},
        {"metric": "round_amount", "value": 90_000_000, "raw_text": "raised €90M"},
        {"metric": "round_amount", "value": 100_000_000, "unit": "USD",
         "raw_text": "raised €90M (approximately $100M) in a Series B"},
    )
    assert [rejection_reason(c) for c in raw] == [
        None, "funding_amount_scope_ambiguous", "funding_amount_scope_ambiguous", None,
        "currency_or_unit_unverified", None,
    ]


def test_funding_ledger_never_sums_unknown_overlaps():
    from openpitch.funding_ledger import build_ledger
    raw = claims(
        {"metric": "round_amount", "value": 50_000_000, "raw_text": "Acme raised $50M in a Series B"},
        {"metric": "round_amount", "value": 80_000_000, "raw_text": "Acme raised $80M in a Series C"},
        {"metric": "round_amount", "value": 200_000_000, "raw_text": "Acme is in talks for $200M in a Series D"},
        {"metric": "round_amount", "value": 500_000_000, "raw_text": "Acme raised $500M in a secondary sale"},
    )
    # Syndicated observation, same amount/stage; different receipt + publication date.
    clone = raw[0].model_copy(update={"id": "clm_clone",
                                      "source": raw[0].source.model_copy(update={"published_at": date(2026, 12, 25)})})
    ledger = build_ledger("acme", [clone, *raw])
    assert ledger.lower_bound_usd == 80_000_000
    assert ledger.model_dump() == build_ledger("acme", [*reversed(raw), clone]).model_dump()
    assert len(ledger.observations) == 4
    duplicate = next(row for row in ledger.observations if row.amount_usd == 50_000_000)
    assert len(duplicate.receipts) == 2
    assert all(row.event_date is None for row in ledger.observations)
    assert [row.scope for row in ledger.observations if row.status == "reported_closed" and row.amount_usd is None] == ["secondary"]


def test_gap_cooldown_and_official_first():
    from openpitch.pipeline import gap_queue
    from openpitch.pipeline.sources.article import official_first
    state = {}
    gap_queue.record(state, "acme", "arr", NOW.date(), "no_verified_evidence")
    assert not gap_queue.eligible(state, "acme", "arr", NOW.date())
    assert gap_queue.eligible(state, "acme", "arr", date(2027, 1, 2))
    company = COMPANY.model_copy(update={"website": "acme.ai"})
    def item(url):
        return RawItem(company_id="acme", source_type=SourceType.NEWS, source_name=url, url=url)
    ordered = official_first([item("https://acme.ai.fake.com"), item("https://news.acme.ai")], company)
    assert ordered[0].url == "https://news.acme.ai"


def test_projection_does_not_write_source_database(tmp_path, monkeypatch):
    from openpitch import store
    from openpitch.pipeline.claim_audit import audit
    data_dir = tmp_path / "source-data"
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(data_dir))
    raw = claims({"metric": "round_amount", "value": 50_000_000, "raw_text": "Acme raised $50M in a Series B"})
    company, receipts = _reconcile_company({"id": "acme", "name": "Acme"}, raw, now=NOW,
                                          as_of=NOW.date(), read_previous=False)
    store.write_company(company)
    store.write_claims(company.id, receipts)
    store.append_history(company.id, "round_amount", company.metrics["round_amount"])
    before = {p: p.read_bytes() for p in data_dir.rglob("*") if p.is_file()}
    destination = tmp_path / "projected-repair"
    report = audit(destination)
    assert report["mode"] == "isolated_projection"
    assert (destination / "manifest.json").exists()
    after = {p: p.read_bytes() for p in data_dir.rglob("*") if p.is_file()}
    assert before == after
    assert "original_receipts_sha256" in (destination / "evidence/acme.json").read_text()


def test_customer_envelope_legacy_reader_and_gate():
    from pydantic import BaseModel
    from openpitch import serving_gate as gate
    from openpitch.pipeline.dashboard import _display_value

    # PyPI v0.1.7's value union: it cannot parse a top-level array.
    class LegacyValue(BaseModel):
        value: float | str | dict | None = None

    raw = claims({"metric": "notable_customers", "customer_names": ["Apple", "Google"],
                  "raw_text": "Acme customers include Apple and Google"})
    company, archived = _reconcile_company({"id": "acme", "name": "Acme"}, raw,
                                          now=NOW, as_of=NOW.date(), read_previous=False)
    rv = company.metrics["notable_customers"]
    envelope = {"names": ["Apple", "Google"]}
    assert LegacyValue.model_validate_json(rv.model_dump_json()).value == envelope
    assert LegacyValue.model_validate_json(raw[0].model_dump_json()).value == envelope
    assert _display_value(rv) == "Apple, Google"
    assert not gate.withheld(gate.assess(company, archived), "notable_customers")
    legacy_list = raw[0].model_dump()
    legacy_list["value"] = ["Apple", "Google"]
    from openpitch.models import Claim
    assert Claim.model_validate(legacy_list).value == envelope
    legacy_list["value"] = {"names": ["Apple", 2]}
    malformed = Claim.model_validate(legacy_list)
    assert rejection_reason(malformed) == "customer_names_not_evidenced"


def test_reconciliation_never_uses_quarantined_history_baseline(tmp_path, monkeypatch):
    from openpitch import store
    from openpitch.models import EstimateType, ResolvedValue

    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path / "data"))
    raw = claims(
        {"metric": "total_funding", "value": 67_500_000, "raw_text": "raised $67.5M in a Series B"},
        {"metric": "total_funding", "value": 100_000_000, "raw_text": "total funding of $100M"},
    )
    bad, good = raw
    bad = bad.model_copy(update={"source": bad.source.model_copy(update={"published_at": date(2025, 3, 26)})})
    rv = ResolvedValue(metric="total_funding", value=67_500_000, as_of=date(2025, 3, 26),
                       estimate_type=EstimateType.REPORTED, confidence=.5, supporting_claims=[bad.id])
    store.write_claims("acme", [bad, good])
    store.append_history("acme", "total_funding", rv)
    history = store.read_history("acme", "total_funding")
    company, _ = _reconcile_company({"id": "acme", "name": "Acme"}, [bad, good],
                                    now=NOW, as_of=NOW.date())
    assert company.metrics["total_funding"].value == 100_000_000
    assert company.metrics["total_funding"].delta is None
    assert store.read_history("acme", "total_funding") == history


def test_eligible_history_uses_receipted_earlier_row(tmp_path, monkeypatch):
    from openpitch import store
    from openpitch.models import EstimateType, ResolvedValue
    from openpitch.pipeline.history_repair import eligible_history_baseline

    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path / "data"))
    raw = claims({"metric": "total_funding", "value": 80_000_000, "raw_text": "total funding of $80M"})
    for support, value in [([raw[0].id], 80_000_000), (["missing-receipt"], 67_500_000)]:
        store.append_history("acme", "total_funding", ResolvedValue(
            metric="total_funding", value=value, as_of=NOW.date(), estimate_type=EstimateType.REPORTED,
            confidence=.5, supporting_claims=support))
    previous = eligible_history_baseline("acme", "total_funding", raw)
    assert previous is not None and previous.value == 80_000_000
