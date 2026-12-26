"""Persist bounded per-metric enrichment attempts with transparent cooldowns."""
from datetime import date, timedelta
import json

from ..paths import data_dir
from ..store import _write_json


def load() -> dict:
    path = data_dir() / "cache" / "gap-attempts.json"
    return json.loads(path.read_text()) if path.exists() else {}


def eligible(state: dict, company_id: str, metric: str, as_of: date) -> bool:
    row = state.get(f"{company_id}:{metric}", {})
    return row.get("next_check", "") <= as_of.isoformat()


def record(state: dict, company_id: str, metric: str, as_of: date, outcome: str,
           diagnostics: dict | None = None) -> None:
    key = f"{company_id}:{metric}"
    old = state.get(key, {})
    failures = 0 if outcome == "verified" else int(old.get("consecutive_misses", 0)) + 1
    delay = 90 if outcome == "verified" else min(90, 7 * 2 ** min(failures - 1, 4))
    state[key] = {"last_checked": as_of.isoformat(), "outcome": outcome,
                  "consecutive_misses": failures,
                  "next_check": (as_of + timedelta(days=delay)).isoformat()}
    if diagnostics:
        state[key]["diagnostics"] = diagnostics


def save(state: dict) -> None:
    _write_json(data_dir() / "cache" / "gap-attempts.json", state)
