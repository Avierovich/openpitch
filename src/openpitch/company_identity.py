"""Conservative identity keys for discovery and non-destructive ranking."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_SHARED = {"github.com", "github.io", "linkedin.com", "notion.site", "substack.com",
           "medium.com", "x.com", "twitter.com", "crunchbase.com", "pages.dev",
           "vercel.app", "netlify.app", "wordpress.com", "webflow.io", "sites.google.com",
           "google.com", "producthunt.com", "ycombinator.com"}
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24}")


def company_host(value: str | None) -> str | None:
    """An exact company hostname, not a guessed correction of junk metadata."""
    if not value:
        return None
    tokens = value.strip().strip(",").split(maxsplit=1)
    if not tokens:
        return None
    value = tokens[0]
    try:
        host = urlsplit(value if "://" in value or value.startswith("//") else "//" + value).hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.removeprefix("www.").rstrip(".")
    if not _HOST.fullmatch(host) or any(host == s or host.endswith("." + s) for s in _SHARED):
        return None
    return host


def canonical_ranking(companies, aliases: dict[str, str]):
    """Return one record per issuer without editing or merging any stored claims."""
    groups: dict[str, list] = {}
    preferred = set(aliases.values())
    by_id = {c.id: c for c in companies}
    host_to_id = {}
    for c in companies:
        host = company_host(c.website)
        if host and c.id not in aliases:
            old = host_to_id.get(host)
            if old is None or (c.id not in preferred, c.id) < (old not in preferred, old):
                host_to_id[host] = c.id
    for c in companies:
        cid = aliases.get(c.id, c.id)
        canonical = by_id.get(cid, c)
        # A reviewed alias overrides its own (often stale/garbled) website.
        host = company_host(canonical.website) if cid in by_id else None
        key = host_to_id.get(host, cid) if host else cid
        groups.setdefault(key, []).append(c)
    return [min(group, key=lambda c: (
        c.listing is None, c.id not in preferred, c.id in aliases,
        -len(c.metrics), c.id,
    )) for group in groups.values()]
