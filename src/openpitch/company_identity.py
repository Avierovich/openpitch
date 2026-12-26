"""Conservative issuer identity shared by discovery, refresh, ranking and serving.

Raw profiles and source claims remain immutable audit records. The canonical map is
an identity index, not a merger of financial claims. Different valid domains under
the same name are ambiguous unless a reviewed alias proves they are one issuer.
"""

from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import urlsplit

_SHARED = {"github.com", "github.io", "gitlab.com", "gitlab.io", "linkedin.com",
           "notion.site", "substack.com", "medium.com", "x.com", "twitter.com",
           "crunchbase.com", "pages.dev", "vercel.app", "netlify.app", "wordpress.com",
           "webflow.io", "sites.google.com", "google.com", "producthunt.com",
           "ycombinator.com", "huggingface.co", "hf.space", "herokuapp.com",
           "replit.app", "lovable.app", "myshopify.com", "wixsite.com", "linktr.ee"}
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24}")
_DELIMITER = re.compile(r"[\s,|\x22\x27\u2018\u2019\u201c\u201d]", re.UNICODE)


def company_host(value: str | None) -> str | None:
    """Extract a valid exact hostname from bounded metadata, never guess a junk TLD."""
    if not value:
        return None
    value = _DELIMITER.split(value.strip(), maxsplit=1)[0]
    if not value:
        return None
    try:
        host = urlsplit(value if "://" in value or value.startswith("//") else "//" + value).hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.removeprefix("www.").rstrip(".")
    if not _HOST.fullmatch(host) or any(host == s or host.endswith("." + s) for s in _SHARED):
        return None
    parts = host.split(".")
    if len(set(parts)) == 1 or parts[-1] == parts[-2]:
        return None
    return host


def source_domain(value: str | None) -> str | None:
    """Strict crawl boundary; retain malformed input in original profile for review.

    Identity normalization is deliberately more permissive for historical aliases;
    never use those guessed host fragments as active network destinations.
    """
    if not value or len(value) > 253 or value != value.strip() or re.search(r"\s|[`@]", value):
        return None
    try:
        parsed = urlsplit(value if "://" in value else "https://" + value)
        host = parsed.hostname or ""
        if (parsed.scheme not in {"https", "http"} or parsed.username or parsed.password
                or parsed.port is not None or parsed.query or parsed.fragment or parsed.path not in {"", "/"}
                or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
                or len(host.split(".")) > 6):
            return None
    except ValueError:
        return None
    return company_host(host)


def name_key(value: str | None) -> str:
    """Only fold punctuation/case, not meaningful words like AI or Technologies."""
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


def resolve_alias(cid: str, aliases: dict[str, str]) -> str:
    seen = set()
    original = cid
    while cid in aliases:
        if cid in seen:
            return original                  # fail closed on malformed cyclic maps
        seen.add(cid)
        cid = aliases[cid]
    return cid


def canonical_alias_map(companies, aliases: dict[str, str],
                        previous: dict[str, str] | None = None) -> dict[str, str]:
    """Group profiles by reviewed identity and exact dedicated host.

    A distinctive identical full name may attach a record with no usable hostname
    to exactly one already-known hostname. Two different valid domains are never
    merged by name alone. Reviewed aliases override erroneous historical hosts.
    A prior index can choose a representative only within a newly proven group;
    it never supplies identity evidence or unions two groups.
    """
    by_id = {c.id: c for c in companies}
    reviewed = {cid: resolve_alias(cid, aliases) for cid in by_id}
    preferred = {target for cid, target in reviewed.items() if target != cid and target in by_id}
    parent = {cid: cid for cid in by_id}

    def root(cid):
        while parent[cid] != cid:
            parent[cid] = parent[parent[cid]]
            cid = parent[cid]
        return cid

    def union(a, b):
        parent[root(a)] = root(b)

    hosts = defaultdict(list)
    names = defaultdict(list)
    for c in by_id.values():
        target = reviewed[c.id]
        if target in by_id and target != c.id:
            union(c.id, target)
            continue
        if host := company_host(c.website):
            hosts[host].append(c.id)
        if len(key := name_key(c.name)) >= 5:
            names[key].append(c.id)
    for ids in hosts.values():
        for cid in ids[1:]:
            union(ids[0], cid)
    for ids in names.values():
        anchors = {company_host(by_id[cid].website): cid for cid in ids
                   if company_host(by_id[cid].website)}
        if len(anchors) == 1:
            anchor = next(iter(anchors.values()))
            for cid in ids:
                if not company_host(by_id[cid].website):
                    union(cid, anchor)

    groups = defaultdict(list)
    for c in by_id.values():
        groups[root(c.id)].append(c)
    previous = previous if isinstance(previous, dict) else {}
    result = {}
    for group in groups.values():
        members = {c.id for c in group}
        # Ignore malformed/cyclic paths, missing records and cross-issuer hops.
        # Conflicting prior representatives have no preference.
        prior_targets = set()
        for cid in members:
            seen = set()
            target = cid
            while target in previous:
                if target in seen:
                    break
                seen.add(target)
                next_id = previous[target]
                if not isinstance(next_id, str) or next_id not in members:
                    break
                target = next_id
            else:
                if seen and target != cid:
                    prior_targets.add(target)
        stable = next(iter(prior_targets)) if len(prior_targets) == 1 else None
        keep = min(group, key=lambda c: (
            c.listing is None, c.id not in preferred, c.id in aliases, c.id != stable,
            company_host(c.website) is None, -len(c.metrics), len(c.id), c.id,
        ))
        result.update({c.id: keep.id for c in group if c.id != keep.id})
    return result


def canonical_ranking(companies, aliases: dict[str, str], previous: dict[str, str] | None = None):
    """Return one representative per resolved issuer without deleting any evidence."""
    companies = list(companies)
    redirects = canonical_alias_map(companies, aliases, previous)
    return [c for c in companies if c.id not in redirects]


def ambiguous_names(companies, aliases: dict[str, str], previous: dict[str, str] | None = None) -> list[str]:
    """Report unresolved identical names on different valid domains for review."""
    names = defaultdict(list)
    for c in canonical_ranking(companies, aliases, previous):
        if company_host(c.website) and len(key := name_key(c.name)) >= 5:
            names[key].append(c)
    return sorted(
        f"{group[0].name}: " + ", ".join(sorted(c.id for c in group))
        for group in names.values()
        if len({company_host(c.website) for c in group}) > 1
    )
