"""Polite, bounded issuer-owned discovery from robots-declared sitemaps and feeds.

No arbitrary crawling: one exact-origin robots.txt, up to three declared index/feed
fetches, at most three same-host article fetches. Never follow redirects. Sitemap
lastmod is a scheduling hint, not a source publication date.
"""
from __future__ import annotations

from datetime import date
from html.parser import HTMLParser
import re
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser
import xml.etree.ElementTree as ET

from ...company_identity import source_domain
from ...models import Claim, Company, SourceType
from .base import RawItem, parse_date
from .company_site import extract_text
from .article import issuer_url

UA = "OpenPitch/0.1"
HEADERS = {"User-Agent": UA}
INDEX_CAP = 2_000_000
PAGE_CAP = 1_500_000
PUBLICATION_META = {"article:published_time", "datepublished", "publication_date", "pubdate"}
_NEWS_PATH = re.compile(r"/(?:newsroom|news|press|press-releases|announcements|resources|blog|company-news)/[^/?#]+", re.I)
_SIGNAL = {
    "headcount": ("employees", "staff", "team", "workforce", "growth", "expansion", "revenue", "funding", "financing", "annual", "profit"),
    "subscribers": ("members", "membership", "customers", "users", "growth", "funding", "expansion", "annual", "enrollment"),
    "revenue_growth": ("revenue", "growth", "financial", "profit", "annual", "results", "funding"),
}


def _same_host(url, host):
    return issuer_url(url, host) and urlsplit(url).hostname == host


def _read(client, url, host, cap, stats, deadline):
    if time.monotonic() >= deadline:
        return None, "runtime_limit"
    if not _same_host(url, host):
        return None, "off_host"
    stats["requests"] += 1
    try:
        with client.stream("GET", url, headers=HEADERS, follow_redirects=False) as resp:
            if resp.status_code != 200:
                return None, f"http_{resp.status_code}"
            if not _same_host(str(resp.url), host):
                return None, "off_host"
            data = bytearray()
            for chunk in resp.iter_bytes(chunk_size=16384):
                if time.monotonic() >= deadline:
                    return None, "runtime_limit"
                data.extend(chunk)
                if len(data) > cap:
                    return None, "body_limit"
            return bytes(data), None
    except Exception:
        return None, "request_failed"


def _robots(client, host, stats, deadline):
    url = f"https://{host}/robots.txt"
    data, error = _read(client, url, host, 100_000, stats, deadline)
    if error and error not in {"http_404", "http_410"}:
        stats["robots_error"] = error
        return None, []
    lines = data.decode("utf-8", errors="replace").splitlines() if data else []
    robot = RobotFileParser(url)
    robot.parse(lines)
    # Honour crawl-delay/crawl-rate directives; avoid multi-fetch sessions rather
    # than sleeping beyond the gap-run budget.
    if robot.crawl_delay(UA) or robot.request_rate(UA):
        stats["robots_error"] = "crawl_delay_or_rate_requires_deferred_schedule"
        return None, []
    sitemap = [line.split(":", 1)[1].strip() for line in lines
               if line.lower().startswith("sitemap:") and _same_host(line.split(":", 1)[1].strip(), host)]
    # RobotFileParser does not implement all wildcard rules. Conservatively
    # enforce wildcard Disallow paths for matching agent groups as well.
    groups = []
    agents, rules = [], []
    for raw in lines:
        field, sep, value = raw.split("#", 1)[0].partition(":")
        if not sep:
            continue
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if rules:
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
        elif field in {"allow", "disallow", "crawl-delay", "request-rate"}:
            rules.append((field, value))
    if agents:
        groups.append((agents, rules))
    specific = [rules for agents, rules in groups if any(a != "*" and a in UA.lower() for a in agents)]
    relevant = specific or [rules for agents, rules in groups if "*" in agents]
    blocked = []
    for rules in relevant:
        for field, value in rules:
            if field == "disallow" and value and ("*" in value or "$" in value):
                anchor = "$" if value.endswith("$") else ""
                value = value.removesuffix("$")
                blocked.append(re.compile("^" + re.escape(value).replace(r"\*", ".*") + anchor))
    def allowed(url):
        parts = urlsplit(url)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        return robot.can_fetch(UA, url) and not any(pattern.search(path) for pattern in blocked)
    return allowed, list(dict.fromkeys(sitemap))


def _xml_links(data: bytes):
    """Only XML sitemap/Atom/RSS entries, cap parser and reject DTD/entities."""
    if re.search(br"<!DOCTYPE|<!ENTITY", data, re.I):
        return []
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return []
    def tag(node):
        return node.tag.rsplit("}", 1)[-1].lower()
    is_index = tag(root) == "sitemapindex"
    out = []
    for node in root.iter():
        if tag(node) not in {"url", "sitemap", "entry", "item"}:
            continue
        row = {tag(child): child.text for child in node}
        url = row.get("loc") or row.get("link") or next(
            (ch.attrib.get("href") for ch in node if tag(ch) == "link" and ch.attrib.get("href")), None)
        if url:
            out.append((url.strip(), parse_date(row.get("lastmod") or row.get("published") or row.get("pubdate")),
                        is_index, row.get("title")))
    return out


class _PageMeta(HTMLParser):
    """Read first-party page title and explicit publication metadata, never lastmod."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._reading_title = False
        self.dates = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "title":
            self._reading_title = True
        if tag == "meta" and (values.get("property") or values.get("name") or "").lower() in PUBLICATION_META:
            if d := parse_date(values.get("content")):
                self.dates.append(d)

    def handle_endtag(self, tag):
        if tag == "title":
            self._reading_title = False

    def handle_data(self, data):
        if self._reading_title:
            self.title += data


def _page_date(html, text, parsed):
    dates = set(parsed.dates)
    # Exact Schema.org datePublished string; never interpret dateModified as source date.
    for m in re.finditer(r'"datePublished"\s*:\s*"([^"]{1,40})"', html, re.I):
        if d := parse_date(m.group(1)):
            dates.add(d)
    if len(dates) > 1:
        return None
    # Visible announcement date near the start. Reject ambiguous multiple dates.
    from datetime import datetime
    visible = set()
    for m in re.finditer(r"\b(?:[A-Z][a-z]{2,8} \d{1,2}, 20\d{2}|\d{1,2} [A-Z][a-z]{2,8} 20\d{2})\b", text[:3000]):
        for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
            try:
                visible.add(datetime.strptime(m.group(), fmt).date())
                break
            except ValueError:
                pass
    if dates:
        metadata = next(iter(dates))
        # Publication metadata can be the CMS republish date. A different explicit
        # press dateline must not be silently normalized to that later date.
        if len(visible) == 1 and metadata not in visible:
            return None
        for m in re.finditer(r"[—–-]\s*([A-Z][a-z]{2,8} \d{1,2})\s*[—–-]", text[:6000]):
            try:
                dateline = datetime.strptime(m.group(1) + " 2000", "%B %d %Y")
            except ValueError:
                continue
            if (dateline.month, dateline.day) != (metadata.month, metadata.day):
                return None
        return metadata
    return next(iter(visible)) if len(visible) == 1 else None


def _index_priority(url):
    path = urlsplit(url).path.lower()
    # News/company sitemap before global English before other locale/docs.
    return (0 if any(t in path for t in ("news", "press", "blog")) else
            1 if path.startswith("/global/") else
            3 if re.search(r"/(?:docs|[a-z]{2}-[a-z]{2})/", path) else 2, url)


def collect(company: Company, metric: str, *, as_of: date, known_claims: list[Claim] = (),
            client=None, stats: dict | None = None) -> list[RawItem]:
    import httpx

    stats = stats if stats is not None else {}
    stats.update(requests=0, index_requests=0, candidates=0, bodies=0, dated_bodies=0, rejected={})
    domain = source_domain(company.website)
    if not domain:
        return []
    # Canonical www origin is chosen when no known issuer-host receipt exists.
    # Never follow an off-host redirect, including apex-to-www. Strip query
    # tracking from known URLs so search cannot create duplicate requests.
    known = [cl for cl in known_claims if cl.source.url and issuer_url(cl.source.url, domain)
             and (_NEWS_PATH.search(urlsplit(cl.source.url).path) or
                  (cl.metric == metric and cl.source.published_at))]
    host = (urlsplit(known[0].source.url).hostname if known else f"www.{domain}")
    if not host:
        return []
    owns = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(6.0), follow_redirects=False)
    def reject(reason):
        stats["rejected"][reason] = stats["rejected"].get(reason, 0) + 1

    deadline = time.monotonic() + 45
    try:
        allowed, sitemaps = _robots(client, host, stats, deadline)
        if allowed is None:
            return []
        known_urls = {cl.source.url: (cl.source.published_at, None) for cl in known
                      if _same_host(cl.source.url, host)}
        candidates = dict(known_urls)
        queue = sorted(sitemaps or [f"https://{host}/sitemap.xml"], key=_index_priority)
        visited = set()
        while queue and stats["index_requests"] < 3 and time.monotonic() < deadline:
            index = queue.pop(0)
            if index in visited or not allowed(index):
                continue
            visited.add(index)
            stats["index_requests"] += 1
            data, error = _read(client, index, host, INDEX_CAP, stats, deadline)
            if error:
                reject(error)
                continue
            nested = []
            for url, stamp, is_index, title in _xml_links(data):
                if not _same_host(url, host) or not allowed(url):
                    continue
                if is_index:
                    nested.append(url)
                elif _NEWS_PATH.search(urlsplit(url).path):
                    candidates.setdefault(url, (stamp, title))
            queue = sorted(list(dict.fromkeys(nested + queue)), key=_index_priority)
        def rank(url):
            stamp, _ = candidates[url]
            age = (as_of - stamp).days if stamp else 400
            path = urlsplit(url).path.lower()
            signal = sum(term in path for term in _SIGNAL.get(metric, ()))
            recent = 0 <= age <= 180
            return (url not in known_urls, not recent, -signal, age, url)
        ordered = [u for u in sorted(candidates, key=rank) if allowed(u)]
        stats["candidates"] = len(ordered)
        stats["selected_urls"] = ordered[:3]
        out = []
        for url in ordered[:3]:
            if time.monotonic() >= deadline:
                reject("runtime_limit")
                break
            body, error = _read(client, url, host, PAGE_CAP, stats, deadline)
            if error:
                reject(error)
                continue
            stats["bodies"] += 1
            html = body.decode("utf-8", errors="replace")
            parser = _PageMeta()
            try:
                parser.feed(html)
            except Exception:
                reject("html_parse_error")
                continue
            content = extract_text(html, limit=24_000)
            d = _page_date(html, content, parser)
            if not d or not 0 <= (as_of - d).days <= 366:
                reject("publication_date_unverified_or_stale")
                continue
            stats["dated_bodies"] += 1
            # Publication date is verified in metadata or text, never sitemap lastmod.
            out.append(RawItem(company_id=company.id, source_type=SourceType.WEB,
                               source_name=company.name, url=url, title=parser.title or candidates[url][1],
                               published_at=d, locator="visible text / publisher publication metadata",
                               text=content).finalize())
        return out
    finally:
        if owns:
            client.close()
