from datetime import date, datetime, timedelta

import yaml

from openpitch import serving_gate
from openpitch.company_identity import canonical_ranking, company_host
from openpitch.funding_semantics import funding_mislabel
from openpitch.models import Claim, Company, EstimateType, ResolvedValue, Source, SourceType
from openpitch.pipeline import discover, refresh_queue, score


def test_balanced_feed_keeps_indexed_evidence_under_budget():
    today = date.today()
    first = [("Broad story " + str(i) + "a" * 70, today, "https://example.com/news")
             for i in range(10)]
    evidence = discover._balanced_evidence(
        [first, [("Specific: search startup raises", today, "https://example.org/search")],
         [("Specific: new AI lab", today, "https://example.net/lab")]], 160)
    assert [line[0].split("] ", 1)[1] for line in evidence][1:] == [
        "Specific: search startup raises", "Specific: new AI lab",
    ]
    assert sum(len(line[0]) + 1 for line in evidence) <= 160


def test_discover_admits_news_candidates_without_watchlist_edits(monkeypatch, tmp_path):
    today = date.today()
    monkeypatch.setenv("OPENPITCH_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(discover, "_public_company_names", frozenset)
    monkeypatch.setattr(discover, "_traded_headlines", list)
    monkeypatch.setattr(discover, "_QUERIES", ["search", "lab"])
    monkeypatch.setattr(discover, "_EU_QUERIES", [])
    monkeypatch.setattr(discover, "_CN_QUERIES", [])
    monkeypatch.setattr(discover, "_MENA_QUERIES", [])
    feeds = {
        "search": [("Exa announces its Series D", today, "https://exa.ai/blog/announcing-series-d")],
        "lab": [("Valkai launches with multiple rounds", today,
                 "https://www.valkai.com/blog/valkai-launches-with-more-than-250-million")],
    }
    monkeypatch.setattr(discover, "_read_feed", lambda spec, limit: feeds[spec[0]][:limit])

    class FakeModel:
        def complete_json(self, _prompt, evidence, _schema):
            assert "[0] Exa " in evidence and "[1] Valkai " in evidence
            return {"companies": [
                {"name": "Exa", "domain": "exa.ai", "evidence_index": 0},
                {"name": "Valkai", "domain": "valkai.com", "evidence_index": 1},
            ]}

    candidates = discover.discover(llm=FakeModel())
    assert discover.merge_discovered(candidates) == 2
    assert discover.merge_discovered(candidates) == 0
    assert not (tmp_path / "watchlist.yaml").exists()
    state = yaml.safe_load((tmp_path / "discovered.yaml").read_text())
    assert {c["id"] for c in state["companies"]} == {"exa", "valkai"}
    assert state["refresh_hints"]["exa"]["url"] == feeds["search"][0][2]
    assert state["refresh_hints"]["valkai"]["date"] == today.isoformat()
    assert all("valuation" not in c and "round_amount" not in c for c in state["companies"])


def test_generic_collision_and_domain_alias_are_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPITCH_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(discover, "_public_company_names", frozenset)
    path = tmp_path / "discovered.yaml"
    old = {"id": "same-name", "name": "Same Name", "domain": "first.example"}
    path.write_text(yaml.safe_dump({"companies": [old]}))
    found = [
        {"id": "same-name", "name": "Same Name", "domain": "https://www.second.example/about"},
        {"id": "brand-two", "name": "Brand Two", "domain": "second.example"},
    ]
    assert discover.merge_discovered(found) == 1
    assert discover.merge_discovered(found) == 0
    records = yaml.safe_load(path.read_text())["companies"]
    assert records[0] == old
    assert records[1]["id"] == "same-name-second-example"
    assert company_host("https://studio.github.io/project") is None


def test_recent_signal_for_already_known_issuer_reaches_refresh(monkeypatch, tmp_path):
    today = date.today()
    last_week = today - timedelta(days=7)
    stale = today - timedelta(days=17)
    monkeypatch.setenv("OPENPITCH_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(discover, "_public_company_names", frozenset)
    path = tmp_path / "discovered.yaml"
    old = {"id": "baseten", "name": "Baseten", "domain": "baseten.co"}
    path.write_text(yaml.safe_dump({"companies": [old], "refresh_hints": {
        "expired": {"date": stale.isoformat(), "url": "https://expired.example"},
    }}))
    recent = dict(old, discovery_hint={"date": today.isoformat(), "url": "https://baseten.co/blog/"})
    assert discover.merge_discovered([recent]) == 0
    state = yaml.safe_load(path.read_text())
    assert set(state["refresh_hints"]) == {"baseten"}

    watchlist = [old, *({"id": x} for x in ("leader", "never-profiled", "other-leader", "expired"))]
    profiles = {
        cid: Company(id=cid, name=cid, last_updated=last_week, in_universe=leader)
        for cid, leader in (("baseten", False), ("leader", True), ("other-leader", True),
                            ("expired", False))
    }
    order = refresh_queue.refresh_order(watchlist, as_of=today, load_company=profiles.get)
    assert [c["id"] for c in order][:4] == [
        "baseten", "leader", "other-leader", "never-profiled",
    ]
    profiles["baseten"].last_updated = today
    refreshed = refresh_queue.refresh_order(watchlist, as_of=today, load_company=profiles.get)
    assert refreshed[0]["id"] == "leader"


def test_ranking_deduplicates_before_cutoff_without_rewriting_records(monkeypatch):
    today = date.today()
    def co(cid, name, site):
        return Company(id=cid, name=name, website=site, last_updated=today)

    companies = [
        co("harvey", "Harvey", "harvey.ai"),
        co("harvey-alt", "Harvey AI", "https://www.harvey.ai/"),
        co("cognition", "Cognition (Devin)", "cognition.ai"),
        co("devin", "Devin", "cognition.labs"),
        co("manifest", "Manifest", "manifest.law"),
        co("manifest-harbor", "Manifest", "manifest.sh"),
    ]
    aliases = {"devin": "cognition"}
    monkeypatch.setattr(score, "load_issuer_aliases", lambda: aliases)
    assert len(canonical_ranking(companies, aliases)) == 4
    out = score.select_universe(companies, size=4)
    assert set(out["selected"]) == {"harvey", "cognition", "manifest", "manifest-harbor"}
    assert not companies[1].in_universe and not companies[3].in_universe


def test_single_round_lifetime_and_secondary_remain_distinct():
    single = "Harvey raised $550 million in its Series F round."
    cumulative = "Valkai raised over $250 million across multiple rounds."
    secondary = "Stripe valued at $159 billion in an employee tender offer."
    assert funding_mislabel("total_funding", single)
    assert not funding_mislabel("round_amount", single)
    assert funding_mislabel("round_amount", cumulative)
    assert not funding_mislabel("total_funding", cumulative)
    assert funding_mislabel("round_amount", secondary)
    assert not funding_mislabel("valuation", secondary)

    today = date.today()
    claim = Claim(
        id="bad-total", company_id="harvey", metric="total_funding", value=550e6,
        unit="USD", raw_text=single, source=Source(type=SourceType.NEWS, name="Test"),
        extracted_at=datetime.now(), extractor_model="fixture", base_confidence=0.5,
    )
    profile = Company(id="harvey", name="Harvey", last_updated=today, metrics={
        "total_funding": ResolvedValue(metric="total_funding", value=550e6, unit="USD",
                                       as_of=today, confidence=0.5,
                                       estimate_type=EstimateType.REPORTED,
                                       supporting_claims=[claim.id]),
    })
    verdict = serving_gate.assess(profile, [claim])["total_funding"]
    assert (verdict.action, verdict.rule) == (serving_gate.WITHHOLD, "funding_scope")


def test_historical_deepseek_alias_deduplicates_without_merging_claims():
    from openpitch.config import load_issuer_aliases
    today = date.today()
    canonical = Company(id="deepseek", name="DeepSeek", website="deepseek.com", last_updated=today)
    alias = Company(id="deepseek-ai", name="Deepseek AI", website="AI research/development", last_updated=today)
    rows = [canonical, alias]
    assert canonical_ranking(rows, load_issuer_aliases()) == [canonical]
    assert rows == [canonical, alias]


def test_mixed_cumulative_and_round_claims_never_serve_blended_total(tmp_path, monkeypatch):
    from openpitch.pipeline.run import _reconcile_company

    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    today = date(2026, 12, 21)
    cumulative = Claim(id="june", company_id="mistral", metric="total_funding",
                       value=3.05e9, unit="USD", raw_text="raised a total of $3.05B over 8 rounds",
                       source=Source(type=SourceType.NEWS, name="Tracxn", published_at=date(2026, 6, 1)),
                       extracted_at=datetime.now(), extractor_model="fixture", base_confidence=0.5)
    mislabel = Claim(id="september", company_id="mistral", metric="total_funding",
                     value=3e9, raw_text="€3 Billion",
                     source=Source(type=SourceType.NEWS, name="Equitypandit", published_at=date(2026, 9, 8)),
                     extracted_at=datetime.now(), extractor_model="fixture", base_confidence=0.5)
    assert not funding_mislabel("total_funding", cumulative.raw_text)
    assert funding_mislabel("round_amount", cumulative.raw_text)
    assert funding_mislabel("total_funding", mislabel.raw_text)
    profile = Company(id="mistral", name="Mistral", last_updated=today, metrics={
        "total_funding": ResolvedValue(metric="total_funding", unit="USD", value=3.025e9,
                                      as_of=date(2026, 9, 8), confidence=0.55,
                                      estimate_type=EstimateType.CONSENSUS,
                                      supporting_claims=["june", "september"])})
    verdict = serving_gate.assess(profile, [cumulative, mislabel])["total_funding"]
    assert verdict.action == serving_gate.WITHHOLD
    assert verdict.evidence == ("september",)
    from openpitch import store
    from openpitch.mcp_server import tools
    from openpitch.pipeline.publish.publish import publish_company

    store.write_company(profile)
    store.write_claims(profile.id, [cumulative, mislabel])
    store.append_history(profile.id, "total_funding", profile.metrics["total_funding"])
    recomputed, all_claims = _reconcile_company({"id": "mistral", "name": "Mistral"},
                                               [cumulative, mislabel], now=datetime.now(), as_of=today)
    rv = recomputed.metrics["total_funding"]
    assert rv.value == 3.05e9
    assert rv.as_of == date(2026, 6, 1)
    assert rv.supporting_claims == ["june"]
    assert rv.estimate_type == EstimateType.REPORTED
    assert {c.id for c in all_claims} == {"june", "september"}  # provenance retained
    assert serving_gate.assess(recomputed, all_claims).get("total_funding") is None
    assert rv.delta is None
    assert not publish_company(recomputed, all_claims, now=datetime.now())
    metric = tools.get_metric("mistral", "total_funding", with_history=True)
    assert [source["name"] for source in metric["sources"]] == ["Tracxn"]
    history = metric["history"]
    assert history[0]["value"] is None and history[0]["status"] == "withheld"
    assert history[-1]["value"] == 3.05e9
    assert store.read_history("mistral", "total_funding")[0]["value"] == 3.025e9
    assert {c["id"] for c in tools.get_provenance("mistral", "total_funding")["claims"]} == {
        "june", "september"}
