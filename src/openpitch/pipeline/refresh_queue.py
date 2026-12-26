"""Reserve refresh slots for fresh funding news, the public leaders and the backlog."""

from __future__ import annotations

from collections import deque
from datetime import date, timedelta

import yaml

from ..company_identity import resolve_alias
from ..config import load_issuer_aliases
from ..store import issuer_redirects
from ..paths import config_dir


def refresh_order(watchlist: list[dict], *, as_of: date, load_company) -> list[dict]:
    path = config_dir() / "discovered.yaml"
    doc = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
    hints = doc.get("refresh_hints") or {}
    cutoff = (as_of - timedelta(days=14)).isoformat()
    aliases = {**issuer_redirects(reviewed=load_issuer_aliases()), **load_issuer_aliases()}
    news, leaders, backlog = [], [], []
    available = {row["id"] for row in watchlist}
    # Reuse any recent signal already tied to a retired alias.
    combined_hints = dict(hints)
    for cid, hint in hints.items():
        target = resolve_alias(cid, aliases)
        if hint.get("date", "") > combined_hints.get(target, {}).get("date", ""):
            combined_hints[target] = hint
    for meta in watchlist:
        cid = meta["id"]
        if cid in aliases and resolve_alias(cid, aliases) in available:
            continue
        profile = load_company(cid)
        last = str(profile.last_updated) if profile and profile.last_updated else ""
        heard = combined_hints.get(cid, {}).get("date", "")
        if cutoff <= heard <= as_of.isoformat() and last < heard:
            news.append((heard, cid, meta))
        elif profile and profile.in_universe:
            leaders.append((last, cid, meta))
        else:
            backlog.append((last, cid, meta))
    fast = deque(sorted(news, key=lambda row: (row[0], row[1]), reverse=True))
    head = deque(sorted(leaders))
    tail = deque(sorted(backlog))
    order = []
    while fast or head or tail:
        for lane in (fast, head, head, tail):
            if lane:
                order.append(lane.popleft()[2])
    return order
