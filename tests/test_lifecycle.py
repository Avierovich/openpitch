from datetime import date, datetime

from openpitch import config, store
from openpitch.lifecycle import eligible, eligible_candidate, info, metric_held, review_signals
from openpitch.mcp_server import tools
from openpitch.models import Company, EstimateType, PublicListing, ResolvedValue
from openpitch.pipeline import dashboard, discover, score
from openpitch.pipeline.run import _finalize

EXITS = {"xai", "anysphere", "enflame-technology", "cerebras", "aleph-alpha",
         "bright-health", "chime", "instacart"}


def co(cid, website=None, value=1e10):
    return Company(id=cid, name=cid, website=website, last_updated=date(2026, 12, 1),
                   metrics={"valuation": ResolvedValue(metric="valuation", value=value, unit="USD",
                            as_of=date(2026, 12, 1), estimate_type=EstimateType.REPORTED, confidence=.5)})


def test_lifecycle_overlay_is_not_numeric_gate():
    for cid in EXITS | {"cursor"}:
        assert not eligible(co(cid))
        assert info(co(cid))["state"] == "closed"
    for cid in ["hugging-face", "scale", "augment", "figure-ai"]:
        assert eligible(co(cid))
    assert metric_held(co("hugging-face"), "valuation")
    assert not metric_held(co("hugging-face"), "arr")
    assert not eligible_candidate("cursor-new-name", "cursor.com")
    assert eligible_candidate("figure-ai", "figure.ai")
    assert info(co("xai")).get("ticker") is None
    h = co("hugging-face")
    h.listing = PublicListing(exchange="NASDAQ", ticker="HF", trading_since=date(2026, 12, 1),
                              source_url="https://example.com/public")
    assert not eligible(h)
    assert info(h)["ticker"] == "HF"


def test_lifecycle_surface_contract(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(dashboard, "DIST", tmp_path / "site")
    monkeypatch.setattr(dashboard, "load_watchlist", list)
    from openpitch.pipeline import quality
    monkeypatch.setattr(quality, "load_watchlist", list)
    entities = [co(cid) for cid in sorted(EXITS)] + [co("private-test", value=10e9),
                                                   co("hugging-face", value=12.93e9)]
    for c in entities:
        store.write_company(c)
    store.write_index([c.id for c in entities])
    store.write_universe({"selected": ["xai", "private-test"]})
    _finalize([], now=datetime(2026, 12, 26), as_of=date(2026, 12, 26))
    ranked = score.select_universe(entities)
    assert set(ranked["selected"]) == {"private-test", "hugging-face"}
    assert ranked["selected"][0] == "private-test"
    assert set(store.read_universe()["selected"]) == {"private-test", "hugging-face"}
    assert store.read_company("xai").metrics["valuation"].value == 1e10
    assert {x["id"] for x in tools.list_companies()["companies"]} == {"private-test", "hugging-face"}
    assert tools.get_company("xai")["company"]["metrics"] == {}
    assert tools.get_metric("xai", "valuation")["metric"]["value"] is None
    assert tools.get_metric("hugging-face", "valuation")["metric"]["value"] is None
    assert tools.compare_companies(["xai", "hugging-face"], ["valuation"])["comparison"][0]["status"] == "historical"
    assert tools.search("xai")["results"][0]["lifecycle"]["state"] == "closed"
    dashboard.build()
    site = dashboard.DIST
    home = (site / "index.html").read_text()
    assert "xai.html" not in home
    assert "hugging-face.html" in home
    assert "No verified standalone valuation" in home
    archive = (site / "company/xai.html").read_text()
    assert "Historical private-company data" in archive
    assert "Archived source estimate" in archive
    assert "Lifecycle source" in archive
    assert "FAQPage" not in archive
    assert "xai" in (site / "sitemap.xml").read_text()
    assert "xai" not in (site / "llms-full.txt").read_text()


def test_source_scanner_negative_controls():
    from types import SimpleNamespace as NS
    c = co("ExampleAI")
    source = NS(name="ExampleAI was acquired by BigCo", url="https://example.com/acquire",
                published_at=date(2026, 12, 1))
    cl = NS(id="claim-1", source=source, raw_text="")
    assert review_signals(c, [cl])[0]["claim_id"] == "claim-1"
    for name in ["ExampleAI plans IPO", "ExampleAI agreed to be acquired", "BigCo buys select assets of ExampleAI",
                 "ExampleAI receives minority investment", "ExampleAI invests in public company"]:
        cl.source.name = name
        assert not review_signals(c, [cl])


def test_known_exit_discovery_is_blocked(tmp_path, monkeypatch):
    # Keep reviewed lifecycle file available in isolated config.
    from pathlib import Path
    import shutil
    shutil.copy(Path(config.__file__).parents[2] / "config/lifecycle_review.yaml", tmp_path)
    monkeypatch.setenv("OPENPITCH_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(discover, "_public_company_names", frozenset)
    monkeypatch.setattr(discover, "_curated_entries", list)
    monkeypatch.setattr(store, "issuer_redirects", lambda **_: {})
    assert discover.merge_discovered([{"id": "new-cursor-spelling", "name": "Cursor", "domain": "cursor.com"}]) == 0


def test_no_clone_bridge_revalidates_bounded_siblings(tmp_path, monkeypatch):
    from openpitch.company_identity import canonical_alias_map
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    records = {c.id: c for c in [co("aaaa", "issuer.example"), co("bbbb", "issuer.example"), co("cccc")]}
    records["aaaa"].name = "Issuer Alpha"
    records["bbbb"].name = records["cccc"].name = "Issuer Beta"
    aliases = canonical_alias_map(list(records.values()), {})
    store.write_index(list(records), aliases)
    fetched = []
    def read(cid):
        fetched.append(cid)
        return records.get(cid)
    monkeypatch.setattr(store, "read_company", read)
    def no_bulk():
        raise AssertionError("point lookup must not scan corpus")
    monkeypatch.setattr(store, "read_all_companies", no_bulk)
    assert store.issuer_redirects(asked="cccc", reviewed={}) == {"cccc": "aaaa"}
    assert len(fetched) == 3


def test_no_clone_bridge_oversized_group_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    records = {"aaaa": co("aaaa", "example.com"), "cccc": co("cccc")}
    store.write_index(["aaaa", "cccc"], {"cccc":"aaaa", **{f"extra-{i}":"aaaa" for i in range(9)}})
    fetched=[]
    def read(cid):
        fetched.append(cid)
        return records.get(cid)
    monkeypatch.setattr(store, "read_company", read)
    assert store.issuer_redirects(asked="cccc", reviewed={}) == {}
    assert fetched == ["aaaa", "cccc"]


def test_reindex_archives_rank_only_and_is_idempotent(tmp_path, monkeypatch):
    from openpitch.lifecycle_reindex import reindex
    import json
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    for c in [co("xai"), co("private-test")]:
        store.write_company(c)
    store.write_universe({"selected": ["xai", "private-test"]})
    store.write_index(["xai", "private-test"])
    raw = (tmp_path / "companies/xai.json").read_bytes()
    assert reindex()["applied"] is False
    assert (tmp_path / "companies/xai.json").read_bytes() == raw
    plan = reindex(apply=True)
    assert plan["selected"] == ["private-test"]
    old, new = json.loads(raw), json.loads((tmp_path / "companies/xai.json").read_text())
    for k in ("in_universe", "universe_rank", "vc_attention_score"):
        old.pop(k, None)
        new.pop(k, None)
    assert old == new
    universe = (tmp_path / "universe.json").read_bytes()
    assert reindex(apply=True)["changed_rank_metadata"] == 0
    assert (tmp_path / "universe.json").read_bytes() == universe

def test_pending_deal_later_closing_receipt_is_review_only(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS
    from openpitch.pipeline import quality

    company = co("hugging-face")
    company.name = "Hugging Face"
    def claim(cid, when, title, url):
        return NS(id=cid, raw_text="", source=NS(name=title, published_at=when, url=url))

    receipts = [
        claim("older", date(2026, 8, 1), "Hugging Face was acquired by Example", "https://example.com/old"),
        claim("pending", date(2026, 12, 1), "Hugging Face agreed to be acquired", "https://example.com/pending"),
        claim("later", date(2026, 12, 2), "Hugging Face became a wholly owned subsidiary", "https://example.com/closed"),
    ]
    assert eligible(company) and info(company)["state"] == "announced"
    assert [x["claim_id"] for x in review_signals(company, receipts)] == ["later"]
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(quality, "load_watchlist", list)
    monkeypatch.setattr(store, "read_claims", lambda _: receipts)
    # For quality snapshot, supply real typed claims only when assessing metrics;
    # clear fixture metrics to ensure no artificial financial claims are involved.
    company.metrics = {}
    store.write_company(company)
    store.write_index([company.id])
    output = quality.build_snapshot()
    assert any("lifecycle announced" in line for line in output.identity_review)
    assert any("possible completed lifecycle event" in line and "claim later" in line
               for line in output.identity_review)
    assert eligible(company) and info(company)["state"] == "announced"
