"""Opt-in counters for completed MCP handlers. Never serialize calls or tool results."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
from collections import Counter
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path
from threading import Event, Lock, Thread, get_ident
from time import perf_counter_ns
from urllib.parse import urlsplit

TOOLS = frozenset({
    "list_companies", "get_company", "get_metric", "get_provenance",
    "compare_companies", "what_moved", "get_events", "search",
})
OUTCOMES = {"ok", "not_found", "withheld", "error"}
ROLES = {"founder", "investor", "analyst", "researcher", "engineer", "journalist",
         "student", "operator", "other"}
MODES = {"manual", "human-directed-agent", "scheduled", "ci", "other"}
# ISO 3166-1 alpha-2. No locale, host name or IP lookup.
COUNTRIES = set("""
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT
BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH
ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT
HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS
LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI
NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG
SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG
UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
""".split())
DIMENSIONS = {"role": ROLES, "country": COUNTRIES, "mode": MODES}
CI_FLAGS = ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "CIRCLECI", "BUILDKITE", "TF_BUILD")
CI_SIGNALS = {"detected", "not_detected"}
LATENCY_MS = {"lt10", "10_99", "100_999", "ge1000"}
DAY_SECONDS = 24 * 60 * 60
MAX_COUNT = 10000


def _destination() -> str | None:
    if os.getenv("DO_NOT_TRACK") or os.getenv("OPENPITCH_NO_TELEMETRY"):
        return None
    mode = os.getenv("OPENPITCH_USAGE")
    if mode == "local":
        return mode
    if mode != "share":
        return None
    url = os.getenv("OPENPITCH_USAGE_URL", "")
    try:
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.hostname and parts.username is None
                and not parts.query and not parts.fragment and parts.path == "/v1/usage"
                and not any(c.isspace() or c == "\\" for c in url)):
            return url
    except ValueError:
        pass
    return None


def from_environment() -> Session | None:
    dest = _destination()
    if dest is None:
        return None
    labels = {}
    for key, choices in DIMENSIONS.items():
        value = os.getenv("OPENPITCH_USAGE_" + key.upper())
        if value in choices:
            labels[key] = value
    if os.getenv("OPENPITCH_USAGE_EXTENDED") == "1":
        # A build environment can still run a human-directed task. Keep mode separate.
        detected = any(os.getenv(key, "").lower() in {"true", "1"} for key in CI_FLAGS)
        labels["ci_signal"] = "detected" if detected else "not_detected"
    return Session(dest, labels)


def _bucket(ns: int) -> str:
    if ns < 10_000_000:
        return "lt10"
    if ns < 100_000_000:
        return "10_99"
    return "100_999" if ns < 1_000_000_000 else "ge1000"


@contextmanager
def _quiet_http():
    # FastMCP enables INFO on the root logger. Suppress the HTTP client's URL
    # summary only for the thread sending this report, not unrelated requests.
    thread = get_ident()
    logger = logging.getLogger("httpx")

    def unrelated(record):
        return record.thread != thread

    logger.addFilter(unrelated)
    try:
        yield
    finally:
        logger.removeFilter(unrelated)


def _diagnostic(destination: str, delivered: bool):
    if os.getenv("OPENPITCH_USAGE_LOG") != "1":
        return
    # Construct a closed record, never interpolate exception text or raw metadata.
    record = {
        "event": "openpitch.usage",
        "destination": "local" if destination == "local" else "https://***/v1/usage",
        "status": "accepted" if delivered else "failed",
    }
    try:
        print(json.dumps(record), file=sys.stderr)
    except Exception:
        pass


class Session:
    """Bounded counters. Only extended sessions can rotate batches before exit."""

    def __init__(self, destination: str, labels: dict):
        self.destination = destination
        self.labels = labels
        self.extended = "ci_signal" in labels
        self.counts = Counter()
        self.latency = Counter()
        self.lock = Lock()
        self.stopped = Event()
        self.worker = None
        self.prior = "none"

    def start(self):
        if self.extended and self.worker is None and not self.stopped.is_set():
            worker = Thread(target=self._daily, name="openpitch-usage", daemon=True)
            try:
                worker.start()
            except RuntimeError:
                return  # Fall back to shutdown-only reporting.
            self.worker = worker

    def _daily(self):
        while not self.stopped.wait(DAY_SECONDS):
            self._flush()

    def wrap(self, fn):
        name = fn.__name__
        if name not in TOOLS:
            return fn

        @wraps(fn)
        def measured(*args, **kwargs):
            outcome = "error"
            start = perf_counter_ns() if self.extended else None
            try:
                result = fn(*args, **kwargs)
                status = result.get("status") if isinstance(result, dict) else None
                if isinstance(status, str) and status in OUTCOMES:
                    outcome = status
                return result
            finally:
                bucket = _bucket(perf_counter_ns() - start) if start is not None else None
                with self.lock:
                    key = (name, outcome)
                    if not self.stopped.is_set() and self.counts[key] < MAX_COUNT:
                        self.counts[key] += 1
                        if bucket is not None:
                            self.latency[name, bucket] += 1

        return measured

    def finish(self):
        self.stopped.set()
        if self.worker is not None:
            self.worker.join()
        self._flush()

    def _flush(self):
        # Swap under lock; tool calls never wait for disk or the receiver.
        with self.lock:
            if not self.counts:
                return
            counts, self.counts = self.counts, Counter()
            latency, self.latency = self.latency, Counter()
        try:
            current = from_environment()
            if (current is None or current.destination != self.destination
                    or current.labels != self.labels):
                self.stopped.set()
                return
            payload = {"v": 1, "calls": _nested(counts)}
            if self.prior == "none":
                payload.update(self.labels)
            if self.extended:
                payload.update(v=2, latency_ms=_nested(latency), prior=self.prior)
            if self.destination == "local":
                add_counts(local_db(), payload)
            else:
                import httpx

                version = payload["v"]
                with _quiet_http():
                    response = httpx.post(
                        self.destination, json=payload, timeout=1.5, trust_env=False,
                        follow_redirects=False,
                        headers={"User-Agent": f"OpenPitch-Usage/{version}",
                                 "X-OpenPitch-Usage": f"opt-in-v{version}"},
                    )
                response.raise_for_status()
        except Exception:
            _diagnostic(self.destination, False)
            return
        if any(status == "ok" for _, status in counts):
            self.prior = "success"
        elif self.prior == "none":
            self.prior = "active"
        _diagnostic(self.destination, True)


def _nested(counts: Counter) -> dict:
    result = {}
    for (name, label), n in counts.items():
        result.setdefault(name, {})[label] = n
    return result


def local_db() -> Path:
    return Path.home() / ".local" / "state" / "openpitch" / "usage.sqlite3"


def _validate(data: dict):
    if (not isinstance(data, dict) or type(data.get("v")) is not int or data["v"] not in (1, 2)):
        raise ValueError("Invalid report version")
    allowed_keys = {"v", "calls", *DIMENSIONS}
    if data["v"] == 2:
        allowed_keys.update({"latency_ms", "prior", "ci_signal"})
        if data.get("prior") not in ("none", "active", "success"):
            raise ValueError("Invalid batch metadata")
        if data["prior"] == "none":
            if not isinstance(data.get("ci_signal"), str) or data["ci_signal"] not in CI_SIGNALS:
                raise ValueError("Invalid CI signal")
        elif data.keys() & {"ci_signal", *DIMENSIONS}:
            raise ValueError("Unexpected labels on a continuation")
    if data.keys() - allowed_keys:
        raise ValueError("Invalid report schema")
    for key, allowed in DIMENSIONS.items():
        if key in data and (not isinstance(data[key], str) or data[key] not in allowed):
            raise ValueError("Invalid label")
    calls = data.get("calls")
    if not isinstance(calls, dict) or not calls or calls.keys() - TOOLS:
        raise ValueError("Invalid tool")
    latency = data.get("latency_ms")
    if data["v"] == 2 and (not isinstance(latency, dict) or latency.keys() != calls.keys()):
        raise ValueError("Missing or extra timings")
    for tool, statuses in calls.items():
        if not isinstance(statuses, dict) or not statuses or statuses.keys() - OUTCOMES:
            raise ValueError("Invalid outcome")
        if any(type(n) is not int or not 1 <= n <= MAX_COUNT for n in statuses.values()):
            raise ValueError("Invalid counter")
        if data["v"] == 2:
            buckets = latency[tool]
            if (not isinstance(buckets, dict) or buckets.keys() - LATENCY_MS
                    or any(type(n) is not int or n < 1 for n in buckets.values())
                    or sum(buckets.values()) != sum(statuses.values())):
                raise ValueError("Invalid timing counts")


def add_counts(db: Path, data: dict):
    """Store marginal totals only, not sessions or joint demographic records."""
    _validate(data)
    today = datetime.now(UTC).date()
    rows = [("calls", tool, status, count)
            for tool, statuses in data["calls"].items() for status, count in statuses.items()]
    rows.extend(("latency_ms", tool, bucket, count)
                for tool, buckets in data.get("latency_ms", {}).items()
                for bucket, count in buckets.items())
    # The client remembers only whether an earlier batch was accepted and
    # whether it contained a success. No session identifier is transmitted.
    prior = data.get("prior", "none")
    if prior == "none":
        rows.append(("sessions", "active", "", 1))
        for key in DIMENSIONS:
            rows.append((key, data.get(key, "unspecified"), "", 1))
        if "ci_signal" in data:
            rows.append(("ci_signal", data["ci_signal"], "", 1))
    if prior != "success" and any(statuses.get("ok") for statuses in data["calls"].values()):
        rows.append(("sessions", "with_success", "", 1))

    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(db, timeout=1)) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS totals (
            day TEXT, dimension TEXT, label TEXT, outcome TEXT, n INTEGER,
            PRIMARY KEY (day, dimension, label, outcome))""")
        conn.execute("DELETE FROM totals WHERE day < ?", ((today - timedelta(days=29)).isoformat(),))
        conn.executemany("""INSERT INTO totals VALUES (?,?,?,?,?)
            ON CONFLICT(day, dimension, label, outcome) DO UPDATE SET n=n+excluded.n""",
                         [(today.isoformat(), *row) for row in rows])
