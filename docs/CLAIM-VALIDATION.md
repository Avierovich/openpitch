# Typed claim validation and recovery (first tranche)

This is a validation and acquisition-system change, not a claim that missing private
metrics have been found. The gate must remain enabled.

## Implemented

- Versioned extraction schema/cache supports explicit stage strings and named
  customer lists in addition to normalized numeric figures. Old cache entries are
  not replayed as new typed extractions. Previously collected receipts are retained.
- Claim-level validation separates rejected receipts from eligible candidates before
  derivation and reconciliation. Structured stages and customer lists are dated
  observations, not numeric averages or a union of historical customers. A stage
  does not substitute for round amount, and a primary round is not lifetime funding.
- Reject clear scope, shape, unit, currency, magnitude and future-target defects.
  Foreign-currency figures require independently stated equivalent USD text until
  dated FX conversion is implemented. Quarantine counts and reasons are visible in
  profile/detail/MCP audit outputs, not silently treated as no disclosures.
- The serving gate withholds metrics when source reads or validation throw exceptions.
  Card coverage counts only served fields. No weakened numerical validation.
- Bounded metric-specific gap searches (default 12 per refresh, max one per eligible
  company): valuation with confirmed funding evidence, otherwise rotate between
  cumulative funding, round amount/stage and ARR for relevant categories. Existing
  cache, source body caps and runtime guard still apply. No live requests in tests.
- `openpitch audit-claims` previews repair from local committed receipts at each
  profile's existing processing date, with no writes, external source collection,
  new events or advancement of freshness.

## Preview on PR #14 data (703 canonical private issuers)

Withheld resolved fields 766 to 3; usable fields 1,147 to 1,110. Valuation coverage
296 to 294; ARR 133 to 133; total funding 13 to 17; latest round 0 to 9; round amount
462 to 426. Fixed baseline top-50: withheld 96 to 2, usable 188 to 183, valuations
49 to 50, ARR 23 to 22, latest round 0 to 1. 35/50 projected profiles have at least
three usable fields versus 36 before (not necessarily independent metric families).
The reduction in displayed numbers is a truthful consequence of stricter validation,
not successful source recovery. No historical records have been overwritten.

## Remaining work / rollout gates

1. Build typed funding event ledger with entity/event dates, round stage, currency,
   financing type, primary/secondary, status, original amount, and attributed amount
   within multi-number quotes. Do not sum unverified amounts into lifetime funding.
2. Add deterministic evidence-to-value binding and dated FX source receipts; improve
   revenue-period and entity disambiguation, distinguish estimates from disclosures.
3. Before bulk publishing a repaired data snapshot, preserve receipt IDs and review
   history/events/digest. Do not issue false “new financing” events merely because
   validation recovered old facts. In particular, accepted current figures must not
   imply that invalid historical rows are reliable. Design explicit supersession
   metadata and historical masking rather than deleting audit receipts. This tranche
   does not migrate the historical published database.
4. Pilot gap recovery on top 50 and the funded-but-unranked candidates; prefer official
   issuer/investor announcements and filings before reputable reporting. Record
   checked dates, outcomes and sources; distinguish never checked, no public evidence
   found, contradictory and confirmed. Constrain free provider quotas and backoff.
5. Measure unique independent data families (valuation, funding, operating economics,
   traction, people); target 90% of top 50 with ≥3 source-supported families, subject
   to disclosed evidence. Do not count stage and round amount separately toward that
   target. Publish actual completeness; do not mark a private company's unreported
   ARR as zero or claim that all gaps can be recovered.

## Phase 2 checkpoint

- Funding observation ledger sidecars under `data/funding-ledger/` retain exact
  claim IDs, source URLs, quotes, stage, scope, reported status and reporting dates.
  Explicit ISO closing dates are accepted conservatively; report dates are never
  substituted for unknown event dates. Same canonical issuer, normalized stage,
  amount, scope, status and explicit date deduplicate deterministically. Ambiguous
  observations remain flagged as potentially overlapping, never summed.
- Only directly bound reported USD amounts from closed primary raises or explicit
  cumulative funding count toward a conservative single-observation lower bound;
  secondary, mixed, rumored and approximate amounts do not. The floor is not
  published as cumulative capital. Multi-dollar quotes must bind their chosen
  amount to its specific funding scope. Full entity/period/sentiment semantics
  and dated FX still require improvement.
- `openpitch audit-claims --projection-dir /path/to/new/directory` writes a
  separate repair projection and evidence manifest. Original claims, history and
  events remain unchanged; no production overwrite, ranking update or publication.
  Projection preserves profile metadata/date and records original receipt hashes,
  original claim IDs, new derived claims, quarantine reasons and ledger. This is
  a staging format for human-reviewed migration, not a production database root.
- Gap-fill retries now have per-metric persistence, 7/14/28/56/90-day cooldowns for
  misses and 90-day verified-result cooldown, bounded run budgets, issuer-domain
  priority among already retrieved results and fail-isolated scheduling. No extra
  provider calls or new paid infrastructure are needed. Explicit issuer/investor
  announcement indexing is still the next source-pilot improvement.
- Read-only audit counts independent families: valuation, financing,
  operating economics, traction, people. As of this revision the same 703 profile
  projection has 1,107 usable fields, down from 1,147; 3 withheld, down from 766.
  The fixed baseline top 50 yield 183 usable fields, down from 188, and 34/50
  profiles have three or more families, down from 36/50. Improvement in gate
  rejection rates is not improvement in coverage. A staged source pilot remains
  required before claiming the 90% coverage target or deploying a new dataset.
- Actual projection verification: SHA-256 manifests across original `data/claims`,
  `data/history`, and `data/events` were identical before and after the run.
