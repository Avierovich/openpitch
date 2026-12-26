"""Regression coverage for automatic issuer identity and non-destructive repairs."""
from datetime import date

import yaml

from openpitch import store
from openpitch.company_identity import (
    ambiguous_names, canonical_alias_map, canonical_ranking, company_host,
)
from openpitch.config import load_issuer_aliases
from openpitch.mcp_server import tools
from openpitch.models import Company
from openpitch.pipeline import dashboard, discover, quality, refresh_queue, score


def co(cid, name, domain):
    return Company(id=cid, name=name, website=domain, last_updated=date.today())


def test_normalized_domain_and_rebrand_do_not_duplicate_profiles():
    rows = [
        co("crusoe", "Crusoe", "crusoe.ai"),
        co("crusoe-energy-systems", "Crusoe Energy Systems", "crusoeenergy.com"),
        co("physical-intelligence", "Physical Intelligence", "physicalintelligence.company"),
        co("physical-intelligence-physicalintelligence-ai", "Physical Intelligence",
           "physicalintelligence.ai"),
        co("hippocratic", "Hippocratic AI", "hippocraticai.com"),
        co("hippocratic-ai", "Hippocratic AI", "hippocratic.ai"),
        co("climateai", "ClimateAI", "climate.ai"),
        co("climate-ai", "climate.ai", "climate.ai”, “status”: “private”"),
    ]
    aliases = load_issuer_aliases()
    redirects = canonical_alias_map(rows, aliases)
    assert len(redirects) == 4
    assert redirects["crusoe-energy-systems"] == "crusoe"
    assert redirects["physical-intelligence-physicalintelligence-ai"] == "physical-intelligence"
    assert redirects["hippocratic-ai"] == "hippocratic"
    assert len(canonical_ranking(rows, aliases)) == 4
    assert len(rows) == 8  # audit data untouched
    assert score.select_universe(rows, size=50)["selected"] == [
        c.id for c in canonical_ranking(rows, aliases)
    ]


def test_name_collisions_and_shared_hosts_are_not_merged():
    rows = [
        co("manifest", "Manifest", "manifest.law"),
        co("manifest-harbor", "Manifest", "manifest.sh"),
        co("other1", "Other One", "one.github.io"),
        co("other2", "Other Two", "two.github.io"),
    ]
    assert canonical_alias_map(rows, {}) == {}
    assert len(ambiguous_names(rows, {})) == 1
    assert company_host("two.github.io") is None
    assert company_host("https://www.climate.ai”, “category”: “science”") == "climate.ai"
    assert company_host("domain.com.com.com") is None


def test_known_domainless_duplicate_and_distinct_domain():
    rows = [
        co("valkai", "Valkai", "valkai.com"),
        co("valkai-alias", "Valkai", None),
    ]
    assert canonical_alias_map(rows, {}) == {"valkai-alias": "valkai"}
    rows.append(co("valkai-other", "Valkai", "other.example"))
    assert canonical_alias_map(rows, {}) == {}  # ambiguity is deliberately not merged


def test_discovery_routes_domains_and_defers_ambiguous_variants(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPITCH_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(discover, "_public_company_names", frozenset)
    monkeypatch.setattr(discover, "load_issuer_aliases", lambda: {
        "crusoe-energy-systems": "crusoe",
    })
    monkeypatch.setattr(discover, "load_issuer_domains", lambda: {
        "crusoeenergy.com": "crusoe",
    })
    existing = [
        {"id": "crusoe", "name": "Crusoe", "domain": "crusoe.ai"},
        {"id": "valkai", "name": "Valkai", "domain": "valkai.com"},
    ]
    p = tmp_path / "discovered.yaml"
    p.write_text(yaml.safe_dump({"companies": existing}))
    today = date.today().isoformat()
    candidate = {
        "id": "crusoe-energy-systems-inc", "name": "Crusoe Energy Systems Inc.",
        "domain": "https://www.crusoeenergy.com/about",
        "discovery_hint": {"date": today, "url": "https://crusoe.ai/news"},
    }
    unknown_domain = {"id": "valkai-ai", "name": "Valkai", "domain": "valkai.ai"}
    assert discover.merge_discovered([candidate, unknown_domain]) == 0
    assert discover.merge_discovered([candidate, unknown_domain]) == 0
    state = yaml.safe_load(p.read_text())
    assert state["companies"] == existing
    assert state["refresh_hints"]["crusoe"]["date"] == today
    assert state["identity_review"]["valkai-ai:valkai.ai"]["candidates"] == ["valkai"]


def test_generated_alias_index_routes_mcp_and_refresh_without_erasing_audit(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENPITCH_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(tools, "load_issuer_aliases", dict)
    monkeypatch.setattr(refresh_queue, "load_issuer_aliases", dict)
    a = co("company-a", "Company A", "companya.com")
    b = co("company-a-ai", "Company A AI", "www.companya.com")
    for c in [a, b]:
        store.write_company(c)
    redirects = canonical_alias_map([a, b], {})
    store.write_index([a.id, b.id], redirects)
    assert redirects == {b.id: a.id}
    assert tools.get_company(b.id, include_sources=False)["company"]["id"] == a.id
    assert store.read_company(b.id).id == b.id  # original audit record is still accessible
    assert [r["id"] for r in tools.list_companies()["companies"]] == [a.id]
    watchlist = [{"id": a.id}, {"id": b.id}]
    assert refresh_queue.refresh_order(watchlist, as_of=date.today(),
                                       load_company=store.read_company) == [watchlist[0]]


def test_dashboard_alias_page_is_not_a_second_sitemap_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(dashboard, "DIST", tmp_path / "dist")
    monkeypatch.setattr(dashboard, "load_watchlist", list)
    monkeypatch.setattr(quality, "load_watchlist", list)
    monkeypatch.setattr(dashboard, "load_issuer_aliases", lambda: {"alias": "canonical"})
    monkeypatch.setattr(quality, "load_issuer_aliases", lambda: {"alias": "canonical"})
    for c in [co("canonical", "Canonical", "canonical.com"), co("alias", "Alias", "alias.com")]:
        store.write_company(c)
    dashboard.build()
    alias = (tmp_path / "dist" / "company" / "alias.html").read_text()
    assert 'name="robots" content="noindex"' in alias
    assert 'rel="canonical" href="https://getopenpitch.com/company/canonical"' in alias
    sitemap = (tmp_path / "dist" / "sitemap.xml").read_text()
    assert "company/canonical<" in sitemap and "company/alias<" not in sitemap
    assert "Historical alias profiles excluded from totals: 1" in (
        tmp_path / "dist" / "quality.html"
    ).read_text()
    assert store.read_company("alias").id == "alias"
