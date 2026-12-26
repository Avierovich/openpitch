# Independent private issuer lifecycle

The ranking is for independently valued private issuers. A confirmed own listing,
whole-issuer acquisition, or closed combination removes the issuer from active
private rankings and candidate/collection queues. An announced transaction,
minority investment, and selective asset sale do not by themselves establish a
closed whole-issuer exit. Unknown or unclear status is not proof of private
independence. Broader AI fit and coverage are separate questions.

`config/lifecycle_review.yaml` records human-reviewed source URLs, event type,
state, effective/announcement dates if verified, parent/control status and issuer
exchange/ticker if actually listed. An existing own listing always takes
precedence over pending deal information. Never assign the acquirer's ticker to
a subsidiary. A listing receipt can establish status without establishing the
first trading day. An uncertain existing valuation that is deal consideration
may be explicitly held independent of numeric plausibility (currently Hugging Face).

Discovery checks reviewed issuer IDs, alias mappings and issuer domains. Historical
pages keep dated archived source estimates, explicitly not current equity value or
market cap, and retain the receipt links. Private-rank cards, current AI feed, market
map, current comparisons and bulk MCP lists omit exits. Search and exact MCP lookup
remain available; archived values are separate from current fields. Existing
installed MCP versions predating this change will need upgraded code; the data
rank metadata alone cannot retrofit their filtering semantics.

The quality report scans dated local source receipts for possible completed
lifecycle events using conservative issuer-name and event-phrase matching. These
are review leads, not proof of closure; they cannot discover a deal that is absent
from stored receipts or has ambiguous wording. Later dated, unreviewed receipts can also flag a
possible closing for an announced or other non-exit record. Review each original source and
add or update a registry row only once verified. Do not silently turn rumours, plans or
asset transfers into company exits. No paid calls or new source fetches are needed
for this scan; existing SEC discovery guard remains independent.

## Metadata-only reindex

Use a fresh isolated main checkout/copy. Dry-run:
`PYTHONPATH=src python -m openpitch.lifecycle_reindex`.
After review, run with `--apply` against that copy. The script reads local
profile shards, rewrites only three ranking fields (never the financial records),
updates the universe and canonical manifest, and regenerates the quality report.
Validate the complete copied corpus and hashes of claims/history/events/digest/
funding ledger before staging. Publish only from the reviewed committed result;
do not use the live collection runner to force a lifecycle-only correction.

The static dashboard sorts by served valuation; the VC attention universe uses
its existing valuation/funding signal policy. Both apply the same lifecycle rule.
On the Dec 26 base the reindex and dashboard selections agreed (50 cards).

For an approved metadata-only production rollout after merging, dispatch
`daily-refresh` on the exact reviewed main head with `lifecycle_reindex=true`
and `lifecycle_reindex_base=<exact main SHA>`. This is mutually exclusive with
publish-only and quality-repair modes. Both dashboard builds must succeed before
the restricted metadata commit; live collection and LLM credentials are disabled
for that mode. Verify the remote head and unchanged archive before deployment.
