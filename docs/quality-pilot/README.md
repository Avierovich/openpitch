# Official-source recovery pilot — 26 Dec 2026

**Offline evaluation only:** no production writes, paid provider calls, user API
keys, event generation or new freshness claims. The 11-issuer sample was chosen
from the fixed pre-repair top 50 where the repair projection had fewer than three
independent metric families, excluding defense issuers. This is a bounded
feasibility check, not random sampling or a coverage estimate for all companies.

## Reproduce

```sh
openpitch evaluate-recovery docs/quality-pilot/official-source-sample.json
openpitch audit-history --overlay-dir /tmp/openpitch-history-review-new
```

The first command replays reviewed source receipts against existing local claims
in memory using the actual reconciliation engine and serving gate. The evidence
manifest stores exact short quotes, official source URLs, publication/observation
period, scope, and candidate decision. Direct source excerpts were checked
during the pilot; the CLI validates amount/scope/date/domain but does not fetch
or authenticate pages anew. It deliberately cannot write or publish data.
The second command inspects existing history rows and receipt dependencies.
An optional new outside-data directory receives masks keyed by the full content
hash of the historical row. Original rows and claims remain untouched.

## Results

| Sample group | Before repair/pilot | After pilot |
|---|---:|---:|
| Reviewed issuers | 11 | 11 |
| Profiles with >=3 independent verified families (relative to repair baseline) | 0 | 3 |
| New usable metric fields | 0 | 5 |
| Additional accepted financing receipt | 0 | 1 |
| Under-covered sample issuers remaining | 11 | 8 |

All six proposed exact issuer receipts were accepted and selected as supporting
claims by the reconciliation and gate at the same evaluation date. The three
improved issuers:

- Devoted: 538,000 members at Sept 2026, not app subscriptions; additional primary
  Series G amount $555M, separate from mixed $1.18B transaction.
- Checkout.com: 2,300 worldwide employees and 28% annualized net-revenue growth
  (trailing 12 months). Do not equate annualized net revenue with subscription ARR.
- Airwallex: 2,300 global staff in December and 74% YoY annualized revenue growth
  as of March 2026. Do not count indirect end businesses as paid customers.

If applied to the same fixed top 50, this narrowly tested recovery would move the
earlier projected 34/50 towards 37/50 with three families; it is not a release
result or the 45/50 target. Full snapshot evaluation at a consistent as-of date
must precede any production migration.

Deferred: contracted future electricity supply (Helion), signed commercial
deployment (Figure), verified end-user institution (OpenEvidence), indirect
business reach (Airwallex), research/engineering subgroup sizes (Reflection and
Etched), forecasts, stale observations, no official precise metric
(Physical Intelligence/Prometheus), and entity lifecycle review (Bright Health).
These are evidenced signals but cannot be mislabeled as exact current paid
customers, total employees or ARR. Add typed lower bounds, observation-period
metadata, distinct user/customer/deployment status and financing scope before
using them. The official-source pilot proves that adding valid data is possible,
not that every desired private metric is available.

## Acquisition architecture

1. Validate issuer domain strings strictly before issuing host-scoped requests;
   no blindly interpolated LLM strings. The pilot found two malformed website
   fields, one missing domain, and an acquired issuer still in the top 50.
2. Run bounded official issuer queries produced by `plan_queries()`; only after
   an identity-verified issuer and investor relationship should other official
   announcements or regulator filings join the source set. Save discovery query,
   publisher, checked date, exact evidence and failure outcome. Distinguish
   query returns no public evidence from no search performed or ambiguous data.
3. Extract structured normalized scope and period. Verify candidate amount
   against its specific text (multiple numbers require adjacency to the metric).
   Preserve lower bounds (>, >=), currency, customer/user type, and forecast/
   contracted/deployed distinction. Never equate GMV/backlog with revenue.
4. Use per-family gaps and existing budget/cooldown scheduler; cap candidate
   downloads, cache immutable source receipts, reserve capacity for authoritative
   sources and prioritize leaders with few families. The pilot query planner
   is pure and does not schedule live searches or access a paid search API.
5. Independently evaluate precision/recall and coverage. Keep 45/50 >=3 families
   as an objective, not a fabrication quota. Unrecoverable values remain missing.

## Historical review

Actual local inventory: 16,610 historical rows; 7,771 (46.8%) across 596 company
records flagged for review of supporting evidence. Reasons include 2,403
unevidenced round-stage rows, 2,036 improperly scoped funding rows, 1,272 missing
receipt flags, 1,139 missing round context flags, 606 ambiguous funding amount
bindings, 250 currency/units flags, and other issues. Counts overlap because
an observation can have multiple supporting receipts. These are conservative
review flags, **not** a declaration that every affected row is false.

SHA-256 manifests across all existing claims/history/events were unchanged before
and after the overlay run.

Safe migration sequence:
- Preserve historical JSONL and exact receipt IDs; store append-only correction
  metadata keyed by immutable content-addressed history IDs, distinguishing
  missing receipt, rejected receipt and dependent derived claim. No backdated
  events or substituted historical numbers. A reviewed replacement must carry a
  new receipt ID and explicit supersedes link, with evidence and review date.
- Before switching production, apply the overlay to historical outputs and
  charts, suppress suspect old event/digest headline numbers when supporting
  snapshots cannot be verified, and ensure audit tools can still expose
  appropriately flagged original quotes. Do not simply rely on a current
  accepted figure to certify all historical points.
- Test every public surface for no leakage (MCP history/events, HTML sparklines,
  digests, JSON-LD, machine-readable feeds), alias lifecycle and fresh data
  rollback. The supplied history masking helper is pure and tested but is
  **not yet wired into live history, events or public charts**. Do not publish
  repaired snapshots until reviewed migration/corrections and serving review pass.

## Subsequent isolated serving/domain checkpoint

Strict issuer crawl-domain validation now rejects unsafe/malformed/shared strings
without guessing a corrected URL; company-site collection skips them, official-first
article ranking excludes them, web cards omit bad links and MCP returns an explicit
quarantined website status. Original stored website text is preserved for audit.
This detects 63 malformed/non-dedicated website fields out of 703 canonical private
profiles; 28 more are missing. Of 1,553 watchlist records, 160 contain rejected
domains. Review candidates in batches against official issuer evidence, not by
blindly editing the corrupt strings. A reviewed SEC lifecycle flag for Bright Health
is included, without automatically renaming/merging or treating acquisition EV as
current equity.

Public history and chart views now invoke a conservative receipt validator at read
time; missing or invalid support produces a withheld historical point while raw
storage stays unchanged. MCP event/digest presentation masks numeric deltas unless
both historical values have eligible snapshots; no implied falsehood from missing
evidence. Normal publication also suppresses changes caused merely by correcting a
previous rejected claim or reusing old source evidence. Existing immutable historical
digest files in the source repository are not rewritten: they remain raw archival
artifacts, not verified feeds. Before deploy, review all generated public outputs
with a copied local dataset, verify no public links to raw historical numeric
artifacts, and independently verify receipt-complete event attribution (numeric
snapshot matching is conservative but not a proof of the specific event).

## Full copied-data rehearsal and bounded automatic route

```sh
openpitch rehearse-migration /tmp/openpitch-new-copy --pilot docs/quality-pilot/official-source-sample.json
```

Actual replay on the committed corpus, not live collection: 703 canonical private
issuers processed, zero missing-receipt-file failures, 7 added receipt objects
(6 reviewed source receipts and 1 derivation), no appended history rows or events.
All original source hashes matched; copied history/events/digests matched their
original bytes. Old claims remain a prefix of each copied claim file with
original identifiers, invalid evidence and prior derived receipts intact.
Repaired profile processing dates are preserved, funding sidecars rebuilt and
copy-only ranks recomputed without fictional universe entries/exits.

| Metric | Before | Repair | Reviewed receipt replay |
|---|---:|---:|---:|
| All profiles ≥3 independent families | 112 | 103 | 106 |
| All usable fields | 1,147 | 1,107 | 1,112 |
| All withheld fields | 766 | 3 | 3 |
| Fixed gate-ranked top50 ≥3 independent families | 36 | 33 | 36 |
| Fixed gate-ranked top50 usable fields | 188 | 181 | 186 |
| Fixed gate-ranked top50 withheld fields | 95 | 2 | 2 |

This full rehearsal uses the fixed **gate-vetted** top50 (not the raw valuation
ranking used in the earlier diagnostic). It shows the pilot can recover lost
coverage without lowering standards, but still does not exceed original
independent-family completeness or reach 45/50. Replayed dynamic top50 was
36/50 with 186 usable fields. Building from the copy generated 65 company HTML
pages with no raw history/events/digest/claims files in public output. Of the
latest 50 MCP events, 24 were withheld by history/current evidence safeguards.
Three replayed new metric queries (Checkout headcount, Airwallex revenue growth,
Devoted members) returned ok. Rejected source quotes are now omitted from public
HTML; the original flagged audit receipt remains available in the provenance tool.

Automated route: the existing bounded gap-order scheduler prioritizes missing
independent people, traction and operating-economics families when a dedicated
issuer domain exists. Its deterministic official-source branch uses the shared
query planner for headcount, members and revenue growth, one issuer-scoped RSS
query and at most three HTTPS same-issuer fetches. Redirects fail closed; found
quotes must bind an exact amount, metric, same-sentence issuer subject and
source date visible in the body. Upcoming/approximate/subgroup data are rejected.
Newly auto-discovered domains are not treated as official until independently
reviewed; no added LLM calls. The live route has a hermetic mocked source test,
including forged host, redirected source and other-entity subject rejection.
The six real reviewed pilot receipts were replayed through the separate
reviewed-evidence evaluator; they are not represented as live hits of the
automatic grammar. Coverage/yield of the automated branch must be measured
with actual budget-limited source feeds before release, and more nuanced
sentence/date/scope formats will require incremental tested expansion.

## Live issuer-sitemap discovery pilot (read-only)

The previous bounded Bing RSS tests returned no issuer candidates for Devoted,
Checkout and Airwallex. Replacing the official operating-metric discovery branch
with issuer-owned sitemap/feeds avoids relying on a third-party news index.
The adapter checks robots.txt, prioritizes known relevant issuer source receipts,
follows at most three same-host declared index/feed files, and fetches at most
three official article bodies. It does not follow redirects, has per-request
timeouts, a 45-second batch deadline, bounded byte sizes, refuses DTD/entity
expansion, and fails closed on robots errors/rate directives and wildcard
disallows. No LLM calls. Sitemap modification dates order discovery only;
publication metadata/visible date are verified before extracting a claim.
Conflicting original press dateline and CMS publication metadata are deferred
rather than silently assigned an incorrect observation date. Gap state can retain
source discovery counts/selected URLs and rejection reasons.

Actual bounded read-only final pilot, Dec 26 2026:

| Issuer/metric | Issuer candidates | Bodies checked | Dated bodies | Accepted claims | HTTP requests |
|---|---:|---:|---:|---:|---:|
| Devoted / membership | 69 | 3 | 2 | 1 | 6 |
| Checkout.com / global workforce | 994 | 3 | 2 | 0 | 7 |
| Airwallex / global workforce | 678 | 3 | 2 | 0 | 7 |

Devoted's October 1 issuer release (https://www.devoted.com/resources/new-funding-growth-oct-2026/)
yielded 538,000 reported members as of September 2026, exactly matching the
previously reviewed receipt ID. The candidate now emerges automatically from
sitemap discovery, generic explicit issuer-shorthand binding and metric-specific
grammar, not a stored per-company number. No duplicate is added when that
receipt already exists.

Checkout's relevant source was found automatically
(https://www.checkout.com/newsroom/checkout-com-reaches-750m-in-annualised-net-revenue-for-2026-and-increases-profitability),
but original September press dateline conflicts with the later machine-readable
November publication metadata; its 2,300 employees were not accepted as
automatically date-verified. Other selected topics did not yield exact issuer
headcount. Airwallex's root → global → blog sitemap required three index levels;
candidates and bodies were retrieved but strict date/subject/metric binding
returned no eligible headcount. Candidate generation is no longer the principal
bottleneck for these pages; publication-vs-event date semantics and indexing
relevance remain important.

The earlier intermediate run recovered the Checkout number with the wrong
metadata date; it is **not counted** in final yield. Final verified live yield is
1 of 3 issuers, one new candidate receipt (already seen in the reviewed pilot),
versus zero in the earlier RSS-only test. No production writes, user keys,
paid API calls, or deployment. The 45/50 completeness target remains unmet.

## Controlled release gate

Manual daily-refresh dispatch now accepts `quality_repair=true` and
`quality_repair_base=<exact approved main checkout SHA>`, mutually exclusive
with publish_only. The repair path clears collection credentials and skips
discovery, classification, and live collection. It validates a separate copy
before syncing only company/claim/funding-ledger JSON and the named quality
reports. Existing index, universe and all profile metadata (including rank,
attention score and processing date) remain preserved byte-for-byte or
field-for-field; gate-ranked top50 calculations remain diagnostic. The input
checkout SHA and data fingerprint must agree; the workflow rechecks main
before committing. It builds both Pages artifacts before committing; a failed
quality-repair build or upload prevents deploy. No history/events/digest/cache
archive files are modified. Repeating against the identical validated output
fingerprint and pilot manifest is an idempotent no-op.

Approval gates: current canonical private corpus exactly 703; no failures;
source/archive/rank preservation and receipt prefix intact; full snapshot ≥1112
usable fields, ≥106 profiles with three independent families, ≤3 held fields;
both fixed and refreshed gate-ranked top50 ≥36 profiles with three independent
families, ≥186 usable fields, ≤2 held fields. Any deviation below these minimums
blocks release rather than silently changing the approved data. This is a
minimum release-regression threshold, not the long-term 45/50 objective.

Compatibility: a notable-customer snapshot is serialized as
`{"names":["Example"]}`, not a top-level array. The legacy 0.1.7 client can parse
the envelope with its original numeric/string/dict/null union (older code may
withhold the unfamiliar structured field, but will not fail the profile read).
The current extraction cache is versioned; current reconciliation validates
the exact names and UI renders the names list. The controlled migration checks
every company/claim value for prohibited top-level arrays.

Actual staged release on a separate copy passed all thresholds, preserved every
source/archive byte and metadata field, and reproduced the same output fingerprint
on a second run with the no-op guard. Both GitHub Pages and Cloudflare builds
generated 65 company pages. No production mutation or deploy was performed by
the rehearsal.
