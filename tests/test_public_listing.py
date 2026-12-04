from datetime import date, datetime

from openpitch import store
from openpitch.config import load_watchlist
from openpitch.mcp_server.tools import get_company, list_companies
from openpitch.models import Company, EstimateType, ResolvedValue
from openpitch.pipeline import dashboard
from openpitch.pipeline.run import _finalize


def test_graduated_company_keeps_history_but_not_private_rank(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(dashboard, "DIST", tmp_path / "site")
    as_of = date(2026, 5, 29)
    valuation = ResolvedValue(metric="valuation", value=965e9, unit="USD",
                              as_of=as_of, estimate_type=EstimateType.CONSENSUS,
                              confidence=0.82)
    past = Company(id="anthropic", name="Anthropic", last_updated=as_of,
                   universe_rank=1, vc_attention_score=100, metrics={"valuation": valuation})
    store.write_company(past)
    store.append_history("anthropic", "valuation", valuation)
    store.write_company(Company(id="example", name="Private Example", last_updated=as_of))
    store.write_universe({"selected": ["anthropic"]})
    stale_seed = Company(id="anthropic", name="Anthropic", last_updated=as_of)

    for _ in range(2):
        _finalize([(stale_seed, [])], now=datetime(2026, 12, 4), as_of=date(2026, 12, 4))

    assert "anthropic" not in {entry["id"] for entry in load_watchlist()}
    assert store.read_universe()["selected"] == ["example"]
    archive = get_company("anthropic")["company"]
    assert archive["listing"]["status"] == "public"
    assert archive["listing"]["ticker"] == "ANT"
    assert archive["in_universe"] is False
    assert archive["universe_rank"] is None
    assert store.read_company("anthropic").metrics["valuation"].value == 965e9
    assert len(store.read_history("anthropic", "valuation")) == 1
    assert [c["id"] for c in list_companies()["companies"]] == ["example"]

    dashboard.build()
    site = dashboard.DIST
    assert "anthropic.html" not in (site / "index.html").read_text()
    assert "$965" not in (site / "market.html").read_text()
    html = (site / "company" / "anthropic.html").read_text()
    assert "Public · Nasdaq: ANT" in html
    assert "Historical private-company data" in html
    assert "https://www.anthropic.com/news/ipo-close" in html
