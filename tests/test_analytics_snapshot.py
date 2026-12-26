import importlib.util
import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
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
    calls = []

    def mock(url, token):
        calls.append(url)
        assert url.endswith("/traffic/views?per=day")
        assert token == "fixture_token"
        return {"count": 987, "uniques": 99, "views": [
            {"timestamp": "2026-12-24T00:00:00Z", "count": 10, "uniques": 3},
            {"timestamp": "2026-12-23T00:00:00Z", "count": 1, "uniques": 1}]}

    monkeypatch.setattr(s, "fetch", mock)
    rows = s.github_traffic_rows(date(2026, 12, 25), date(2026, 12, 26), "views")
    assert len(calls) == 1
    assert [(row["date"], row["status"], row["metrics"]) for row in rows] == [
        ("2026-12-23", "ok", {"count": 1, "uniques": 1}),
        ("2026-12-24", "ok", {"count": 10, "uniques": 3}),
        ("2026-12-25", "unavailable", {"count": None, "uniques": None}),
    ]
    assert rows[-1]["reason"] == "no_data"


def test_github_bounds_non_utc_duplicate_and_invalid_metrics(monkeypatch, credentials):
    def row(ts, count=3, uniques=2):
        return {"timestamp": ts, "count": count, "uniques": uniques}
    monkeypatch.setattr(s, "fetch", lambda *args: {"views": [
        row("2026-12-09T00:00:00Z"),  # exceeds maximum age
        row("2026-12-11T00:00:00Z"),  # oldest in lagged 14-day provider window
        row("2026-12-25T00:00:00+04:00"),  # does not provide the requested UTC date
        row("2026-12-24T00:00:00Z"),  # latest explicit completed provider day
        row("2026-12-10T00:00:00Z"),  # too old relative to latest
        row("2026-12-12T00:00:00Z", 0, 0),
        row("2026-12-13T00:00:00+04:00"),
        row("2026-12-14T01:00:00Z"),
        row("2026-12-15T00:00:00Z"), row("2026-12-15T00:00:00Z"),
        row("2026-12-16T00:00:00Z", 1, 2),
        row("2026-12-17T00:00:00Z", False, 0),
        row("2026-12-26T00:00:00Z"),  # partial current day
        row("2026-12-27T00:00:00Z"), row("2026-12-99T00:00:00Z"), {},
    ]})
    rows = {r["date"]: r for r in s.github_traffic_rows(
        date(2026, 12, 25), date(2026, 12, 26), "views")}
    assert set(rows) == {"2026-12-11", "2026-12-12", "2026-12-15", "2026-12-16",
                         "2026-12-17", "2026-12-24", "2026-12-25"}
    assert rows["2026-12-12"]["metrics"] == {"count": 0, "uniques": 0}
    assert rows["2026-12-15"]["reason"] == "duplicate_date"
    assert rows["2026-12-16"]["reason"] == rows["2026-12-17"]["reason"] == "invalid_metric"
    assert rows["2026-12-25"]["reason"] == "no_data"


def test_github_provider_window_caps_excessive_rows(monkeypatch, credentials):
    today = date(2026, 12, 26)
    all_rows = [{"timestamp": s.start_end(today - timedelta(days=i))[0],
                 "count": 2, "uniques": 1} for i in range(1, 18)]
    monkeypatch.setattr(s, "fetch", lambda *args: {"clones": all_rows})
    rows = s.github_traffic_rows(today - timedelta(days=1), today, "clones")
    assert len(rows) == 14
    assert rows[0]["date"] == "2026-12-12"
    assert rows[-1]["date"] == "2026-12-25"


def test_github_late_arrival_and_rerun_failure_preserve_success(tmp_path, monkeypatch, credentials):
    path = tmp_path / "github.jsonl"
    today = date(2026, 12, 26)
    target = today - timedelta(days=1)
    responses = iter([
        {"clones": [{"timestamp": "2026-12-24T00:00:00Z", "count": 5, "uniques": 4}]},
        {"clones": [{"timestamp": "2026-12-24T00:00:00Z", "count": 5, "uniques": 4},
                    {"timestamp": "2026-12-25T00:00:00Z", "count": 8, "uniques": 6}]},
        {"clones": [{"timestamp": "2026-12-24T00:00:00Z", "count": 5, "uniques": 4},
                    {"timestamp": "2026-12-25T00:00:00Z", "count": 8, "uniques": 6}]},
    ])
    monkeypatch.setattr(s, "fetch", lambda *args: next(responses))
    for _ in range(3):
        for row in s.github_traffic_rows(target, today, "clones"):
            s.upsert(path, row)
    original = path.read_text()
    assert len(original.splitlines()) == 2
    assert json.loads(original.splitlines()[-1])["metrics"] == {"count": 8, "uniques": 6}

    def failure(*_):
        raise s.Unavailable("http_403")

    monkeypatch.setattr(s, "fetch", failure)
    for row in s.github_traffic_rows(target, today, "clones"):
        s.upsert(path, row)
    assert path.read_text() == original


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
    run_day = datetime.now(UTC).date() - timedelta(days=2)
    github_requests = []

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
                "date": run_day.isoformat(), "category": "without_mirrors", "downloads": 50}]}
        github_requests.append(url)
        kind = url.split("/")[-1].split("?")[0]
        return {kind: [{"timestamp": f"{run_day}T00:00:00Z", "count": 12, "uniques": 8}]}
    monkeypatch.setattr(s, "fetch", mock)
    for _ in range(2):
        assert s.main(["--day", run_day.isoformat(), "--output", str(tmp_path)]) == 0
    assert len(github_requests) == 4  # two per run, independent of row count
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
