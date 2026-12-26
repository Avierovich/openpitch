"""Bounded official-source search and deterministic extraction for exact point metrics.

No LLM calls. Deliberately small, conservative grammar; an unsupported amount,
subgroup, forecast, date ambiguity or unclear subject is a miss, never a guess.
"""
from __future__ import annotations

from datetime import date
import re

from ..company_identity import source_domain
from ..models import Claim, Company
from .recovery_pilot import OFFICIAL_TERMS, candidate_claim
from .sources import article
from .sources.base import RawItem, mentions

_PATTERNS = {
    "headcount": re.compile(r"(?P<n>\d[\d,]*)\s+(?:employees|staff)(?:\s+across\s+\d+\s+offices)?\s+(?:worldwide|globally)", re.I),
    "subscribers": re.compile(r"(?P<n>\d[\d,]*)\s+members\s+as of\s+[A-Z][a-z]+\s+20\d{2}", re.I),
    "revenue_growth": re.compile(r"\$\d+(?:\.\d+)?\s*(?:million|billion|m|bn|b)\s+in\s+annuali[sz]ed\s+(?:net\s+)?revenue,?\s+(?:growing|up)\s+(?P<n>\d+)\s*%\s+year-over-year", re.I),
}
_RISKY = re.compile(r"\b(?:more than|over|approximately|about|nearly|up to|at least|almost|roughly|"
                    r"target|aim|will|expects|forecast|planned|engineers|researchers|customer's|customers'|"
                    r"merchant's|merchants'|partner's|partners'|combined)\b", re.I)


def _date_in_body(text: str, day: date) -> bool:
    months = day.strftime("%B"), day.strftime("%b")
    forms = [day.isoformat(), *(f"{m} {day.day}, {day.year}" for m in months),
             *(f"{day.day} {m} {day.year}" for m in months)]
    return any(re.search(rf"(?<!\d){re.escape(form)}(?!\d)", text, re.I) for form in forms)


def extract_official(company: Company, item: RawItem, metric: str, *, as_of: date) -> list[Claim]:
    host = source_domain(company.website)
    if (not article.issuer_url(item.url, host) or item.company_id != company.id
            or not item.published_at or not _date_in_body(item.text, item.published_at)
            or not mentions(company, item.title)):
        return []
    out = []
    for match in _PATTERNS[metric].finditer(item.text):
        # Near the number, require the issuer as subject in the same sentence.
        # First-person/ambiguous reporting is deferred, not presumed corporate.
        context = item.text[max(0, match.start() - 150):match.start()]
        prefix = re.split(r"[.!?]\s+", context)[-1]
        names = "|".join(re.escape(name) for name in [company.name, *company.aliases] if name)
        # A company name merely appearing in an article is insufficient. Bind
        # it grammatically as the metric subject, refusing subsidiary, customer
        # and partner attributions. Allow the documented headcount clause where
        # the issuer is named immediately after the count.
        subject_before = re.search(
            rf"(?<![\w])(?:{names})(?:['’]s membership has grown from [\d,]+ members in [A-Za-z]+ 20\d{{2}} to"
            rf"|(?: (?:currently|now|recently))? (?:has|employs|reached|recorded|reported|serves|grew to))\s*$",
            prefix, re.I)
        after = item.text[match.end():match.end() + 80]
        subject_after = (metric == "headcount" and re.search(r"\bHeadquartered in [^,.;]{1,50} with\s*$", prefix, re.I)
                         and re.match(rf",\s*(?:{names})(?![\w])", after, re.I))
        if not (subject_before or subject_after) or _RISKY.search(prefix):
            continue
        value = int(match.group("n").replace(",", ""))
        # No plus/deferred values or numbers from mixed-scope source.
        quote = match.group()
        unit = {"headcount": "employees", "subscribers": "members", "revenue_growth": "pct"}[metric]
        try:
            cl = candidate_claim(company, host, {"metric": metric, "value": value, "unit": unit,
                                 "url": item.url, "published_at": item.published_at.isoformat(),
                                 "quote": quote}, as_of)
        except ValueError:
            continue
        cl.extractor_model = "official-source-deterministic-v1"
        out.append(cl)
    return out


def recover(company: Company, metric: str, *, as_of: date, client=None) -> list[Claim]:
    """Exactly one RSS query and at most three same-issuer article requests."""
    domain = source_domain(company.website)
    if not domain or metric not in OFFICIAL_TERMS:
        return []
    candidates = article.fetch_candidates(company, terms=OFFICIAL_TERMS[metric],
                                          issuer_only=True, client=client, limit=3)
    bodies = article.fetch_bodies(candidates, client=client, limit=3, issuer=domain)
    found = {}
    for item in bodies:
        for claim in extract_official(company, item, metric, as_of=as_of):
            found[claim.id] = claim
    return list(found.values())
