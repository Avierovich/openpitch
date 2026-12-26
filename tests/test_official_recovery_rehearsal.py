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
    rss = """<rss version="2.0"><channel>
    <item><title>Acme company update</title><link>https://www.acme.com/good</link>
    <pubDate>Tue, 22 Dec 2026 12:00:00 GMT</pubDate></item>
    <item><title>Acme partners update</title><link>https://www.acme.com/bad</link>
    <pubDate>Tue, 22 Dec 2026 12:00:00 GMT</pubDate></item>
    <item><title>Acme redirect</title><link>https://www.acme.com/redirect</link>
    <pubDate>Tue, 22 Dec 2026 12:00:00 GMT</pubDate></item>
    <item><title>Acme fake domain</title><link>https://acme.com.fake.org/evil</link>
    <pubDate>Tue, 22 Dec 2026 12:00:00 GMT</pubDate></item></channel></rss>"""
    def handler(req):
        urls.append(req.url)
        if req.url.host == "www.bing.com":
            assert "site:acme.com" in req.url.params["q"]
            return httpx.Response(200, text=rss)
        if req.url.path == "/good":
            return httpx.Response(200, text="<p>December 22, 2026. Acme employs 2,300 employees worldwide.</p>")
        if req.url.path == "/bad":
            return httpx.Response(200, text="<p>December 22, 2026. Acme partner Fake Corp has 9,000 employees worldwide.</p>")
        if req.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "https://acme.com.fake.org/evil"})
        pytest.fail(f"unexpected request to {req.url}")
    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        result = recover(COMPANY, "headcount", as_of=ASOF, client=client)
    assert [(cl.metric, cl.value) for cl in result] == [("headcount", 2300)]
    assert len(urls) <= 4
    assert all(url.host in {"www.acme.com", "www.bing.com"} for url in urls)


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
