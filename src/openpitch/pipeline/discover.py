"""Auto-discovery — promote AI startups from funding news into the universe.

ponytail: broad Google News RSS + one LLM extraction call, appended to
config/discovered.yaml (the curated watchlist.yaml is never rewritten).
The scoring layer then ranks them with everyone else.
"""

from __future__ import annotations

import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from functools import lru_cache
from itertools import zip_longest

import yaml

from ..company_identity import company_host, name_key, resolve_alias
from ..config import load_issuer_aliases, load_issuer_domains
from ..paths import config_dir
from .sources.base import parse_date
from .llm import LLMProvider

# Corporate suffixes/filler stripped before matching a candidate against SEC names,
# so "ZoomInfo" matches "ZOOMINFO TECHNOLOGIES INC.".
_CORP_NOISE = {"inc", "corp", "corporation", "co", "ltd", "limited", "llc", "plc", "lp",
               "holdings", "holding", "technologies", "technology", "labs", "ai", "group",
               "the", "company", "sa", "nv", "ag", "se"}


def _norm_name(name: str) -> str:
    toks = [t for t in re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower()).split()
            if t not in _CORP_NOISE]
    return "".join(toks)


@lru_cache(maxsize=1)
def _public_company_names() -> frozenset:
    """Normalized names of US exchange-listed (public) companies, from SEC's free
    company_tickers.json (no key). Empty set on any failure — fail-open so a network
    blip never blocks discovery; the LLM `status` label remains as a softer backstop.
    """
    import httpx

    from .sources.edgar import sec_headers
    try:
        r = httpx.get("https://www.sec.gov/files/company_tickers.json",
                      headers=sec_headers(), timeout=10.0)
        r.raise_for_status()
        return frozenset(n for v in r.json().values()
                         if (n := _norm_name(v.get("title", ""))))
    except Exception:  # noqa: BLE001 — best-effort; never block discovery on this
        return frozenset()

# AI-enabled across verticals — AI-native plus AI-applied (AI fintech, AI health,
# defense AI like Anduril). NOT generic non-AI startups.
# Mix of (a) fresh-funding queries that catch companies the day they raise, and
# (b) ranking/listicle queries that backfill ESTABLISHED unicorns whose raise is
# months old and so absent from today's news (e.g. Higgsfield's Jan-2026 round).
_QUERIES = [
    'AI startup ("Series" OR raises OR "funding round") valuation',
    '("AI search" OR "search API" OR "web search") (raises OR funding OR investment)',
    '("AI evaluation" OR "AI lab" OR "model training" OR "AI research lab") '
    '(raises OR "seed round" OR funding OR "launches with")',
    '"AI" (fintech OR healthcare OR legal OR security) startup funding',
    '(defense OR autonomous OR "dual-use") AI startup funding',
    '("AI agents" OR "AI infrastructure" OR "applied AI" OR "enterprise AI") funding round',
    '("most valuable" OR "top" OR unicorn) AI startups valuation 2026',
    '("generative" OR "AI video" OR "AI image" OR "AI voice") startup valuation',
    '("sales" OR "revenue operations" OR RevOps OR "data enrichment" OR CRM) AI startup funding',
    '("AI chip" OR semiconductor OR "AI accelerator" OR inference hardware) startup funding',
    'AI fintech (payments OR banking OR lending OR treasury OR insurtech) startup funding',
    '("AI health insurance" OR "digital health" OR "AI healthcare") startup funding',
    '("AI drug discovery" OR "protein design" OR techbio OR "AI biology" OR "AI biotech") startup funding',
    '("AI materials" OR "AI chemistry" OR "AI for science" OR "climate AI" OR "energy AI") startup funding',
    '("voice AI" OR "voice agent" OR "AI call center" OR "conversational AI") startup funding',
    '("AI companion" OR "consumer AI" OR "AI wearable" OR "AI device" OR "AI assistant") startup funding',
    '(agtech OR proptech OR "supply chain AI" OR "logistics AI" OR "construction AI") startup funding',
]
# European startup news skews toward EU-region outlets, so we also read a GB-region feed
# (Sifted/TechEU/etc.) — catches Alan, Airwallex-class names absent from the US feed.
_EU_QUERIES = [
    'AI startup funding (Europe OR UK OR France OR Germany OR Nordics) valuation',
    'European AI (fintech OR "health insurance" OR healthcare) startup raises',
    '("most valuable" OR top OR unicorn) European AI startups valuation',
]
# China is a top-tier AI bloc but its companies rarely hit the US/EU feeds. Read an HK
# English-region feed (Google News is blocked in the mainland) for China-AI coverage —
# catches Zhipu, MiniMax, Baichuan, 01.AI, StepFun, etc. absent from the Western feeds.
_CN_QUERIES = [
    'Chinese AI startup funding valuation',
    'China ("large language model" OR LLM OR "AI chip" OR "autonomous driving") startup funding',
    '("most valuable" OR top OR unicorn) Chinese AI startups valuation',
]
_MENA_QUERIES = [
    '(UAE OR Saudi OR MENA OR GCC) (AI OR "artificial intelligence") (raises OR funding OR investment)',
    '("AI agents" OR "AI infrastructure") (Dubai OR Abu Dhabi OR Riyadh) funding',
]
_REGIONS = {"US": ("US", "US:en"), "EU": ("GB", "GB:en"), "CN": ("HK", "HK:en"),
            "MENA": ("AE", "AE:en")}


def _feed(q: str, region: str = "US") -> str:
    gl, ceid = _REGIONS.get(region, _REGIONS["US"])
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": q, "hl": "en-US", "gl": gl, "ceid": ceid})


# TradedVC (vc.traded.co) is a Beehiiv funding-digest newsletter with no RSS, but it
# publishes a public sitemap and robots.txt allows `*` — its post slugs are dense raise
# headlines (".../p/...moonshot-ai-raise-200m-blitzy-at-1-4b-45b-deepseek-val"). We read
# ONLY the public sitemap (DATA-POLICY: no auth-walled/ToS scraping; the auth-walled X /
# LinkedIn pages carry the same rounds and are deliberately NOT used).
_TRADED_SITEMAP = "https://vc.traded.co/sitemap.xml"


def _slug_to_headline(loc: str) -> str:
    """'.../p/2b-moonshot-ai-raise-200m-blitzy-at-1-4b' -> '2b moonshot ai raise 200m blitzy at 1 4b'.
    Amounts get lightly mangled (1.4b -> '1 4b'); fine for DISCOVERY — this surfaces the
    company name, and every metric is still corroborated downstream before it becomes a value.
    """
    return urllib.parse.unquote(loc.rstrip("/").rsplit("/p/", 1)[-1]).replace("-", " ").strip()


def _traded_headlines(limit: int = 25) -> list[str]:
    """Recent TradedVC post slugs as headlines, newest first. Fail-open: [] on any error."""
    import urllib.request
    import xml.etree.ElementTree as ET

    try:
        req = urllib.request.Request(_TRADED_SITEMAP, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 (fixed https URL)
            root = ET.fromstring(r.read())
    except Exception:
        return []
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    posts = [(u.findtext("s:lastmod", "", ns), u.findtext("s:loc", "", ns))
             for u in root.findall("s:url", ns)]
    posts = [(m, loc) for m, loc in posts if "/p/" in loc]
    posts.sort(reverse=True)  # lastmod ISO strings sort chronologically
    return [_slug_to_headline(loc) for _, loc in posts[:limit]]


def _sys() -> str:
    from .classify import VOCAB
    vocab = "; ".join(f"{m}: {', '.join(subs)}" for m, subs in VOCAB.items())
    return (
        "Extract companies that are AI-native or meaningfully AI-ENABLED (AI is core "
        "to the product/value), across any vertical — including AI fintech, AI healthcare, and "
        "defense/autonomous AI. Skip companies with no real AI angle and investors/VC firms. "
        "For discovery, return the zero-based evidence_index of one actual source entry about the company. "
        "For each give name; the official website domain if obvious (never an article host); a `status` of exactly 'private', 'public', or "
        "'acquired' (best estimate of the company's current standing); a `category` from this fixed "
        f"list and a matching `subcategory` from its options ({vocab}); a short free-text "
        "`specialty` (<=8 words); and a `summary` of 1-2 plain-English sentences on what the company does."
    )


_SCHEMA = {
    "type": "object",
    "properties": {"companies": {"type": "array", "items": {
        "type": "object", "required": ["name"], "properties": {
            "name": {"type": "string"}, "category": {"type": "string"},
            "status": {"type": "string", "enum": ["private", "public", "acquired"]},
            "subcategory": {"type": "string"}, "specialty": {"type": "string"},
            "summary": {"type": "string"}, "domain": {"type": "string"},
            "evidence_index": {"type": "integer"},
        }}}},
    "required": ["companies"],
}


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _read_feed(spec: tuple[str, str], limit: int) -> list[tuple[str, date | None, str]]:
    """Bound each feed independently; one bad feed cannot stop the other regions."""
    import feedparser
    import httpx

    try:
        response = httpx.get(_feed(*spec), timeout=8.0, follow_redirects=True)
        response.raise_for_status()
        entries = feedparser.parse(response.content).entries[:limit]
    except (httpx.HTTPError, ValueError):
        return []
    return [(f"{e.get('title', '')}. {e.get('summary', '')}".strip(),
             parse_date(e.get("published")), e.get("link", "")) for e in entries]


def _balanced_evidence(feeds, max_chars: int):
    """Give late-listed sectors comparable access to a fixed-size model prompt."""
    evidence, seen = [], set()
    remaining = max_chars
    for line in zip_longest(*feeds):
        for item in line:
            if item is None:
                continue
            title, published, url = item
            title = title.strip()[:280]
            key = " ".join(title.casefold().split())
            if not key or key in seen:
                continue
            row = f"[{len(evidence)}] {title}"
            if len(row) + 1 > remaining:
                continue
            seen.add(key)
            evidence.append((row, published, url))
            remaining -= len(row) + 1
            if remaining < 10:
                return evidence
    return evidence


def discover(*, llm: LLMProvider, per_query: int = 15, max_chars: int = 24000) -> list[dict]:
    """Extract across regions/sectors within the existing single-call model budget."""
    specs = [(q, key) for key, queries in (
        ("US", _QUERIES), ("EU", _EU_QUERIES), ("CN", _CN_QUERIES), ("MENA", _MENA_QUERIES),
    ) for q in queries]
    with ThreadPoolExecutor(max_workers=6) as pool:
        feeds = list(pool.map(lambda spec: _read_feed(spec, per_query), specs))
    digest = [(title, None, "") for title in _traded_headlines()]
    evidence = _balanced_evidence([digest, *feeds], max_chars)
    if not evidence:
        return []
    result = llm.complete_json(_sys(), "\n".join(row[0] for row in evidence), _SCHEMA)
    return _normalize(result, evidence=evidence)


def _normalize(data: dict | None, *, evidence=()) -> list[dict]:
    """LLM extraction dict -> candidate rows, forcing categories into the controlled VOCAB."""
    from .classify import VOCAB

    out = []
    for c in (data or {}).get("companies", []):
        name = (c.get("name") or "").strip()
        if not name:
            continue
        # Scope: private companies only. The LLM is unreliable at OMITTING public/acquired
        # names, so we have it LABEL status and drop here in code (unlabeled => assume private).
        if (c.get("status") or "private").strip().lower() in ("public", "acquired"):
            continue
        cat = c.get("category") if c.get("category") in VOCAB else "vertical-app"
        sub = c.get("subcategory") if c.get("subcategory") in VOCAB.get(cat, []) else None
        row = {"id": _slug(name), "name": name, "category": cat,
                    "subcategory": sub, "specialty": (c.get("specialty") or None),
                    "summary": (c.get("summary") or None),
                    "domain": (c.get("domain") or "").strip().strip(",").strip() or None,
                    "segment": "global"}
        index = c.get("evidence_index")
        if type(index) is int and 0 <= index < len(evidence):
            _, published, url = evidence[index]
            now = date.today()
            if published and now - timedelta(days=14) <= published <= now and url.startswith("https://"):
                # A queue hint, never a claimed or published funding figure.
                row["discovery_hint"] = {"date": published.isoformat(), "url": url}
        out.append(row)
    return out


# Sectors OpenPitch wants RELIABLY covered. News discovery only catches a company the week
# it's in a funding headline, so established names whose raise is months old (Clay, Apollo,
# Gong, Cerebras...) never reappear. Backfill enumerates them from the LLM's own knowledge.
_BACKFILL_SECTORS = [
    "sales tech, RevOps, and go-to-market automation",
    "data enrichment and sales intelligence",
    "AI chips, semiconductors, and inference hardware",
    "defense and autonomous systems",
    "AI infrastructure, inference, and model serving",
    "AI developer tools and coding agents",
    "vertical AI for legal, healthcare, and finance",
    "generative media — AI video, image, voice, and music",
    "AI health insurance, digital health, and care navigation (e.g. Alan-style)",
    "AI fintech — payments, banking, lending, treasury, and insurtech",
    "European AI startups across verticals (UK, France, Germany, Nordics)",
    "AI drug discovery, protein design, and techbio (e.g. Xaira, Isomorphic, EvolutionaryScale, Recursion)",
    "AI for materials science, chemistry, and scientific discovery",
    "AI for climate, energy, grid, and weather",
    "geospatial, earth-observation, and space AI",
    "voice AI agents and call-center / conversational automation",
    "consumer AI — companions, assistants, and AI devices/wearables",
    "AI for agriculture (agtech), construction/proptech, and logistics/supply chain",
    "AI for government, manufacturing, retail, and back-office/accounting",
    "AI developer infrastructure — observability, evals, orchestration, and fine-tuning",
    "Chinese AI startups — foundation models / LLMs, AI chips, autonomous driving, and "
    "robotics (e.g. Zhipu/Z.ai, MiniMax, Baichuan, 01.AI, StepFun, Moonshot, Biren, "
    "Moore Threads, Unitree, Manus, Infinigence)",
]


def backfill(*, llm: LLMProvider, per_sector: int = 12) -> list[dict]:
    """Knowledge-backfill: ask the LLM to enumerate established PRIVATE companies per sector,
    so names absent from this week's news still enter systematically. Same VOCAB normalization
    and the same downstream corroboration as news discovery — a candidate with no real funding
    source never becomes a profile, so a stale/wrong enumeration is harmless until corroborated.

    ponytail: LLM enumeration over a fixed sector list (no flaky article scraping). Add a sector
    when coverage misses one; swap to a real registry only if hallucinated names become a problem.
    """
    out = []
    for sector in _BACKFILL_SECTORS:
        prompt = (f"List up to {per_sector} of the most notable PRIVATE, still-independent "
                  f"(not public, not acquired) companies in: {sector}.")
        try:
            out.extend(_normalize(llm.complete_json(_sys(), prompt, _SCHEMA)))
        except Exception as exc:
            from .llm import is_provider_unavailable
            if not is_provider_unavailable(exc):
                raise
            # Provider rotation is exhausted. Return accumulated results, rather
            # than spend the rest of the daily budget retrying every sector.
            break
    return out


def _curated_entries() -> list[dict]:
    """Entries already in the hand-curated watchlist.yaml (companies + mena), [] if absent.

    Read directly (not via load_watchlist, which merges discovered.yaml back in) so
    discovery never re-adds a curated name — that was how Anthropic/Harvey dups crept
    into discovered.yaml.
    """
    path = config_dir() / "watchlist.yaml"
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text()) or {}
    return [c for grp in ("companies", "mena") for c in (data.get(grp) or []) if c.get("id")]


# Verified name collision. Keep the existing legal-company ID so stored data does not move.
_MANIFEST_IDENTITIES = {
    "manifest.law": ("manifest", "Manifest OS", "manifest.law"),
    "manifestos.com": ("manifest", "Manifest OS", "manifest.law"),
    "manifest.sh": ("manifest-harbor", "Manifest (Harbor)", "manifest.sh"),
}


def _resolve_manifest(candidate: dict) -> dict:
    """Use an exact, verified hostname, not a name-only guess, for the two Manifests."""
    value = (candidate.get("domain") or "").strip()
    try:
        host = urllib.parse.urlsplit(value if "://" in value else f"//{value}").hostname or ""
    except ValueError:
        return candidate
    identity = _MANIFEST_IDENTITIES.get(host.removeprefix("www.").rstrip("."))
    if identity is None:
        return candidate
    cid, name, domain = identity
    return {**candidate, "id": cid, "name": name, "domain": domain}


def merge_discovered(found: list[dict]) -> int:
    """Append genuinely-new candidates to config/discovered.yaml. Returns count added.

    Dedups against BOTH discovered.yaml and the curated watchlist, drops obvious junk
    (no/blank name, single generic word with no domain), and drops US-listed PUBLIC
    companies (out of scope) via an authoritative SEC company_tickers.json match.
    """
    from ..lifecycle import eligible_candidate
    path = config_dir() / "discovered.yaml"
    data = (yaml.safe_load(path.read_text()) if path.exists() else None) or {"companies": []}
    existing = _curated_entries() + data["companies"]
    have = {c["id"]: c for c in reversed(existing)}
    by_host = {}
    for row in reversed(existing):
        if host := company_host(row.get("domain")):
            by_host[host] = row["id"]
    hints = dict(data.get("refresh_hints") or {})
    cutoff = (date.today() - timedelta(days=14)).isoformat()
    active_hints = {cid: h for cid, h in hints.items() if h["date"] >= cutoff}
    public = _public_company_names()
    # Prefer reviewed mappings to raw historical rows. The generated index captures
    # same-domain groups selected in the last successful publish.
    from ..store import issuer_redirects
    aliases = {**issuer_redirects(reviewed=load_issuer_aliases()), **load_issuer_aliases()}
    for host, cid in load_issuer_domains().items():
        if cid in have:
            by_host[host] = cid
    by_name = {}
    for row in existing:
        key = name_key(row.get("name"))
        if len(key) >= 5:
            by_name.setdefault(key, []).append(row)
    review = dict(data.get("identity_review") or {})
    initial_review = dict(review)
    new = []
    for candidate in found:
        c = dict(_resolve_manifest(candidate))
        hint = c.pop("discovery_hint", None)
        cid = c.get("id", "")
        host = company_host(c.get("domain"))
        if not cid or not eligible_candidate(cid, host):
            continue
        if (nm := _norm_name(c.get("name", ""))) and nm in public:
            continue
        if not host and cid in have:
            # A repeated id with no usable domain carries no new issuer identity.
            continue
        if host in by_host:
            review.pop(f"{cid}:{host}", None)
            cid = by_host[host]
        elif len(key := name_key(c.get("name"))) >= 5 and key in by_name and (
            not host or any(
                not company_host(row.get("domain"))
                or company_host(row.get("domain")).split(".")[0] == host.split(".")[0]
                for row in by_name[key]
            )
        ):
            # Same distinctive name with missing or variant domain: defer uncertain
            # identity, rather than mint a second company or attach a foreign headline.
            # Two genuinely different valid domains with different brand labels remain
            # distinct (e.g. the two Manifests).
            review_key = f"{cid}:{host or 'no-domain'}"
            review[review_key] = {"name": c.get("name"), "domain": host,
                                  "candidates": sorted({row["id"] for row in by_name[key]})}
            continue
        elif cid in have:
            previous = company_host(have[cid].get("domain"))
            # Do not overwrite an established identity or merge two different domains.
            if host and previous and host != previous:
                cid = f"{cid}-{_slug(host)}"
                if cid in have and company_host(have[cid].get("domain")) != host:
                    continue
            elif not host:
                # With no domain we cannot attribute a new headline to this issuer.
                hint = None
        elif hint and not host:
            # News-backed records need an identity; leave domainless old-style backfill unchanged.
            continue
        if not host and "-" not in cid and len(cid) <= 4:
            continue
        target = resolve_alias(cid, aliases)
        if not eligible_candidate(target, host):
            continue
        if (hint and hint["date"] >= cutoff
                and hint["date"] > active_hints.get(target, {}).get("date", "")):
            active_hints[target] = hint
        if target != cid:
            continue
        if cid in have:
            continue
        c["id"] = cid
        c["domain"] = host
        if host:
            by_host[host] = cid
        have[cid] = c
        if len(key := name_key(c.get("name"))) >= 5:
            by_name.setdefault(key, []).append(c)
        new.append(c)
    if new or active_hints != hints or review != initial_review:
        data["companies"].extend(new)
        if active_hints:
            data["refresh_hints"] = active_hints
        else:
            data.pop("refresh_hints", None)
        if review:
            data["identity_review"] = review
        else:
            data.pop("identity_review", None)
        from ..store import atomic_write_text
        atomic_write_text(path, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    return len(new)


if __name__ == "__main__":  # ponytail: dedup self-check, no network
    import tempfile
    import os
    os.environ["OPENPITCH_CONFIG_DIR"] = tempfile.mkdtemp()
    assert merge_discovered([{"id": "factory", "name": "Factory"}]) == 1
    assert merge_discovered([{"id": "factory", "name": "Factory"}]) == 0
    # _normalize forces an out-of-vocab category back into the controlled list,
    # keeps private (incl. unlabeled), and drops public/acquired.
    row = _normalize({"companies": [{"name": "Clay", "category": "made-up"}]})[0]
    assert row["id"] == "clay" and row["category"] == "vertical-app"
    assert _normalize({"companies": [{"name": "ZoomInfo", "status": "public"}]}) == []
    assert _normalize({"companies": [{"name": "Clearbit", "status": "acquired"}]}) == []
    # SEC name normalization strips corporate noise so candidate <-> filing names match.
    assert _norm_name("ZOOMINFO TECHNOLOGIES INC.") == _norm_name("ZoomInfo") == "zoominfo"
    # TradedVC slug -> headline: strip the /p/ prefix and de-hyphenate into a raise headline.
    assert _slug_to_headline("https://vc.traded.co/p/2b-moonshot-ai-raise-200m") == "2b moonshot ai raise 200m"
    # Public-gate: a SEC-listed name is dropped even when the LLM mislabels it private.
    globals()["_public_company_names"] = lambda: frozenset({"zoominfo"})
    assert merge_discovered([{"id": "zoominfo", "name": "ZoomInfo", "domain": "zoominfo.com"}]) == 0
    assert merge_discovered([{"id": "clay", "name": "Clay", "domain": "clay.com"}]) == 1
    print("ok")
