# Optional MCP usage counts

**Off by default.** No analytics collector is built into the address list. A standard
installation neither records nor reports usage. Ordinary dataset fetching is separate.
This feature applies to the MCP server process, not the website, Python API or pipeline.

## Choose the mode yourself

Set environment variables for this server only, then restart it. For example, this
entry uses the executable from the checkout installed in your environment:

```json
{
  "mcpServers": {
    "openpitch": {
      "command": "openpitch-mcp",
      "env": {"OPENPITCH_USAGE": "local"}
    }
  }
}
```

- Unset or unrecognized mode: off. Any nonempty `DO_NOT_TRACK` or
  `OPENPITCH_NO_TELEMETRY` disables both modes, even if a URL is present.
- `local`: store totals only in `~/.local/state/openpitch/usage.sqlite3`. No analytics
  network traffic. A collector URL is ignored. View the past 30 UTC days with
  `python -m openpitch.mcp_server.usage_cli report`. To erase your history, stop
  the server and delete that file. Previous local activity is never uploaded.
- `share`: **only** if you agree to send reports to a trusted operator, also set
  `OPENPITCH_USAGE_URL` to their full HTTPS URL ending in `/v1/usage`. No fallback
  destination. Never put secrets in this URL. No redirects, retries or offline queue.
  There is no default OpenPitch collection service. Do not enable this for someone else.

### Extended reporting (separate opt-in)

Add `OPENPITCH_USAGE_EXTENDED=1` alongside either mode to enable all three features
below. The flag alone does nothing. Without it, the original shutdown-only report
and format stay unchanged. To try it locally, use this server environment:

```json
{"OPENPITCH_USAGE":"local","OPENPITCH_USAGE_EXTENDED":"1"}
```

- **Handler time:** counts per tool in four millisecond ranges: `lt10` (<10),
  `10_99` (10 to <100), `100_999` (100 to <1,000), `ge1000` (1,000 or more).
  This measures the handler, including failed calls, not end-to-end client latency.
  No exact time, per-call record or timing by outcome is kept.
- **CI environment:** `ci_signal` is `detected` if any of `CI`, `GITHUB_ACTIONS`,
  `GITLAB_CI`, `CIRCLECI`, `BUILDKITE` or `TF_BUILD` is `1` or `true`
  (case-insensitive), otherwise `not_detected`. No raw flag, provider, build ID,
  repository or host is sent. This does not override the declared mode. Neither
  value determines whether a human or bot initiated the work.
- **Daily batches:** a background worker flushes completed calls every 24 hours
  while the MCP server runs. On exit only the remaining calls are flushed. Empty
  intervals send nothing. No external scheduler or process survives server exit.

Separately, `OPENPITCH_USAGE_LOG=1` enables local JSON delivery diagnostics on
stderr for either enabled mode. Each attempt logs only the event, a local or
masked HTTPS destination and accepted/failed status. It does not log labels,
tool inputs, results or exception text. Both extra flags default to off.

To withdraw, remove the mode, URL and optional labels and restart the server.
Changes to a launcher configuration do not reach an already running process. On normal
exit the old process can still submit its final batch. Previously aggregated remote
counts cannot be attributed back to an individual for deletion.

## What the operator sees

By default an opted-in active process emits one batch on orderly shutdown.
Only calls entering the eight registered MCP handlers count. Tool discovery, protocol
validation failures, downloads and direct Python API calls do not. Abnormal termination,
a failed delivery or a long-running process can leave the report incomplete. A failed
call can count as an error. There is no stable identifier or cross-session linkage.

Standard report without labels:

```json
{"v":1,"calls":{"search":{"ok":3},"get_metric":{"not_found":1,"withheld":1}}}
```

Extended report (first active batch):

```json
{"v":2,"prior":"none","ci_signal":"not_detected","calls":{"search":{"ok":3}},"latency_ms":{"search":{"lt10":2,"10_99":1}}}
```

Later batches omit all labels, including the CI signal. The field `prior` says only
whether this process has had no acknowledged batch (`none`), one or more but no
successful tool call in them (`active`), or at least one successful call in an
acknowledged batch (`success`). This state is in memory only. Failed batches are
discarded, not replayed. Lost acknowledgments can cause overcounting.

Allowed outcomes are `ok`, `not_found`, `withheld` and `error` (other statuses or
exceptions). A count caps at 10,000 per tool/outcome per batch. Only the top-level
status counts, not the quality of the answer or the number of rows. No prompts,
arguments, companies, queries, tool output, exception text or local timestamps are sent.

Optional, independent declarations for a session. Omit anything you do not want
recorded, especially in mixed-use environments. Invalid values are dropped.

| Variable | Accepted values |
| --- | --- |
| OPENPITCH_USAGE_COUNTRY | Uppercase ISO two-letter code, e.g. GB. A bot operator can designate the deployment country. |
| OPENPITCH_USAGE_ROLE | founder, investor, analyst, researcher, engineer, journalist, student, operator, other |
| OPENPITCH_USAGE_MODE | manual, human-directed-agent, scheduled, ci, other |

These are not verified attributes. For automated clients, use the mode for the
workload and leave role blank unless an operator voluntarily supplies their role.
No IP lookup, profession prediction, machine fingerprint or parsing of MCP inputs.
When shared, labels and counts travel in the same HTTPS request; like any network
request, it exposes a source IP and timing to the receiving infrastructure. The
included receiver stores only separate daily totals, never a per-session row or
a role-by-country-by-tool breakdown. A small group can still be recognizable.

## Running the optional receiver

Install this checkout with `pip install -e ".[collector]"`. Use a dedicated account,
a private directory outside any served tree and a restrictive file creation mask.
On the collector host, for example:

```sh
python -m openpitch.mcp_server.usage_cli serve --db /var/lib/openpitch/usage.sqlite3
python -m openpitch.mcp_server.usage_cli report --db /var/lib/openpitch/usage.sqlite3
python -m openpitch.mcp_server.usage_cli purge --db /var/lib/openpitch/usage.sqlite3
```

Upgrade the receiver **before** enabling extended sharing. Both payload versions
use POST `/v1/usage`; older receivers reject version 2. No automatic downgrade.
The service binds to loopback on port 8765 and accepts only that POST route. It
has no network read endpoint. Before sharing an endpoint, put it behind HTTPS,
disable request/IP/body logging throughout the proxy chain, enforce request rate
and size limits (2 KiB), and publish the operator, purpose, retention and withdrawal
instructions. Do not permit query strings. The app disables access logs and does not
trust forwarded IPs. Reports are unauthenticated and can be forged or duplicated.
Restrict database and backup access. Do not use submission totals as billing records.

Calls are summed by tool and outcome. For extended batches the report also shows
`latency_ms` by tool with the range in the `outcome` column. Active sessions count
the first accepted batch per process. Sessions with success count the first
accepted batch with an `ok` per process. These events can fall on different days
or in different reporting windows, so their ratio is not a success rate. Country,
role and mode are separate session counts with an unspecified bucket. CI signal
counts only extended sessions. The local report hides each of these labels
below five sessions; this is not a
guarantee of anonymity or five distinct participants. Never publish sparse totals.
Day means UTC receipt date. The report covers today plus 29 prior days. Rows expire
on the next write; schedule the purge command daily on the collector for removal
during idle periods and apply the same retention to backups. Local users may run
purge without --db. A session is not an installation, a person or a repeat user.
