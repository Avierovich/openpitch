"""Offline receipt evaluation and append-only historical review."""
from datetime import date, datetime
import pytest

from openpitch.models import Claim, Company, Source
from openpitch.pipeline.recovery_pilot import candidate_claim, issuer_host, plan_queries
from openpitch.pipeline.history_repair import history_review, masked_history


ASOF = date(2026, 12, 26)
COMPANY = Company(id="acme", name="Acme", website="acme.com", last_updated=ASOF)


def test_domain_validation():
    assert issuer_host("https://www.acme.com") == "acme.com"
    for invalid in ("acme.com suffix", "acme.com" + ".com" * 100, "acme.com`",
                    "https://acme.com@malicious.com", "file://acme.com"):
        assert issuer_host(invalid) is None
    assert "site:acme.com" in plan_queries("Acme", "acme.com")[0]
    assert "site:" not in plan_queries("Acme", "acme.com bad")[0]


def candidate(metric, value, unit, quote, **overrides):
    return {"metric": metric, "value": value, "unit": unit, "quote": quote,
            "published_at":"2026-09-30", "url":"https://www.acme.com/announcement", **overrides}


def test_exact_scope_binding():
    assert candidate_claim(COMPANY, "acme.com", candidate(
        "headcount", 2300, "employees", "2,300 employees worldwide"), ASOF).value == 2300
    assert candidate_claim(COMPANY, "acme.com", candidate(
        "revenue_growth", 28, "pct", "annualised net revenue, growing 28% year-over-year"), ASOF).value == 28
    for bad in (
        candidate("headcount", 2300, "employees", "more than 2,300 employees"),
        candidate("headcount", 2300, "employees", "2,300 customers and 42 employees"),
        candidate("revenue_growth", 28, "pct", "payment volume, growing 28% year-over-year"),
        candidate("headcount", 2300, "employees", "2,300 employees", url="https://acme.com.fake.org/a"),
        candidate("headcount", 2300, "employees", "2,300 employees", published_at="2024-01-01"),
    ):
        with pytest.raises(ValueError):
            candidate_claim(COMPANY, "acme.com", bad, ASOF)


def test_historical_overlay_preserves_original_objects():
    def claim(id, metric, value, quote):
        return Claim(id=id, company_id=COMPANY.id, metric=metric, value=value, unit="USD",
                     raw_text=quote, source=Source(type="news", name="source"),
                     extracted_at=datetime.combine(ASOF, datetime.min.time()),
                     extractor_model="mock", base_confidence=0.9)
    bad = claim("bad", "total_funding", 50000000, "raised $50M in a Series B")
    good = claim("good", "total_funding", 75000000, "total funding of $75M")
    rows = [{"as_of": "2026-01-01", "value": 50000000, "supporting_claims": ["bad"]},
            {"as_of": "2026-05-01", "value": 75000000, "supporting_claims": ["good"]},
            {"as_of": "2026-06-01", "value": 80000000, "supporting_claims": ["missing"]}]
    overlay = history_review("acme", "total_funding", rows, [bad, good])
    assert len(overlay) == 2
    assert {r["reasons"][0] for r in overlay} == {"funding_scope", "receipt_missing"}
    projected = masked_history("acme", "total_funding", rows, overlay)
    assert [r["value"] for r in projected] == [None, 75000000, None]
    assert rows[0]["value"] == 50000000
    # Reordering does not change the identity of a historical receipt.
    assert masked_history("acme", "total_funding", rows[::-1], overlay)[-1]["value"] is None


def test_malformed_domain_never_fetched_or_exposed(monkeypatch, tmp_path):
    from openpitch.pipeline.sources.company_site import fetch
    from openpitch.pipeline.dashboard import _site_url
    from openpitch.mcp_server.tools import get_company
    from openpitch import store

    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    bad = COMPANY.model_copy(update={"website": "acme.com invalid description"})

    class NoNetwork:
        def get(self, *args, **kwargs):
            pytest.fail("Invalid domain must not be fetched")

    assert fetch(bad, client=NoNetwork()) == []
    assert _site_url(bad.website) == ""
    store.write_company(bad)
    result = get_company(bad.id)["company"]
    assert result["website"] is None
    assert result["website_status"] == "quarantined_malformed_domain"
    assert store.read_company(bad.id).website == bad.website


def test_public_history_and_events_mask_old_bad_value(tmp_path, monkeypatch):
    from openpitch import store
    from openpitch.models import ResolvedValue, Event, EventPayload
    from openpitch.mcp_server.tools import get_metric, get_events
    from openpitch.pipeline.dashboard import _sparkline

    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    def receipt(cid, amount, quote):
        return Claim(id=cid, company_id=COMPANY.id, metric="total_funding", value=amount, unit="USD",
                     raw_text=quote, source=Source(type="news", name="source"),
                     extracted_at=datetime.combine(ASOF, datetime.min.time()),
                     extractor_model="mock", base_confidence=0.9)
    bad = receipt("bad", 50000000, "raised $50M in a Series B")
    good = receipt("good", 75000000, "total funding of $75M")
    def rv(cl, day):
        return ResolvedValue(metric="total_funding", value=cl.value, unit="USD",
                             confidence=.9, as_of=day, estimate_type="reported",
                             supporting_claims=[cl.id])
    old = rv(bad, date(2026, 1, 1))
    newest = rv(good, ASOF)
    company = COMPANY.model_copy(update={"metrics":{"total_funding":newest}})
    store.write_company(company)
    store.write_claims(company.id, [bad, good])
    store.append_history(company.id, "total_funding", old)
    store.append_history(company.id, "total_funding", newest)
    store.append_events([Event(id="old", type="metric_update", company_id=company.id,
                               summary="Acme funding changed 50000000 to 75000000",
                               payload=EventPayload(metric="total_funding", previous=50000000, current=75000000),
                               confidence=.9, detected_at=datetime.combine(ASOF, datetime.min.time()))])
    result = get_metric(company.id, "total_funding", with_history=True)
    assert result["metric"]["value"] == 75000000
    assert [r["value"] for r in result["history"]] == [None, 75000000]
    assert get_events()["events"][0]["payload"]["previous"] is None
    assert _sparkline(company.id, "total_funding") == ""
    assert store.read_history(company.id, "total_funding")[0]["value"] == 50000000
    assert store.read_events()[0]["payload"]["previous"] == 50000000


def test_validation_correction_does_not_emit_economic_event(tmp_path, monkeypatch):
    from openpitch import store
    from openpitch.models import ResolvedValue
    from openpitch.pipeline.publish import publish_company

    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    def receipt(cid, amount, quote):
        return Claim(id=cid, company_id=COMPANY.id, metric="total_funding", value=amount, unit="USD",
                     raw_text=quote, source=Source(type="news", name="source", published_at=ASOF),
                     extracted_at=datetime.combine(ASOF, datetime.min.time()),
                     extractor_model="mock", base_confidence=0.9)
    bad = receipt("bad", 50000000, "raised $50M in a Series B")
    good = receipt("good", 75000000, "total funding of $75M")
    def company(cl):
        rv = ResolvedValue(metric="total_funding", value=cl.value, unit="USD",
                           confidence=.9, as_of=ASOF, estimate_type="reported", supporting_claims=[cl.id])
        return COMPANY.model_copy(update={"metrics": {"total_funding": rv}})
    old, new = company(bad), company(good)
    store.write_company(old)
    store.write_claims(old.id, [bad])
    store.append_history(old.id, "total_funding", old.metrics["total_funding"])
    assert publish_company(new, [bad, good], now=datetime.combine(ASOF, datetime.min.time())) == []
    assert store.read_events() == []
    assert len(store.read_history(old.id, "total_funding")) == 2
    assert {cl.id for cl in store.read_claims(old.id)} == {"bad", "good"}
