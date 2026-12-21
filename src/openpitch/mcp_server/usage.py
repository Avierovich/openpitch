"""Opt-in counters for completed MCP handlers. Never serialize calls or tool results."""

from __future__ import annotations

import os
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path
from threading import Lock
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
    return Session(dest, labels)


class Session:
    """One bounded batch per active server process, flushed once on clean exit."""

    def __init__(self, destination: str, labels: dict):
        self.destination = destination
        self.labels = labels
        self.counts = Counter()
        self.lock = Lock()
        self.closed = False

    def wrap(self, fn):
        name = fn.__name__
        if name not in TOOLS:
            return fn

        @wraps(fn)
        def measured(*args, **kwargs):
            outcome = "error"
            try:
                result = fn(*args, **kwargs)
                status = result.get("status") if isinstance(result, dict) else None
                if isinstance(status, str) and status in OUTCOMES:
                    outcome = status
                return result
            finally:
                with self.lock:
                    key = (name, outcome)
                    self.counts[key] = min(MAX_COUNT, self.counts[key] + 1)

        return measured

    def finish(self):
        try:
            with self.lock:
                if self.closed or not self.counts:
                    return
                self.closed = True
                calls = {}
                for (name, outcome), n in self.counts.items():
                    calls.setdefault(name, {})[outcome] = n
            # Changing or withdrawing consent discards this batch.
            current = from_environment()
            if (current is None or current.destination != self.destination
                    or current.labels != self.labels):
                return
            payload = {"v": 1, "calls": calls, **self.labels}
            if self.destination == "local":
                add_counts(local_db(), payload)
            else:
                import httpx

                httpx.post(
                    self.destination, json=payload, timeout=1.5, trust_env=False,
                    follow_redirects=False,
                    headers={"User-Agent": "OpenPitch-Usage/1", "X-OpenPitch-Usage": "opt-in-v1"},
                )
        except Exception:
            # Reporting is best effort. No exceptions, retry queue, logs or stdio messages.
            return


def local_db() -> Path:
    return Path.home() / ".local" / "state" / "openpitch" / "usage.sqlite3"


def _validate(data: dict):
    if (not isinstance(data, dict) or type(data.get("v")) is not int or data["v"] != 1
            or data.keys() - {"v", "calls", *DIMENSIONS}):
        raise ValueError("Invalid report schema")
    for key, allowed in DIMENSIONS.items():
        if key in data and (not isinstance(data[key], str) or data[key] not in allowed):
            raise ValueError("Invalid label")
    calls = data.get("calls")
    if not isinstance(calls, dict) or not calls or calls.keys() - TOOLS:
        raise ValueError("Invalid tool")
    for statuses in calls.values():
        if not isinstance(statuses, dict) or not statuses or statuses.keys() - OUTCOMES:
            raise ValueError("Invalid outcome")
        if any(type(n) is not int or not 1 <= n <= MAX_COUNT for n in statuses.values()):
            raise ValueError("Invalid counter")


def add_counts(db: Path, data: dict):
    """Store marginal totals only, not sessions or joint demographic records."""
    _validate(data)
    today = datetime.now(UTC).date()
    rows = [("calls", tool, status, count)
            for tool, statuses in data["calls"].items() for status, count in statuses.items()]
    rows.append(("sessions", "active", "", 1))
    if any(statuses.get("ok") for statuses in data["calls"].values()):
        rows.append(("sessions", "with_success", "", 1))
    for key in DIMENSIONS:
        rows.append((key, data.get(key, "unspecified"), "", 1))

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
