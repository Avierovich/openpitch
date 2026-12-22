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
