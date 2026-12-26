"""Operator-only daily aggregates; no raw event, URL, IP, UA or referrer collection."""
from __future__ import annotations

import argparse
import json
import os
import re
import urllib.error
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

HOST = "getopenpitch.com"
CF_URL = "https://api.cloudflare.com/client/v4/graphql"
GH_URL = "https://api.github.com"
PYPI_URL = "https://pypistats.org/api/packages/openpitch-mcp/overall?mirrors=false"
# Explicit, non-exhaustive list from Cloudflare's AI Crawl Control bot reference.
# Distinguish AI user agents from ordinary search engine crawlers.
AI_AGENTS = (
    "GPTBot", "ChatGPT-User", "OAI-SearchBot", "ClaudeBot", "Claude-SearchBot",
    "Claude-User", "PerplexityBot", "Perplexity-User", "Google-CloudVertexBot",
    "Bytespider", "CCBot", "meta-externalagent", "meta-externalfetcher", "FacebookBot",
    "Applebot", "Amazonbot", "DuckAssistBot", "MistralAI-User",
)


class Unavailable(Exception):
    """Only fixed diagnostic codes, never response text."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward credentials to even a redirected API endpoint.


def fetch(url, token=None, payload=None):
    headers = {"Accept": "application/json", "User-Agent": "openpitch-analytics-snapshot"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if url.startswith(GH_URL + "/"):
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    request = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
            raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise Unavailable("oversized_response")
        result = json.loads(raw)
    except urllib.error.HTTPError as exc:
        raise Unavailable(f"http_{exc.code}") from None
    except (OSError, ValueError):
        raise Unavailable("network_or_json_error") from None
    if not isinstance(result, dict):
        raise Unavailable("invalid_response")
    return result


def quoted(value):
    return json.dumps(value)


def start_end(day):
    return f"{day}T00:00:00Z", f"{day + timedelta(days=1)}T00:00:00Z"


def base_filter(day):
    start, end = start_end(day)
    return f"datetime_geq: {quoted(start)}, datetime_lt: {quoted(end)}"


def zone_query(zone, day, crawler=False):
    filters = base_filter(day) + (
        f', requestSource: "eyeball", clientRequestHTTPHost: "{HOST}"'
    )
    if crawler:
        patterns = ", ".join("{userAgent_like: " + quoted("%" + s + "%") + "}"
                             for s in AI_AGENTS)
        filters += f", OR: [{patterns}]"
    return (
        "{ viewer { zones(filter: {zoneTag: " + quoted(zone) + "}) { "
        "httpRequestsAdaptiveGroups(limit: 1, filter: {" + filters + "}) { count } } } }"
    )


def rum_query(account, site, day):
    filters = base_filter(day) + (
        f', siteTag: {quoted(site)}, requestHost: "{HOST}", bot: 0'
    )
    return (
        "{ viewer { accounts(filter: {accountTag: " + quoted(account) + "}) { "
        "rumPageloadEventsAdaptiveGroups(limit: 1, filter: {" + filters
        + "}) { count sum { visits } } } } }"
    )


def read_id(name):
    value = os.environ.get(name, "")
    if not value:
        raise Unavailable("missing_configuration")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", value):
        raise Unavailable("invalid_configuration")
    return value


def read_token(name):
    token = os.environ.get(name)
    if not token:
        raise Unavailable("missing_configuration")
    return token


def aggregate(query, token, scope, dataset):
    data = fetch(CF_URL, token, {"query": query})
    if data.get("errors"):
        raise Unavailable("graphql_error")
    try:
        resources = data["data"]["viewer"][scope]
        if len(resources) != 1:
            raise Unavailable("resource_unavailable")
        rows = resources[0][dataset]
    except (KeyError, TypeError):
        raise Unavailable("invalid_response") from None
    if not isinstance(rows, list) or len(rows) > 1:
        raise Unavailable("invalid_response")
    # Empty data is not proof of no traffic; beacon/configuration/retention can
    # cause this too. Keep the distinction rather than writing a fabricated 0.
    if not rows:
        raise Unavailable("no_data")
    if not isinstance(rows[0], dict):
        raise Unavailable("invalid_response")
    return rows[0]


def number(obj, key):
    val = obj.get(key) if isinstance(obj, dict) else None
    if type(val) is not int or val < 0:
        raise Unavailable("invalid_metric")
    return val


def snapshot(day, source, metric_keys, reader, *, estimate=False):
    start, end = start_end(day)
    row = {"version": 1, "date": day.isoformat(), "source": source,
           "window_start": start, "window_end_exclusive": end,
           "sampled_estimate": estimate}
    try:
        row["metrics"] = reader()
        row["status"] = "ok"
    except Unavailable as exc:
        row.update(status="unavailable", reason=str(exc),
                   metrics=dict.fromkeys(metric_keys))
    return row


def edge(day, crawler=False):
    dataset = "httpRequestsAdaptiveGroups"
    row = aggregate(
        zone_query(read_id("OPENPITCH_CF_ZONE_ID"), day, crawler),
        read_token("OPENPITCH_CF_ZONE_ANALYTICS_TOKEN"),
        "zones", dataset,
    )
    return {"requests": number(row, "count")}


def web(day):
    row = aggregate(
        rum_query(read_id("OPENPITCH_CF_ACCOUNT_ID"), read_id("OPENPITCH_CF_RUM_SITE_TAG"), day),
        read_token("OPENPITCH_CF_ACCOUNT_ANALYTICS_TOKEN"),
        "accounts", "rumPageloadEventsAdaptiveGroups",
    )
    return {"page_views": number(row, "count"), "visits": number(row.get("sum"), "visits")}


def github_repo():
    name = os.environ.get("GITHUB_REPOSITORY", "Avierovich/openpitch")
    # This operator job is for OpenPitch alone; do not collect other repos accidentally.
    if name.lower() != "avierovich/openpitch":
        raise Unavailable("invalid_configuration")
    return f"{GH_URL}/repos/Avierovich/openpitch"


def github_traffic_rows(day, today, kind):
    """One request, import a bounded 14-day provider window allowing reporting lag."""
    source = f"github_repo_{kind}"
    keys = ("count", "uniques")
    earliest = today - timedelta(days=16)  # 14 reported days plus up to two days of lag

    def unavailable(reason):
        raise Unavailable(reason)

    try:
        token = os.environ.get("OPENPITCH_TRAFFIC_TOKEN") or os.environ.get("GH_TOKEN")
        if not token:
            raise Unavailable("missing_configuration")
        response = fetch(f"{github_repo()}/traffic/{kind}?per=day", token)
        rows = response.get(kind)
        if not isinstance(rows, list):
            raise Unavailable("invalid_response")
    except Unavailable as exc:
        # Never turn a failed provider request into 14 unavailable days.
        reason = str(exc)
        return [snapshot(day, source, keys, lambda: unavailable(reason))]

    dated = {}
    for row in rows:
        timestamp = row.get("timestamp") if isinstance(row, dict) else None
        if not isinstance(timestamp, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T00:00:00Z", timestamp
        ):
            # Do not coerce malformed, non-UTC or partial-day timestamps.
            continue
        try:
            recorded = date.fromisoformat(timestamp[:10])
        except ValueError:
            continue
        if earliest <= recorded < today:
            dated.setdefault(recorded, []).append(row)

    # Anchor the provider's 14-day window to its newest explicit complete
    # date rather than today's clock. Guard against oversized/old responses:
    # retain at most 14 calendar dates and never go back more than 16 days.
    if dated:
        earliest = max(earliest, max(dated) - timedelta(days=13))
        dated = {recorded: rows for recorded, rows in dated.items() if recorded >= earliest}

    def metrics(recorded):
        matching = dated.get(recorded, [])
        if not matching:
            raise Unavailable("no_data" if earliest <= recorded < today else "outside_retention")
        if len(matching) != 1:
            raise Unavailable("duplicate_date")
        result = {key: number(matching[0], key) for key in keys}
        if result["uniques"] > result["count"]:
            raise Unavailable("invalid_metric")
        return result

    # Only report an absent date for the originally requested day. Other missing
    # historical dates remain gaps until GitHub explicitly returns a dated row.
    return [snapshot(recorded, source, keys, lambda: metrics(recorded))
            for recorded in sorted(set(dated) | {day})]


def pypi_daily(day):
    response = fetch(PYPI_URL)
    if response.get("package") != "openpitch-mcp" or response.get("type") != "overall_downloads":
        raise Unavailable("invalid_response")
    rows = response.get("data")
    if not isinstance(rows, list):
        raise Unavailable("invalid_response")
    matches = [r for r in rows if isinstance(r, dict)
               and r.get("date") == day.isoformat()
               and r.get("category") == "without_mirrors"]
    if not matches:
        raise Unavailable("no_data")
    if len(matches) != 1:
        raise Unavailable("invalid_response")
    return {"downloads_without_mirrors": number(matches[0], "downloads")}


def github_metadata():
    response = fetch(github_repo(), os.environ.get("GH_TOKEN"))
    return {"stars": number(response, "stargazers_count"),
            "forks": number(response, "forks_count"),
            "watchers": number(response, "subscribers_count")}


def upsert(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    if path.exists():
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    same = [r for r in rows if r.get("date") == row["date"] and r.get("source") == row["source"]]
    # If a rerun fails, preserve the successful prior sample. Never overwrite it
    # with an unavailable row and never append duplicate day/source records.
    if row["status"] != "ok" and any(r.get("status") == "ok" for r in same):
        return
    rows = [r for r in rows if r not in same] + [row]
    rows.sort(key=lambda r: (r["date"], r.get("source", "")))
    temp = path.with_suffix(".tmp")
    temp.write_text("".join(json.dumps(r, separators=(",", ":"), sort_keys=True) + "\n"
                            for r in rows))
    temp.replace(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    today = datetime.now(UTC).date()
    parser.add_argument("--day", type=date.fromisoformat, default=today - timedelta(days=1))
    parser.add_argument("--output", type=Path, default=Path("data/traffic"))
    parser.add_argument("--skip-pypi", action="store_true",
                        help="skip the public PyPI Stats request (e.g. offline smoke test)")
    args = parser.parse_args(argv)
    if args.day >= today:
        parser.error("use a completed UTC day")
    entries = [
        ("cloudflare_edge.jsonl", "cloudflare_edge_requests", ("requests",),
         lambda: edge(args.day), True),
        ("cloudflare_ai.jsonl", "cloudflare_ai_user_agent_requests", ("requests",),
         lambda: edge(args.day, True), True),
        ("cloudflare_web.jsonl", "cloudflare_browser_beacons", ("page_views", "visits"),
         lambda: web(args.day), True),
    ]
    if not args.skip_pypi:
        entries.append(("pypi.jsonl", "pypi_package_downloads",
                        ("downloads_without_mirrors",), lambda: pypi_daily(args.day), False))
    for filename, source, keys, reader, estimate in entries:
        row = snapshot(args.day, source, keys, reader, estimate=estimate)
        upsert(args.output / filename, row)
        print(f"{source}: {row['status']}" + (f" ({row['reason']})" if "reason" in row else ""))
    for kind in ("views", "clones"):
        rows = github_traffic_rows(args.day, today, kind)
        for row in rows:
            upsert(args.output / "github.jsonl", row)
        ok = sum(row["status"] == "ok" for row in rows)
        target = next(row for row in rows if row["date"] == args.day.isoformat())
        print(f"github_repo_{kind}: {ok} dated observations; requested day: {target['status']}"
              + (f" ({target['reason']})" if "reason" in target else ""))
    # Repo metadata is a point-in-time observation, not yesterday's traffic.
    if args.day == today - timedelta(days=1):
        row = snapshot(today, "github_repo_metadata", ("stars", "forks", "watchers"),
                       github_metadata)
        for key in ("window_start", "window_end_exclusive"):
            del row[key]
        row["observed_at"] = datetime.now(UTC).isoformat()
        upsert(args.output / "github.jsonl", row)
        print(f"github_repo_metadata: {row['status']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
