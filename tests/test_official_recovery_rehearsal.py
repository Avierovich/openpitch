from datetime import date, datetime
import json

import httpx
import pytest

from openpitch.models import Company, Claim, Source, ResolvedValue
from openpitch.pipeline.official_recovery import recover
from openpitch.pipeline.migration_rehearsal import rehearse

ASOF = date(2026, 12, 26)
COMPANY = Company(id="acme", name="Acme", website="acme.com", last_updated=ASOF)


def test_issuer_recovery_bounded_and_subject_bound():
    urls = []
    sitemap = """<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://www.acme.com/news/good-growth</loc><lastmod>2026-12-22</lastmod></url>
      <url><loc>https://www.acme.com/news/bad-growth</loc><lastmod>2026-12-22</lastmod></url>
      <url><loc>https://www.acme.com/news/redirect-growth</loc><lastmod>2026-12-22</lastmod></url>
      <url><loc>https://www.acme.com/news/z-private</loc><lastmod>2026-12-25</lastmod></url>
      <url><loc>https://acme.com.fake.org/news/evil</loc><lastmod>2026-12-22</lastmod></url>
      </urlset>"""
    def handler(req):
        urls.append(req.url)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /news/z-private\nSitemap: https://www.acme.com/sitemap.xml")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(200, text=sitemap)
        if req.url.path == "/news/good-growth":
            return httpx.Response(200, text="<title>Acme company update</title><p>December 22, 2026. Acme employs 2,300 employees worldwide.</p>")
        if req.url.path == "/news/bad-growth":
            return httpx.Response(200, text="<title>Acme company update</title><p>December 22, 2026. Acme partner Fake Corp has 9,000 employees worldwide.</p>")
        if req.url.path == "/news/redirect-growth":
            return httpx.Response(302, headers={"Location": "https://acme.com.fake.org/evil"})
        pytest.fail(f"unexpected request to {req.url}")
    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        result = recover(COMPANY, "headcount", as_of=ASOF, client=client)
    assert [(cl.metric, cl.value) for cl in result] == [("headcount", 2300)]
    assert len(urls) <= 6
    assert all(url.host == "www.acme.com" for url in urls)


def test_rehearse_preserves_original_and_archive(tmp_path, monkeypatch):
    from openpitch import store
    source = tmp_path / "data"
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(source))
    claim = Claim(id="claim", company_id="acme", metric="valuation", value=5e9, unit="USD",
                  source=Source(name="source", type="news", published_at=ASOF),
                  raw_text="Acme valued at $5 billion", extractor_model="mock",
                  extracted_at=datetime.combine(ASOF, datetime.min.time()), base_confidence=.9)
    rv = ResolvedValue(metric="valuation", value=5e9, unit="USD", as_of=ASOF,
                       estimate_type="reported", confidence=.8, supporting_claims=[claim.id])
    c = COMPANY.model_copy(update={"metrics":{"valuation":rv}})
    store.write_company(c)
    store.write_claims(c.id, [claim])
    store.append_history(c.id, "valuation", rv)
    store.write_digest(ASOF.isoformat(), "archival data")
    before = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    destination = tmp_path / "copy"
    result = rehearse(destination)
    assert result["source_unchanged"] and result["archival_files_unchanged"]
    assert result["new_events"] == result["new_historical_rows"] == 0
    assert before == {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    assert json.loads((destination / "companies/acme.json").read_text())["last_updated"] == str(ASOF)
    with pytest.raises(ValueError):
        rehearse(source)


def test_unreviewed_discovered_domain_is_not_used(monkeypatch):
    from openpitch.pipeline import official_recovery
    from openpitch.pipeline.run import _gap_fill
    def forbidden(*args, **kwargs):
        pytest.fail("unreviewed discovered domain used as an official source")
    monkeypatch.setattr(official_recovery, "recover", forbidden)
    assert _gap_fill({"id":"acme", "discovered": True}, COMPANY, [], metric="headcount",
                     llm=None, keys=[], cache={}, now=datetime.combine(ASOF, datetime.min.time())) == []


def test_newsroom_nested_index_known_receipt_and_conflicting_date():
    from openpitch.pipeline.sources.issuer_newsroom import collect
    known = Claim(id="known", company_id="acme", metric="headcount", value=100,
                  source=Source(name="Acme", type="web", url="https://www.acme.com/news/old-announcement",
                                published_at=date(2026, 11, 10)),
                  unit="employees", raw_text="historical source", extractor_model="test",
                  extracted_at=datetime.combine(ASOF, datetime.min.time()), base_confidence=.8)
    paths = []
    def handler(req):
        paths.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /news/private*\nSitemap: https://www.acme.com/sitemap.xml")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(200, text="<sitemapindex><sitemap><loc>https://www.acme.com/news-sitemap.xml</loc></sitemap></sitemapindex>")
        if req.url.path == "/news-sitemap.xml":
            return httpx.Response(200, text="""<urlset>
                <url><loc>https://www.acme.com/news/private-article</loc><lastmod>2026-12-26</lastmod></url>
                <url><loc>https://www.acme.com/news/workforce-growth</loc><lastmod>2026-12-25</lastmod></url>
                </urlset>""")
        if req.url.path == "/news/old-announcement":
            return httpx.Response(200, text='<title>Acme announcement</title><meta property="article:published_time" content="2026-12-20"><p>LONDON — September 29 — Acme has 100 employees globally.</p>')
        if req.url.path == "/news/workforce-growth":
            return httpx.Response(200, text='<title>Acme announcement</title><meta property="article:published_time" content="2026-12-25"><p>Acme has 120 employees globally.</p>')
        pytest.fail("unexpected URL")
    stats = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        rows = collect(COMPANY, "headcount", as_of=ASOF, known_claims=[known], client=client, stats=stats)
    assert paths.index("/news/old-announcement") < paths.index("/news/workforce-growth")
    assert "/news/private-article" not in paths
    assert stats["rejected"]["publication_date_unverified_or_stale"] == 1
    assert stats["requests"] == 5
    assert len(rows) == 1 and rows[0].published_at == date(2026, 12, 25)


def test_robots_error_prevents_all_article_fetches():
    from openpitch.pipeline.sources.issuer_newsroom import collect
    paths = []
    def handler(req):
        paths.append(req.url.path)
        return httpx.Response(503)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert collect(COMPANY, "headcount", as_of=ASOF, client=client) == []
    assert paths == ["/robots.txt"]
