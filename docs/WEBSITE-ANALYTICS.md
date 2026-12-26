# Website and repository adoption snapshots

The OpenPitch operator can keep separate daily observations at no additional
service cost, using Cloudflare's free Web Analytics, Cloudflare GraphQL
and GitHub's public-repository Actions runners. No new client-side telemetry
is added by this script. This is **not** the opt-in MCP usage telemetry
documented in [USAGE-ANALYTICS.md](USAGE-ANALYTICS.md).

## What we store, and what it means

Each source has its own observation (version 1, UTC date and explicit
half-open window). Values are site-wide counts only:

| File | Source | Meaning |
|---|---|---|
| `data/traffic/cloudflare_web.jsonl` | Web Analytics browser beacons | Page-load count and visits for the chosen site tag and exact apex host. Cloudflare's bot filter is applied. A visit means a page view arriving externally/directly, not a unique person or necessarily a session. Script blockers, JS-disabled browsers, synthetic browser traffic and sampling affect coverage. |
| `data/traffic/cloudflare_edge.jsonl` | Zone HTTP analytics | All client-originated edge requests received at the exact apex host, including assets, API clients, robots and requests not resulting in web page loads. |
| `data/traffic/cloudflare_ai.jsonl` | Zone HTTP analytics | Count matching a fixed list of known AI-associated user-agent substrings (documented in script). Free-tier matching is not identity verification, may omit crawlers, and may count spoofed UAs or assistants. The OR filter prevents summing overlapping UA matches. This is a subset of edge requests, not human visits or AI referral traffic. |
| `data/traffic/github.jsonl` | GitHub REST | Separate daily view and clone counts and daily uniques for the repository from the 14-day traffic endpoints. A separate point-in-time record tracks stars, forks and subscribers. These are repository adoption signals, not website or MCP usage. |
| `data/traffic/pypi.jsonl` | PyPI Stats daily overall downloads | Daily `openpitch-mcp` package downloads excluding known mirrors. Downloads can include repeat installs, automated CI, retries and upgrades, and are not unique installations or actual MCP calls. |

Never add these categories together or infer humans by subtracting AI from edge
requests. The site host restriction excludes `www` redirect requests, previews,
and legacy aliases. No raw IPs, country, referrer, query string, URL paths,
full UA, device data, identities or token values are obtained or committed by the
script. It sends only fixed aggregate GraphQL queries to the Cloudflare API and
uses GitHub's daily aggregate endpoints and PyPI Stats' package-level daily aggregates; the raw API response and error messages
are not logged. The repository is public: even the resulting daily aggregates
are publicly visible and may remain in history. Do not enable if public aggregate
publication is not acceptable. This workflow does not alter privacy settings,
enable a new tracking script, or manage cookies.

Cloudflare observations are sampled estimates. On GraphQL/HTTP errors, missing
configuration, invalid metrics, or empty results, the script records
`status: unavailable` and null metrics, with a bounded, non-sensitive reason.
A returned explicit numeric zero is a valid observation; an empty dataset is not
assumed to mean zero. A successful rerun replaces that day's observation,
but a failed rerun never replaces earlier successful data. No fabricated backfill
is created; the operator can rerun an older UTC day while still within provider
retention. GitHub metadata has `observed_at`, not a fabricated daily window.

GitHub can publish the latest complete day late (the traffic panel and API may
temporarily stop at the day before yesterday). Each run fetches views and clones
once each and imports only explicitly dated UTC-midnight observations within a
14-day provider window anchored to the latest completed date it returns. To
allow up to two days of reporting lag, the earliest permitted date is 16 days
before today's UTC date; the partial current day is always excluded. For example,
on December 26, a provider series ending December 24 may retain December 11–24,
rather than discarding December 11 solely because the wall clock advanced.
An oversized response cannot widen the 14-day provider window or 16-day age cap. If the requested day is absent, it is
recorded as unavailable, not zero. Other absent days create no new records.
When a later API response includes yesterday's missing date, the successful
observation replaces the earlier unavailable entry. Invalid or duplicate dated
rows are unavailable and do not replace prior success; out-of-window,
non-UTC-midnight and malformed timestamps are ignored. The API's rolling
totals and rolling unique counts are never imported as daily values. Historical
daily uniques cannot be summed to obtain 14-day unique users. `--day` selects
the other providers' day and the GitHub day to flag if absent, but GitHub always
imports the bounded rolling series. A delayed provider date outside these bounds cannot be recovered by this collector.

## One-time free setup

Create dedicated read-only credentials; never use the production Pages deploy
token, a global Cloudflare key, or a broad GitHub PAT.

1. In Cloudflare, enable Web Analytics on the OpenPitch production site; verify
   its beacon works on `getopenpitch.com`, and locate its Web Analytics **site tag**
   (site ID, not the zone ID or beacon secret). If enabling via Cloudflare Pages,
   a redeploy may be needed. Check real browser traffic on the panel before
   interpreting the first snapshot. Configure the site's privacy policy separately.
2. Cloudflare account-scoped token: **Account > Account Analytics > Read**,
   resource Include only the account hosting OpenPitch. Store as GitHub Actions
   secret `OPENPITCH_CF_ACCOUNT_ANALYTICS_TOKEN`.
3. Cloudflare zone-scoped token: **Zone > Analytics > Read**, resource Include
   only the `getopenpitch.com` zone. Store as Actions secret
   `OPENPITCH_CF_ZONE_ANALYTICS_TOKEN`.
   No edit permission, DNS, Workers, billing, account settings, or Pages permission
   is needed for these aggregate queries. Account analytics scope covers analytics
   in the selected account as a whole; the script further filters to the single site.
   If that broader access is unacceptable, leave the account token unset and
   collect only zone data.
4. In repository Actions variables set `OPENPITCH_CF_ACCOUNT_ID`,
   `OPENPITCH_CF_ZONE_ID`, and `OPENPITCH_CF_RUM_SITE_TAG`. These identifiers
   are not API authentication secrets. Do not paste actual credential values into
   issue comments, commit messages, docs, terminal logs, or chat.
5. For GitHub views/clones, create a fine-grained GitHub PAT scoped just to
   `Avierovich/openpitch`, **Repository permissions → Administration: Read-only**.
   GitHub's automatic metadata read permission suffices for the repo metadata;
   the built-in Actions token cannot request Administration read. Store the
   PAT as `OPENPITCH_TRAFFIC_TOKEN`; if absent the workflow tries the built-in
   token and reports unavailable as appropriate. No write PAT is necessary.
6. Review the repository's main-branch rules and whether the built-in
   Actions token can push an aggregate-only commit. The hosted public-repo
   job runs at 04:15 UTC (08:15 UAE) and uses the existing refresh concurrency
   group to serialize pushes. If branch protection rejects the push, do not
   bypass protection or widen credentials automatically. The workflow only runs
   on the official repository's main branch. It no longer depends on completion
   of the potentially long data-refresh pipeline.

## Verification

The script only needs Python 3.11+ standard library. With no credentials, verify
a historical completed day using a temporary output path:

```sh
env -u OPENPITCH_CF_ACCOUNT_ANALYTICS_TOKEN -u OPENPITCH_CF_ZONE_ANALYTICS_TOKEN \
    -u OPENPITCH_TRAFFIC_TOKEN -u GH_TOKEN \
    python3 scripts/snapshot_analytics.py --day 2026-12-24 --output /tmp/openpitch-snapshot-smoke --skip-pypi
python3 -m pytest tests/test_analytics_snapshot.py -q
```

The first authorized live check must confirm free-tier entitlements and the exact
GraphQL response in this account. Validate the single day's aggregate against the
Cloudflare panels for the same host, site tag and UTC window. If GraphQL entitlement,
schema or authentication rejects a query, the stored result is unavailable, not
zero; do not silently change the query to include other sites. After the first
successful Actions run, inspect the aggregate-only commit and check that each source
has one observation and no raw data. A failed push or workflow is a separate
operational failure; investigate logs, not traffic counts.

## Limits and first-party references

- [Cloudflare GraphQL token auth](https://developers.cloudflare.com/analytics/graphql-api/getting-started/authentication/api-token-auth/)
  and [token permissions](https://developers.cloudflare.com/fundamentals/api/reference/permissions/).
- [GraphQL limits](https://developers.cloudflare.com/analytics/graphql-api/limits/):
  Free zone supports adaptive HTTP groups; retention at least 31 days, query
  window varies by entitlement. Default 300 GraphQL requests/5 minutes,
  in addition to general API rate limits. Only three one-day queries are made
  daily. Use [settings node](https://developers.cloudflare.com/analytics/graphql-api/features/discovery/settings/)
  for actual limits before any backfill. RUM's exact account query eligibility
  must be verified against the actual account. Its
  [FAQ](https://developers.cloudflare.com/web-analytics/faq/) states unsampled
  beacon data lasts seven days and is condensed for long-term storage
  (roughly 10%); adaptive query-level sampling may still apply. It does not
  give a universal long-term limit here.
- [Web Analytics data and metrics](https://developers.cloudflare.com/web-analytics/data-metrics/high-level-metrics/),
  [data collection](https://developers.cloudflare.com/web-analytics/data-metrics/data-origin-and-collection/),
  [dimensions](https://developers.cloudflare.com/web-analytics/data-metrics/dimensions/),
  [available dataset names](https://developers.cloudflare.com/data-localization/metadata-boundary/graphql-datasets/),
  [Pages site enablement](https://developers.cloudflare.com/pages/how-to/web-analytics/).
- [AI Crawl Control GraphQL](https://developers.cloudflare.com/ai-crawl-control/reference/graphql-api/)
  and [bot reference](https://developers.cloudflare.com/ai-crawl-control/reference/bots/):
  User-agent match is available free; verified bot-detection IDs require Bot
  Management. No paid referrer-domain filters are used. This is not an exhaustive
  measure of AI discovery or citation frequency.
- [GitHub repository traffic endpoints](https://docs.github.com/en/rest/metrics/traffic):
  14-day traffic window; fine-grained token admin read requirement. GitHub traffic
  is not PyPI downloads. Referrers are intentionally not collected to avoid
  unnecessary attribution detail.
- [PyPI Stats API](https://pypistats.org/api/) and [FAQ](https://pypistats.org/faqs):
  query the package-specific overall endpoint with `mirrors=false`, select
  only the exact UTC date's `without_mirrors` count, and never confuse downloads
  with installations or users. No credentials or paid service required. Data
  is retained for 180 days and updated once daily starting around 01:00 UTC;
  the scheduled job requests it once per day. The service rate-limits IPs;
  rate-limit failures are recorded as unavailable. If yesterday's data has
  not arrived, rerun the date later when it is within retention.
