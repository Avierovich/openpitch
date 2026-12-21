"""Exercise the real FastMCP boundary and in-process aggregate receiver. No external I/O."""

import asyncio
import json
import logging
import sqlite3
from contextlib import closing
from threading import Event

import httpx
import pytest

from openpitch.mcp_server import server, usage, usage_cli

URL = "https://metrics.example.org/v1/usage"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for name in ("OPENPITCH_USAGE", "OPENPITCH_USAGE_URL", "OPENPITCH_NO_TELEMETRY",
                 "DO_NOT_TRACK", "OPENPITCH_USAGE_COUNTRY", "OPENPITCH_USAGE_ROLE",
                 "OPENPITCH_USAGE_MODE", "OPENPITCH_USAGE_EXTENDED", "OPENPITCH_USAGE_LOG",
                 *usage.CI_FLAGS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(usage, "local_db", lambda: tmp_path / "local.sqlite3")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail("unexpected network"))


def test_no_implicit_consent(monkeypatch):
    monkeypatch.setenv("OPENPITCH_USAGE_EXTENDED", "1")
    monkeypatch.setenv("OPENPITCH_USAGE_LOG", "1")
    monkeypatch.setenv("CI", "true")
    assert usage.from_environment() is None
    monkeypatch.setenv("OPENPITCH_USAGE_URL", URL)
    for value in ("", "1", "true", "yes", "on", "SHARE"):
        monkeypatch.setenv("OPENPITCH_USAGE", value)
        assert usage.from_environment() is None
    monkeypatch.setenv("OPENPITCH_USAGE", "share")
    for target in ("", "http://example.org/v1/usage", URL + "?token=x", URL + "#secret",
                   URL.replace("metrics", "u:p@metrics"), "https://[broken", URL + "/extra"):
        monkeypatch.setenv("OPENPITCH_USAGE_URL", target)
        assert usage.from_environment() is None
    assert not usage.local_db().exists()


@pytest.mark.parametrize("block", ["DO_NOT_TRACK", "OPENPITCH_NO_TELEMETRY"])
def test_revocation_and_kill_switch(monkeypatch, block):
    monkeypatch.setenv("OPENPITCH_USAGE", "share")
    monkeypatch.setenv("OPENPITCH_USAGE_URL", URL)
    session = usage.from_environment()
    session.counts["search", "ok"] = 1
    monkeypatch.setenv(block, "1")
    session.finish()
    assert usage.from_environment() is None


def test_tools_are_unchanged_and_local_counters_work(monkeypatch):
    cases = {
        "get_metric": {"company_id": "private", "metric": "secret"},
        "search": {"query": "private"},
        "get_company": {"id": "private"},
        "get_provenance": {"company_id": "private", "metric": "secret"},
        "compare_companies": {"ids": ["private"], "metrics": ["secret"]},
        "get_events": {}, "what_moved": {}, "list_companies": {},
    }
    for name in cases:
        monkeypatch.setattr(server.tools, name, lambda *args: {"status": "ok", "value": "secret"})
    monkeypatch.setenv("OPENPITCH_USAGE", "local")
    monkeypatch.setenv("OPENPITCH_USAGE_URL", URL)
    session = usage.from_environment()
    base = server.build_server()
    actual = server.build_server(session)

    async def exercise():
        assert await actual.list_tools() == await base.list_tools()
        assert {t.name for t in await actual.list_tools()} == set(cases) == usage.TOOLS
        for name, args in cases.items():
            assert await actual.call_tool(name, args) == await base.call_tool(name, args)

    asyncio.run(exercise())
    assert not usage.local_db().exists()
    session.finish()
    session.finish()
    rows = usage_cli.report(usage.local_db())
    assert len([r for r in rows if r["dimension"] == "calls" and r["count"] == 1]) == 8
    assert {r["label"] for r in rows if r["dimension"] == "sessions"} == {
        "active", "with_success"
    }
    assert b"private" not in usage.local_db().read_bytes()
    assert b"secret" not in usage.local_db().read_bytes()


def test_shared_payload_and_failure_isolation(monkeypatch):
    sent = []

    def post(url, **kwargs):
        sent.append((url, kwargs))
        raise httpx.TimeoutException("offline")

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    for key, val in {"OPENPITCH_USAGE": "share", "OPENPITCH_USAGE_URL": URL,
                     "OPENPITCH_USAGE_COUNTRY": "AE", "OPENPITCH_USAGE_ROLE": "investor",
                     "OPENPITCH_USAGE_MODE": "human-directed-agent"}.items():
        monkeypatch.setenv(key, val)
    session = usage.from_environment()
    session.start()
    assert session.worker is None

    @session.wrap
    def search(query):
        if not query:
            raise RuntimeError("confidential")
        return {"status": query, "query": "private"}

    for status in ("ok", "withheld", "not_found", "sensitive"):
        assert search(status)["query"] == "private"
    with pytest.raises(RuntimeError, match="confidential"):
        search("")
    assert sent == []
    session.finish()
    session.finish()
    assert len(sent) == 1 and sent[0][0] == URL
    options = sent[0][1]
    assert options["headers"]["X-OpenPitch-Usage"] == "opt-in-v1"
    assert not options["follow_redirects"] and not options["trust_env"]
    assert options["json"] == {
        "v": 1, "country": "AE", "role": "investor", "mode": "human-directed-agent",
        "calls": {"search": {"ok": 1, "not_found": 1, "withheld": 1, "error": 2}},
    }
    assert not usage.local_db().exists()


@pytest.fixture
def extended(monkeypatch):
    monkeypatch.setenv("OPENPITCH_USAGE", "share")
    monkeypatch.setenv("OPENPITCH_USAGE_URL", URL)
    monkeypatch.setenv("OPENPITCH_USAGE_EXTENDED", "1")
    monkeypatch.setenv("OPENPITCH_USAGE_MODE", "manual")
    monkeypatch.setenv("OPENPITCH_USAGE_ROLE", "investor")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    sent = []

    def post(url, **kwargs):
        assert url == URL
        assert kwargs["headers"]["X-OpenPitch-Usage"] == "opt-in-v2"
        sent.append(kwargs["json"])
        return httpx.Response(204, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    return sent


def test_timing_boundary_failures_and_deltas(extended, monkeypatch):
    session = usage.from_environment()
    times = iter([0, 9_999_999, 0, 10_000_000, 0, 100_000_000, 0, 1_000_000_000, 0, 1])
    monkeypatch.setattr(usage, "perf_counter_ns", lambda: next(times))

    @session.wrap
    def search(value):
        if not value:
            raise RuntimeError("private")
        return {"status": "ok", "result": value}

    with pytest.raises(RuntimeError, match="private"):
        search("")
    session._flush()
    session._flush()
    for _ in range(3):
        search("secret")
    session._flush()
    search("secret")
    session.finish()
    session.finish()
    assert extended == [
        {"v": 2, "calls": {"search": {"error": 1}}, "prior": "none",
         "latency_ms": {"search": {"lt10": 1}}, "ci_signal": "detected",
         "mode": "manual", "role": "investor"},
        {"v": 2, "calls": {"search": {"ok": 3}}, "prior": "active",
         "latency_ms": {"search": {"10_99": 1, "100_999": 1, "ge1000": 1}}},
        {"v": 2, "calls": {"search": {"ok": 1}}, "prior": "success",
         "latency_ms": {"search": {"lt10": 1}}},
    ]
    for batch in extended:
        usage.add_counts(usage.local_db(), batch)
    rows = usage_cli.report(usage.local_db())
    totals = {r["label"]: r["count"] for r in rows if r["dimension"] == "sessions"}
    assert totals == {"active": 1, "with_success": 1}
    assert sum(r["count"] for r in rows if r["dimension"] == "latency_ms") == 5
    assert not any(r["dimension"] in {"ci_signal", "mode", "role"} for r in rows)


def test_local_daily_worker_and_live_calls(monkeypatch):
    monkeypatch.setenv("OPENPITCH_USAGE", "local")
    monkeypatch.setenv("OPENPITCH_USAGE_EXTENDED", "1")
    monkeypatch.setenv("CI", "false")
    assert usage.DAY_SECONDS == 86400
    monkeypatch.setattr(usage, "DAY_SECONDS", 0.01)
    session = usage.from_environment()
    assert session.labels == {"ci_signal": "not_detected"}
    writing, resume = Event(), Event()
    batches = []
    original = usage.add_counts

    def slow_write(db, batch):
        batches.append(batch)
        writing.set()
        if not resume.wait(3):
            pytest.fail("report I/O blocked tool calls")
        original(db, batch)

    monkeypatch.setattr(usage, "add_counts", slow_write)

    @session.wrap
    def search():
        return {"status": "ok"}

    search()
    session.start()
    try:
        assert writing.wait(3)
        search()
    finally:
        resume.set()
        session.finish()
    assert not session.worker.is_alive()
    assert [b["prior"] for b in batches] == ["none", "success"]
    assert all(b["calls"] == {"search": {"ok": 1}} for b in batches)
    assert usage.local_db().exists()


@pytest.mark.parametrize("switch", ["DO_NOT_TRACK", "OPENPITCH_NO_TELEMETRY",
                                     "OPENPITCH_USAGE_EXTENDED", "OPENPITCH_USAGE_MODE"])
def test_daily_revocation(extended, monkeypatch, switch):
    session = usage.from_environment()

    @session.wrap
    def search():
        return {"status": "ok"}

    search()
    monkeypatch.setenv(switch, "disabled")
    session._flush()
    assert session.stopped.is_set()
    search()
    session.finish()
    assert extended == []


def test_diagnostics_hide_metadata_and_do_not_retry(extended, monkeypatch, capsys, caplog):
    session = usage.from_environment()
    caplog.set_level(logging.INFO, logger="httpx")
    monkeypatch.setenv("OPENPITCH_USAGE_LOG", "1")
    accept = httpx.post

    def fail(url, **kwargs):
        logging.getLogger("httpx").info("POST %s", url)
        raise httpx.TimeoutException("private token")

    @session.wrap
    def search(query):
        return {"status": "ok", "result": query}

    monkeypatch.setattr(httpx, "post", fail)
    search("confidential")
    session._flush()
    monkeypatch.setattr(httpx, "post", accept)
    search("confidential")
    session.finish()
    assert len(extended) == 1 and extended[0]["prior"] == "none"
    assert extended[0]["calls"] == {"search": {"ok": 1}}
    captured = capsys.readouterr()
    assert captured.out == ""
    assert [json.loads(line) for line in captured.err.splitlines()] == [
        {"event": "openpitch.usage", "destination": "https://***/v1/usage", "status": status}
        for status in ("failed", "accepted")
    ]
    assert URL not in caplog.text
    logging.getLogger("httpx").info("ordinary request")
    assert "ordinary request" in caplog.text


def test_extended_receiver_limits_and_validation(tmp_path):
    db = tmp_path / "operator.sqlite3"
    maximum = {
        "v": 2, "ci_signal": "not_detected", "mode": "human-directed-agent",
        "country": "DE", "role": "journalist", "prior": "none",
        "calls": {k: dict.fromkeys(usage.OUTCOMES, usage.MAX_COUNT) for k in usage.TOOLS},
        "latency_ms": {k: dict.fromkeys(usage.LATENCY_MS, usage.MAX_COUNT) for k in usage.TOOLS},
    }
    assert len(json.dumps(maximum).encode()) <= 2048
    valid = {"v": 2, "prior": "none", "ci_signal": "detected",
             "calls": {"search": {"ok": 1}}, "latency_ms": {"search": {"lt10": 1}}}

    async def exercise():
        transport = httpx.ASGITransport(app=usage_cli.collector(db))
        async with httpx.AsyncClient(transport=transport, base_url=URL) as client:
            for bad in [
                {"v": 1}, {"v": 3}, {"prior": "active"}, {"prior": "unknown"},
                {"ci_signal": ["detected"]}, {"ci_signal": "github"},
                {"installation_id": "id"}, {"query": "text"}, {"latency_ms": {}},
                {"latency_ms": {"search": {"lt10": True}}},
                {"latency_ms": {"search": {"lt10": 2}}},
                {"latency_ms": {"search": {"10ms": 1}}},
                {"latency_ms": {"get_company": {"ge1000": 1}}},
            ]:
                assert (await client.post(URL, json=valid | bad)).status_code == 400
            assert not db.exists()
            assert (await client.post(URL, json=maximum)).status_code == 204
            for _ in range(5):
                assert (await client.post(URL, json=valid)).status_code == 204

    asyncio.run(exercise())
    rows = usage_cli.report(db)
    assert [r for r in rows if r["dimension"] == "ci_signal"] == [
        {"dimension": "ci_signal", "label": "detected", "outcome": "", "count": 5}
    ]


def test_invalid_labels_and_empty_sessions(monkeypatch):
    monkeypatch.setenv("OPENPITCH_USAGE", "share")
    monkeypatch.setenv("OPENPITCH_USAGE_URL", URL)
    monkeypatch.setenv("OPENPITCH_USAGE_ROLE", "private@example.org")
    monkeypatch.setenv("OPENPITCH_USAGE_COUNTRY", "ZZ")
    monkeypatch.setenv("OPENPITCH_USAGE_MODE", "free text")
    session = usage.from_environment()
    assert session.labels == {}
    session.finish()
    session = usage.from_environment()
    session.counts["get_metric", "ok"] = 1
    monkeypatch.setenv("OPENPITCH_USAGE_URL", URL.replace("metrics", "other"))
    session.finish()


def test_receiver_validation_separate_rollups_and_retention(tmp_path):
    db = tmp_path / "operator.sqlite3"
    valid = {"v": 1, "calls": {"search": {"ok": 2}}, "country": "DE",
             "role": "analyst", "mode": "scheduled"}

    async def exercise():
        transport = httpx.ASGITransport(app=usage_cli.collector(db))
        async with httpx.AsyncClient(transport=transport, base_url="https://example.org") as client:
            route = "/v1/usage"
            assert (await client.get(route)).status_code == 405
            assert (await client.post(route, content=b"bad")).status_code == 415
            assert (await client.post(route, json={"data": "x" * 2100})).status_code == 413
            for bad in [{"user": "id"}, {"v": True}, {"calls": []}, {"role": "name"},
                        {"calls": {"payload": {"ok": 1}}}, {"country": ["DE"]},
                        {"calls": {"search": {"ok": True}}},
                        {"calls": {"search": {"ok": 10001}}},
                        {"calls": {"search": {"secret": 1}}}]:
                assert (await client.post(route, json=valid | bad)).status_code == 400
            assert not db.exists()
            assert (await client.post(route, json=valid)).status_code == 204
            assert "analyst" not in json.dumps(usage_cli.report(db))
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("INSERT INTO totals VALUES ('2000-01-01','calls','old','ok',1)")
            for _ in range(4):
                assert (await client.post(route, json=valid)).status_code == 204

    asyncio.run(exercise())
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM totals").fetchone()[0] == 6
    totals = {r["label"]: r["count"] for r in usage_cli.report(db)}
    assert totals == {"search": 10, "active": 5, "with_success": 5,
                      "DE": 5, "analyst": 5, "scheduled": 5}
