---
name: run-openpitch
description: Operate the OpenPitch pipeline and interfaces — build the dataset, run the live refresh, serve the MCP server, build the dashboard, and run tests. Use when asked to run, refresh, seed, serve, or test OpenPitch, or to regenerate its data/dashboard.
---

# Run OpenPitch

Prescriptive runbook for operating the OpenPitch pipeline. The git-tracked
`data/` tree is the database; everything is reproducible and zero-cost.

## 0. Environment (once)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[pipeline]"        # core + Gemini provider
```

Secrets go in a gitignored `.env` (never commit it):
- `LLM_API_KEY` — free Gemini key (extraction). Only live extraction requires it; offline build, reindex and MCP do not.
- `GROQ_API_KEY` — free Groq key (hosted Whisper transcription). Optional.
- `OPENPITCH_SEC_USER_AGENT` — `OpenPitch/0.1 you@example.com` (EDGAR fair-access).

## 1. Build a seed rehearsal (offline, no key)

Use a throwaway copy of the dataset, never the live data tree.

```bash
OPENPITCH_LOCAL_ONLY=1 OPENPITCH_DATA_DIR=/path/to/isolated/seed-copy openpitch seed
```
Produces company profiles, history, events, digest, universe and index in that copy.

## 2. Live refresh (needs LLM key + network)

Before running a live pass, read the newest `AGENTS.md` handoff and verify the
checked-out revision includes the bounded collector and lifecycle overlay.
Do not execute this on an older or dirty shared worktree. Use an isolated
checkout and explicitly authorized source collection only.

```bash
# Routine collection on the full checked-out corpus, no remote file fallback:
OPENPITCH_LOCAL_ONLY=1 openpitch run --max-source-items 25 --transcriptions 1 --max-runtime-minutes 45
# Narrow, budgeted example (when live source collection is authorized):
OPENPITCH_LOCAL_ONLY=1 openpitch run --ids openai,mistral --max-source-items 15 --transcriptions 0 --max-runtime-minutes 10
```

A positive runtime budget activates per-issuer and external-operation deadlines
and enables rotation of routine attempts (explicit IDs are not rotated). The
Ubuntu scheduled workflow adds a 60-minute process guard; do not assume GNU
`timeout` is installed on macOS. Do not use bare `openpitch run` for a live
full-universe refresh. Do not run `seed` or `run --offline` against the live
database to force a correction; both rebuild from seed evidence.

For lifecycle-only repair, do not recollect sources. In the isolated checkout:
```bash
OPENPITCH_LOCAL_ONLY=1 python -m openpitch.lifecycle_reindex          # read-only preview
OPENPITCH_LOCAL_ONLY=1 python -m openpitch.lifecycle_reindex --apply  # reviewed copy only
```
Follow `docs/LIFECYCLE.md` for the guarded exact-main-SHA deployment, only after
approval and CI. The reindex changes rank metadata only; it does not advance
source freshness. New lifecycle review leads, including later evidence for a
pending announcement, need source verification before marking an exit.

Stages: collect → transcribe → extract (batched) → derive → reconcile → publish.
Fail-isolated per company. Scoring is global (ranks the full committed set).

## 3. Build the dashboard + A2A card

```bash
openpitch build-dashboard           # -> dashboard/dist/ (open index.html)
```

## 4. Serve the MCP server (read-only, no LLM, no key)

```bash
openpitch-mcp                       # stdio MCP server over committed data
```
Register it: `claude mcp add openpitch -- openpitch-mcp` (Claude Code) or add
`[mcp_servers.openpitch]` to `~/.codex/config.toml`. For packaged clients, verify
the explicitly released version rather than assuming `uvx openpitch-mcp` has
updated (the tool cache may retain an older build). Restart the running MCP
process after an approved upgrade. Website deployment does not release or
upgrade the MCP package.

## 5. Test & verify

```bash
PYTHONPATH=src pytest tests/ -q     # full suite
openpitch quality-report            # data-quality gaps -> data/quality/report.md
```

## Guardrails

- Never commit `.env` or real secrets (DATA-POLICY).
- Prefer published transcripts; transcription stores only short phrases, never full transcripts.
- Respect source ToS / robots; official APIs and RSS first.
- Data is probabilistic public-source intelligence — every figure keeps its source + confidence.
