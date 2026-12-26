"""Company-site adapter — hiring/growth signals (FRD §7, leading indicators).

Best-effort: pulls the homepage and a careers page if present. The extractor
later mines these for headcount, customer logos, and (via the careers page)
hiring velocity — used for self-anchored implied-growth signals (FRD §5.5).

`careers_candidates` and `extract_text` are pure; `fetch` does network.
"""

from __future__ import annotations

import re

from .base import RawItem
from ...models import Company, SourceType
from ...company_identity import source_domain

CAREERS_PATHS = ("/careers", "/jobs", "/about", "/company")
# Script/style BODIES must go before tag-stripping, or their JS/CSS text survives
# as garbage prose and crowds real content out of the char budget.
_SCRIPT_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def careers_candidates(domain: str) -> list[str]:
    domain = source_domain(domain)
    if not domain:
        return []
    base = f"https://{domain}"
    return [base, *[f"{base}{p}" for p in CAREERS_PATHS]]


def extract_text(html: str, *, limit: int = 4000) -> str:
    """Pure: strip script/style blocks, then tags/whitespace, truncated for the extractor."""
    text = _SCRIPT_RE.sub(" ", html)
    text = _TAG_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    return text[:limit]


def fetch(company: Company, *, client=None) -> list[RawItem]:
    import httpx

    domain = source_domain(company.website)
    if not domain:
        return []
    owns_client = client is None
    client = client or httpx.Client(timeout=6.0, follow_redirects=True)
    items: list[RawItem] = []
    try:
        for url in careers_candidates(domain):
            try:
                resp = client.get(url, headers={"User-Agent": "OpenPitch/0.1"})
                if resp.status_code != 200 or not resp.text:
                    continue
                items.append(
                    RawItem(
                        company_id=company.id,
                        source_type=SourceType.WEB,
                        source_name=domain,
                        title=url,
                        text=extract_text(resp.text),
                        url=url,
                    ).finalize()
                )
            except Exception:  # noqa: BLE001 — one URL failing must not abort the company
                continue
    finally:
        if owns_client:
            client.close()
    return items
