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

To withdraw, remove the mode, URL and optional labels and restart the server.
Changes to a launcher configuration do not reach an already running process. On normal
exit the old process can still submit its final batch. Previously aggregated remote
counts cannot be attributed back to an individual for deletion.

## What the operator sees

One batch on orderly shutdown of an active process. An idle process sends nothing.
Only calls entering the eight registered MCP handlers count. Tool discovery, protocol
validation failures, downloads and direct Python API calls do not. Abnormal termination,
a failed delivery or a long-running process can leave the report incomplete. A failed
call can count as an error. There is no stable identifier or cross-session linkage.

Example without labels:

```json
{"v":1,"calls":{"search":{"ok":3},"get_metric":{"not_found":1,"withheld":1}}}
```

Allowed outcomes are `ok`, `not_found`, `withheld` and `error` (other statuses or
exceptions). A count caps at 10,000 per tool/outcome per session. Only the top-level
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

The service binds to loopback on port 8765 and accepts only POST /v1/usage. It
has no network read endpoint. Before sharing an endpoint, put it behind HTTPS,
disable request/IP/body logging throughout the proxy chain, enforce request rate
and size limits (2 KiB), and publish the operator, purpose, retention and withdrawal
instructions. Do not permit query strings. The app disables access logs and does not
trust forwarded IPs. Reports are unauthenticated and can be forged or duplicated.
Restrict database and backup access. Do not use submission totals as billing records.

Calls are summed by tool and outcome. Active sessions count accepted batches with a
call; sessions with success count batches containing any ok response. Country, role
and mode are separate counts of sessions, including an unspecified bucket. The
local report hides demographic/mode labels below five sessions; this is not a
guarantee of anonymity or five distinct participants. Never publish sparse totals.
Day means UTC receipt date. The report covers today plus 29 prior days. Rows expire
on the next write; schedule the purge command daily on the collector for removal
during idle periods and apply the same retention to backups. Local users may run
purge without --db. A session is not an installation, a person or a repeat user.
