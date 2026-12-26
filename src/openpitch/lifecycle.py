"""Independently reviewed lifecycle overlay. Never modify raw metric receipts.

Only confirmed closed listings/whole-issuer exits and explicit review holds
exclude a company. Pending deals and asset/minority transactions do not.
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .company_identity import company_host, resolve_alias
from .models import Company

_EXIT = {"listing", "whole_issuer_acquisition", "whole_issuer_combination"}


@lru_cache(maxsize=4)
def _read(path: Path, stamp: int) -> dict:
    raw = yaml.safe_load(path.read_text()) or {}
    rows = raw.get("companies", {})
    for cid, row in rows.items():
        if not isinstance(row, dict) or row.get("state") not in (
            "announced", "closed", "withdrawn", "review_required"
        ) or not row.get("finding") or not row.get("sources") or any(
            not isinstance(url, str) or urlsplit(url).scheme != "https" or not urlsplit(url).hostname for url in row["sources"]
        ):
            raise ValueError(f"Invalid lifecycle receipt: {cid}")
        for key in ("effective_date", "announcement_date"):
            if key in row and not isinstance(row[key], date):
                raise ValueError(f"Invalid lifecycle date: {cid}/{key}")
        if row.get("state") == "closed" and row.get("event_type") not in _EXIT | {"minority_investment", "asset_sale"}:
            raise ValueError(f"Unknown closed event type: {cid}")
        if row.get("withhold_metrics") and (not isinstance(row["withhold_metrics"], list) or
                                            any(m != "valuation" for m in row["withhold_metrics"])):
            raise ValueError(f"Unsupported lifecycle metric hold: {cid}")
        if row.get("event_type") == "listing" and row.get("state") == "closed" and (
            not row.get("exchange") or not row.get("ticker")
        ):
            raise ValueError(f"Listing receipt lacks exchange/ticker: {cid}")
    return rows


def registry() -> dict:
    from .config import _config_file

    path = _config_file("lifecycle_review.yaml")
    return _read(path, path.stat().st_mtime_ns) if path.exists() else {}


def issuer_lifecycle(cid: str, website: str | None = None) -> dict | None:
    from .config import load_issuer_aliases

    rows = registry()
    canonical = resolve_alias(cid, load_issuer_aliases())
    row = rows.get(canonical) or rows.get(cid)
    if not row and (host := company_host(website)):
        matches = [r for r in rows.values() if host in r.get("domains", [])]
        if len(matches) == 1:
            row = matches[0]
    if row is None:
        return None
    return {k: v.isoformat() if isinstance(v, date) else v for k, v in row.items()}


def info(company: Company) -> dict | None:
    if company.listing:
        listing = company.listing
        return {"event_type": "listing", "state": "closed",
                "exchange": listing.exchange, "ticker": listing.ticker,
                "effective_date": listing.trading_since.isoformat(),
                "finding": "Listed issuer; historical private-company data only.",
                "sources": [str(listing.source_url)]}
    return issuer_lifecycle(company.id, company.website)


def excluded(row: dict | None) -> bool:
    return bool(row and (row["state"] == "review_required" or (
        row["state"] == "closed" and row.get("event_type") in _EXIT)))


def eligible(company: Company) -> bool:
    return not excluded(info(company))


def eligible_candidate(cid: str, website: str | None = None) -> bool:
    return not excluded(issuer_lifecycle(cid, website))


def review_signals(company: Company, claims) -> list[dict]:
    """Receipt-backed leads for review, not assertions that a transaction closed.

    Match the issuer as the subject of a completed event phrase; avoid generic
    acquisition terms, proposed IPOs, investments and asset-sale mentions.
    """
    import re

    record = info(company)
    if excluded(record):
        return []
    # Announcements and non-exit events remain eligible. Continue watching for
    # later receipts; skip already reviewed sources and pre-event evidence.
    reviewed_sources = set((record or {}).get("sources", []))
    reviewed_date = max((record or {}).get("announcement_date", ""),
                        (record or {}).get("effective_date", ""))
    names = [company.name, *company.aliases]
    # Do not use tiny, collision-prone names automatically.
    names = [re.escape(n) for n in names if len(n) >= 4 and n.strip()]
    if not names:
        return []
    subject = r"(?<!\w)(?:" + "|".join(names) + r")(?!\w)"
    pattern = re.compile(subject + r"\s+(?:has\s+)?(?:went public|began trading|started trading|"
                         r"completed its ipo|was acquired by|has been acquired by|merged into|"
                         r"became a wholly owned subsidiary)", re.I)
    # Broader exact issuer + completed-event headline candidates stay review-only.
    # This catches titles where the grammatical subject is an acquirer.
    completed = re.compile(r"\b(?:ipo priced|priced (?:its |the )?ipo|listing completed|"
                           r"acquisition completed|completed (?:the |its )?acquisition|"
                           r"acquired by|acquires|acquired|bought|merged|went public|"
                           r"began trading|listed on)\b", re.I)
    pending = re.compile(r"\b(?:plans?|proposed|will|expects?|agreed|agreement|in talks|"
                         r"minority|select(?:ed)? assets|asset sale|pre-ipo)\b", re.I)
    seen = set()
    signals = []
    for claim in claims:
        source = claim.source
        if (not source.url or source.url in seen or source.url in reviewed_sources
                or not source.published_at
                or (reviewed_date and source.published_at.isoformat() <= reviewed_date)):
            continue
        phrase = f"{source.name} {claim.raw_text}"
        if not pattern.search(phrase) and not (
            re.search(subject, phrase, re.I) and completed.search(phrase) and not pending.search(phrase)
        ):
            continue
        seen.add(source.url)
        signals.append({"claim_id": claim.id, "source_url": source.url,
                        "source_date": source.published_at.isoformat()})
    return signals

def metric_held(company: Company, metric: str) -> bool:
    """An explicit review hold, distinct from the numerical plausibility gate."""
    row = info(company) or {}
    return metric in row.get("withhold_metrics", ())
