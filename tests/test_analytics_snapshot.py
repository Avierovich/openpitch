import importlib.util
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "snapshot_analytics.py"
spec = importlib.util.spec_from_file_location("snapshot_analytics", SCRIPT)
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)
DAY = date(2026, 12, 24)


@pytest.fixture
def credentials(monkeypatch):
    for key in ["OPENPITCH_CF_ZONE_ID", "OPENPITCH_CF_ACCOUNT_ID", "OPENPITCH_CF_RUM_SITE_TAG"]:
        monkeypatch.setenv(key, "a" * 32)
    for key in ["OPENPITCH_CF_ZONE_ANALYTICS_TOKEN", "OPENPITCH_CF_ACCOUNT_ANALYTICS_TOKEN",
                "OPENPITCH_TRAFFIC_TOKEN"]:
        monkeypatch.setenv(key, "fixture_token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "Avierovich/openpitch")


def test_cloudflare_aggregates_and_query_contract(monkeypatch, credentials):
    queries = []

    def mock(url, token, payload):
        assert url == s.CF_URL
        assert token == "fixture_token"
        query = payload["query"]
        queries.append(query)
        assert "2026-12-24T00:00:00Z" in query
        assert 'datetime_lt: "2026-12-25T00:00:00Z"' in query
        assert "getopenpitch.com" in query
        for unsafe in ("dimensions", "clientIP", "clientRequestPath", "referer"):
            assert unsafe not in query
        if "rumPageload" in query:
            assert "siteTag:" in query and "bot: 0" in query
            return {"data": {"viewer": {"accounts": [{
                "rumPageloadEventsAdaptiveGroups": [{"count": 42, "sum": {"visits": 17}}]
            }]}}}
        return {"data": {"viewer": {"zones": [{"httpRequestsAdaptiveGroups": [{"count": 88}]}]}}}

    monkeypatch.setattr(s, "fetch", mock)
    assert s.edge(DAY) == {"requests": 88}
    assert s.edge(DAY, True) == {"requests": 88}
    assert s.web(DAY) == {"page_views": 42, "visits": 17}
    assert 'requestSource: "eyeball"' in queries[0]
    assert "OR:" not in queries[0]
    assert 'userAgent_like: "%GPTBot%"' in queries[1]
    assert "Googlebot" not in queries[1]


@pytest.mark.parametrize("response,reason", [
    ({"errors": [{"message": "sensitive body"}]}, "graphql_error"),
    ({"data": {"viewer": {"zones": []}}}, "resource_unavailable"),
    ({"data": {"viewer": {"zones": [{"httpRequestsAdaptiveGroups": []}]}}}, "no_data"),
    ({"data": {"viewer": {"zones": [{"httpRequestsAdaptiveGroups": [{"count": False}]}]}}},
     "invalid_metric"),
])
def test_errors_do_not_become_zero(monkeypatch, credentials, response, reason):
    monkeypatch.setattr(s, "fetch", lambda *a: response)
    row = s.snapshot(DAY, "edge", ("requests",), lambda: s.edge(DAY))
    assert row["metrics"]["requests"] is None
    assert row["reason"] == reason
    assert "sensitive" not in json.dumps(row)


def test_zero_is_legitimate_when_explicit(monkeypatch, credentials):
    monkeypatch.setattr(s, "fetch", lambda *a: {
        "data": {"viewer": {"zones": [{"httpRequestsAdaptiveGroups": [{"count": 0}]}]}}})
    row = s.snapshot(DAY, "edge", ("requests",), lambda: s.edge(DAY))
    assert row["status"] == "ok" and row["metrics"] == {"requests": 0}


def test_github_uses_daily_not_rolling(monkeypatch, credentials):
    def mock(url, token):
        assert url.endswith("/traffic/views?per=day")
        assert token == "fixture_token"
        return {"count": 987, "uniques": 99, "views": [
            {"timestamp": "2026-12-24T00:00:00Z", "count": 10, "uniques": 3},
            {"timestamp": "2026-12-25T00:00:00Z", "count": 1, "uniques": 1}]}
    monkeypatch.setattr(s, "fetch", mock)
    assert s.github_daily(DAY, "views") == {"count": 10, "uniques": 3}
    with pytest.raises(s.Unavailable, match="no_data"):
        s.github_daily(date(2026, 12, 22), "views")


def test_idempotency(tmp_path):
    p = tmp_path / "edge.jsonl"
    row = s.snapshot(DAY, "edge", ["requests"], lambda: {"requests": 3})
    s.upsert(p, row)
    s.upsert(p, row)
    bad = dict(row, status="unavailable", metrics={"requests": None})
    s.upsert(p, bad)
    assert p.read_text().count("\n") == 1
    assert json.loads(p.read_text()) == row


def test_cli_without_credentials(tmp_path):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("OPENPITCH_") and k not in {"GH_TOKEN", "GITHUB_TOKEN"}}
    subprocess.run([sys.executable, str(SCRIPT), "--day", DAY.isoformat(), "--output",
                    str(tmp_path), "--skip-pypi"], env=env, check=True, capture_output=True, text=True)
    rows = [json.loads(line) for p in tmp_path.glob("*.jsonl")
            for line in p.read_text().splitlines()]
    assert len(rows) == 5
    assert all(row["status"] == "unavailable" for row in rows)
    assert all(value is None for row in rows for value in row["metrics"].values())


def test_full_run_mocked(tmp_path, monkeypatch, credentials):
    def mock(url, token=None, payload=None):
        if payload:
            if "rumPageload" in payload["query"]:
                return {"data": {"viewer": {"accounts": [{
                    "rumPageloadEventsAdaptiveGroups": [{"count": 20, "sum": {"visits": 18}}]
                }]}}}
            return {"data": {"viewer": {"zones": [{
                "httpRequestsAdaptiveGroups": [{"count": 10}]
            }]}}}
        if url == s.PYPI_URL:
            assert token is None
            return {"package": "openpitch-mcp", "type": "overall_downloads", "data": [{
                "date": DAY.isoformat(), "category": "without_mirrors", "downloads": 50}]}
        kind = url.split("/")[-1].split("?")[0]
        return {kind: [{"timestamp": f"{DAY}T00:00:00Z", "count": 12, "uniques": 8}]}
    monkeypatch.setattr(s, "fetch", mock)
    for _ in range(2):
        assert s.main(["--day", DAY.isoformat(), "--output", str(tmp_path)]) == 0
    rows = [json.loads(line) for p in tmp_path.glob("*.jsonl")
            for line in p.read_text().splitlines()]
    assert len(rows) == 6 and all(row["status"] == "ok" for row in rows)
    assert {row["source"] for row in rows} == {
        "cloudflare_edge_requests", "cloudflare_ai_user_agent_requests",
        "cloudflare_browser_beacons", "github_repo_views", "github_repo_clones",
        "pypi_package_downloads"}

def test_pypi_daily_uses_dated_nonmirror_counts(monkeypatch):
    def mock(url, token=None):
        assert url == s.PYPI_URL and token is None
        return {"package": "openpitch-mcp", "type": "overall_downloads", "data": [
            {"date": DAY.isoformat(), "category": "with_mirrors", "downloads": 999},
            {"date": DAY.isoformat(), "category": "without_mirrors", "downloads": 37},
            {"date": "2026-12-25", "category": "without_mirrors", "downloads": 45}]}
    monkeypatch.setattr(s, "fetch", mock)
    assert s.pypi_daily(DAY) == {"downloads_without_mirrors": 37}
    with pytest.raises(s.Unavailable, match="no_data"):
        s.pypi_daily(date(2026, 12, 22))


def test_pypi_failure_does_not_become_zero(monkeypatch):
    def mock(*_):
        raise s.Unavailable("http_429")
    monkeypatch.setattr(s, "fetch", mock)
    row = s.snapshot(DAY, "pypi", ["downloads_without_mirrors"], lambda: s.pypi_daily(DAY))
    assert row["status"] == "unavailable"
    assert row["metrics"] == {"downloads_without_mirrors": None}
    assert row["reason"] == "http_429"
