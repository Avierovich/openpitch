"""Targeted article source — full-body news fetch for gap-fill (NOT in ADAPTERS).

Google News RSS links are JS-redirect stubs whose bodies can't be fetched, so the
regular news adapter is headline-only. When a company's headline metrics have a gap
(funding known, valuation missing), this module runs a targeted Bing News RSS query —
Bing's `apiclick` links carry the REAL publisher URL in the `url=` param — fetches a
few article bodies, and hands them to extraction. Bounded and polite per DATA-POLICY:
one RSS GET + ≤3 article GETs per gap company per run.

`build_query_url`, `publisher_url`, and `parse_feed` are pure; fetchers do network.
"""

from __future__ import annotations

import hashlib
import urllib.parse

from .base import RawItem, parse_date
from .company_site import extract_text
from .news import entity_mismatch, rank_items
from ...models import Company, SourceType
from ...company_identity import source_domain

BING_NEWS_RSS = "https://www.bing.com/news/search"
ARR_TERMS = 'ARR OR "annual recurring revenue"'
TOTAL_FUNDING_TERMS = '"total funding" OR "raised to date" OR "total capital raised"'
ROUND_TERMS = '"financing round" OR "funding round" OR "Series"'
VALUATION_TERMS = 'valuation OR "valued at" OR "post-money"'
# Descriptive bot-compat UA (DATA-POLICY): names the bot; bare library UAs get blocked.
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; OpenPitch/0.1)"}
BODY_CAP = 6000


def build_query_url(name: str, terms: str = VALUATION_TERMS, *, issuer: str | None = None) -> str:
    q = f'"{name}" ({terms})'
    if issuer:
        q = f"site:{issuer} " + q
    return f"{BING_NEWS_RSS}?" + urllib.parse.urlencode({"q": q, "format": "rss"})


def publisher_url(link: str | None) -> str | None:
    """Unwrap Bing's apiclick redirect to the real publisher URL; passthrough otherwise."""
    if not link:
        return None
    parts = urllib.parse.urlparse(link)
    if parts.netloc.endswith("bing.com"):
        target = urllib.parse.parse_qs(parts.query).get("url", [None])[0]
        return target or None
    return link


def parse_feed(parsed, company: Company) -> list[RawItem]:
    """Pure: Bing RSS -> RawItems with real publisher URLs.

    Entity mismatches are HARD-filtered here (unlike the ranking-only demotion in
    news.py) because every surviving candidate costs a real article fetch.
    """
    items: list[RawItem] = []
    seen: set[str] = set()
    for entry in getattr(parsed, "entries", []):
        url = publisher_url(entry.get("link"))
        title = entry.get("title") or ""
        if not url or url in seen or entity_mismatch(title, company.name, company.aliases):
            continue
        seen.add(url)
        source_name = ((entry.get("source", {}) or {}).get("title")
                       or urllib.parse.urlparse(url).netloc.removeprefix("www."))
        snippet = extract_text(entry.get("summary", ""), limit=300)
        items.append(RawItem(
            company_id=company.id,
            source_type=SourceType.NEWS,
            source_name=source_name,
            title=title,
            text=f"{title}. {snippet}" if snippet else title,
            url=url,
            published_at=parse_date(entry.get("published")),
            # Hash on url|title, NOT text: article bodies churn (ads/js remnants) and
            # would defeat the extraction cache. Immutable-article assumption;
            # --no-cache is the escape hatch.
            content_hash=hashlib.sha256(f"{url}|{title}".encode()).hexdigest()[:16],
        ))
    return items


def issuer_url(url: str | None, domain: str | None) -> bool:
    if not url or not domain:
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        return (parts.scheme == "https" and parts.username is None and parts.password is None
                and parts.port in (None, 443) and (host == domain or host.endswith("." + domain)))
    except ValueError:
        return False


def official_first(items: list[RawItem], company: Company) -> list[RawItem]:
    """Prioritize issuer-domain results already in the search, without extra requests."""
    domain = source_domain(company.website)

    def official(item):
        return issuer_url(item.url, domain)

    return sorted(items, key=lambda item: not official(item))


def fetch_candidates(company: Company, *, client=None, limit: int = 6,
                     terms: str = VALUATION_TERMS, issuer_only: bool = False) -> list[RawItem]:
    """One Bing RSS GET -> ranked candidate articles (no bodies yet)."""
    import feedparser
    import httpx

    domain = source_domain(company.website) if issuer_only else None
    if issuer_only and not domain:
        return []
    owns = client is None
    client = client or httpx.Client(timeout=6.0, follow_redirects=True)
    try:
        resp = client.get(build_query_url(company.name, terms, issuer=domain), headers=HEADERS)
        resp.raise_for_status()
        cands = parse_feed(feedparser.parse(resp.content), company)
        if issuer_only:
            cands = [it for it in cands if issuer_url(it.url, domain)]
            for it in cands:
                it.source_type = SourceType.WEB
                it.source_name = company.name
        ranked = rank_items(cands, company)
        return official_first(ranked, company)[:limit]
    finally:
        if owns:
            client.close()


def fetch_bodies(items: list[RawItem], *, client=None, limit: int = 3,
                 cap: int = BODY_CAP, issuer: str | None = None) -> list[RawItem]:
    """Fetch article bodies for the first `limit` items; failures are dropped
    (and deliberately NOT cached) so they retry on the next run."""
    import httpx

    owns = client is None
    client = client or httpx.Client(timeout=6.0, follow_redirects=not bool(issuer))
    out: list[RawItem] = []
    try:
        for it in items[:limit]:
            try:
                if issuer and not issuer_url(it.url, issuer):
                    continue
                if issuer:
                    resp = client.get(it.url, headers=HEADERS, follow_redirects=False)
                    if not issuer_url(str(resp.url), issuer):
                        continue
                else:
                    resp = client.get(it.url, headers=HEADERS)
                if resp.status_code != 200 or not resp.text:
                    continue
                it.text = f"{it.title}. {extract_text(resp.text, limit=cap)}"
                out.append(it)
            except Exception:  # noqa: BLE001 — one article failing must not abort gap-fill
                continue
    finally:
        if owns:
            client.close()
    return out
