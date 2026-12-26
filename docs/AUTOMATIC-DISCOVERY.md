# Automatic discovery and coverage

Manual watchlist entries are no longer needed for a company found in the input feeds.
A verified company left out by all input feeds can still be missed. The pipeline does not
treat a news headline or a model estimate as a verified funding amount.

1. **Find candidates.** Rotate through sector-specific funding feeds and US, European,
   China and MENA editions within the same extraction-call budget. Reserve prompt space
   across feeds instead of filling it in query order. Exa and Valkai are regression
   fixtures, not new manual watchlist entries.
2. **Keep identity stable.** Reuse a known company on an exact company hostname. Two
   companies with the same slug and different hosts get different IDs; a generic name
   without a host cannot reassign an existing headline. Known historical product/domain
   aliases are explicitly reviewed, never inferred from a similar name alone.
3. **Refresh discovered and existing issuers.** A recent, dated discovery link is a
   collection priority, not a financial claim. Budgeted runs take turns serving fresh
   news, public dashboard leaders, and the unprofiled/stale backlog. Once a headline has
   been processed at or after its published date, it no longer gets a priority boost.
4. **Rank one issuer once.** Ranking, public cards, and MCP lists deduplicate before
   truncation. This is a non-destructive view: raw profiles, source claims, and historical
   rounds are retained. The existing public-listing archive and SEC discovery gate still
   apply; an ambiguous listing needs verification rather than auto-graduation.
5. **Distinguish the numbers.** Require explicit cumulative funding evidence for lifetime
   totals, keep distinct dated rounds, and do not count share sales or tenders as money
   raised by the company. Show the metric's evidence date separately from the page's
   build date. The serving gate can withhold a misleading figure without editing history.

The fixtures exercise discovery, identity collisions, queue fairness, ranking and
funding semantics without consuming provider credits. Real feed coverage and end-to-end
freshness still need validation on a production-equivalent run before shipping.

## Canonical issuer identity (2026-12-26)

The canonical index is generated deterministically on every successful pipeline publish
and written to `data/index.json` under `issuer_aliases`. The original raw company
IDs, source claims, history and events are retained for audit, not deleted or rewritten.
MCP lookups follow aliases using that manifest; get_provenance with follow_aliases=false
continues to return the original record. Public ranking, totals, quality, search and
the market map serve one representative per resolved issuer.

- Exact dedicated website hostname is the primary automatic match. Case, www,
  URL paths and bounded punctuation in extracted metadata are normalized. Shared
  hosting platforms are never company identities.
- Distinctive exact names with a missing usable hostname can join exactly one
  existing dedicated domain; different valid domains are not merged by name alone.
- Reviewed rebrands/alternate hostnames are listed with sources in issuer_aliases.yaml;
  known domains route fresh discovery signals to the canonical company. This repairs
  Physical Intelligence, Crusoe Energy Systems and Hippocratic AI.
- A repeat candidate with a missing/variant hostname is deferred into
  discovered.yaml identity_review rather than admitted as a new company. Ambiguous
  same-name/different-domain existing profiles are visible in the quality report,
  not silently merged. Clearly different brand domains may correspond to distinct
  legal companies; the Manifest regression remains intact.
- Refresh runs skip resolved aliases, remap new funding hints, and regenerate the
  canonical manifest automatically even when companies enter via discovery.
- The public dashboard excludes alias cards and totals. If the canonical profile
  is published, aliases get noindex canonical redirect pages (not in the sitemap).
  Do not combine or sum competing claim values: archive evidence is preserved and
  audited; alias classification is not confirmation of financial figures.
- No LLM, external enrichment, paid service, or scheduled network verification is
  required for these identity rules. Review ambiguous identities before asserting a
  merge; never infer certainty from superficial similarity.

The current top 50 is a dashboard view, not the coverage limit. Broader publishing
is a separate product change which must reuse this identity index.
