"""Storage / IO layer — read & write the git-tracked `data/` database (FRD §3, §10).

JSON for documents, JSON Lines for append-only history and the event feed.
Everything round-trips through the Pydantic models in `models.py`.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from . import paths
from .models import Claim, Company, Event, ResolvedValue
from .paths import data_dir


# ── low-level helpers ────────────────────────────────────────────────────────


def _ensure(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def _data_file(relpath: str) -> Path | None:
    """Local data file if present, else the remote-cached copy (no-clone installs)."""
    local = data_dir() / relpath
    if local.exists():
        return local
    return paths.resolve_remote(f"data/{relpath}")


def atomic_write_text(path: Path, text: str) -> None:
    """Write `text` so readers never observe a partial file.

    `Path.write_text` truncates-then-writes, so a concurrent reader (e.g. a
    dashboard build racing a `run` that rewrites company JSON) can catch the file
    empty and crash with JSONDecodeError. Writing to a temp file in the same dir
    and os.replace()-ing it in is atomic on POSIX: readers see the old complete
    file or the new complete file, never an empty/torn one.
    """
    _ensure(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=path.suffix or ".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_json(path: Path, obj) -> None:
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n")


def _read_json(path: Path | None):
    return json.loads(path.read_text()) if path and path.exists() else None


def _append_jsonl(path: Path, rows: list[dict]) -> None:
    _ensure(path.parent)
    with path.open("a") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def _read_jsonl(path: Path | None) -> list[dict]:
    if not path or not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ── companies ────────────────────────────────────────────────────────────────


def write_company(company: Company) -> None:
    exclude = {"listing"} if company.listing is None else None
    _write_json(
        data_dir() / "companies" / f"{company.id}.json",
        company.model_dump(mode="json", exclude=exclude),
    )


def read_company(company_id: str) -> Company | None:
    raw = _read_json(_data_file(f"companies/{company_id}.json"))
    return Company.model_validate(raw) if raw else None


def write_index(company_ids: list[str], aliases: dict[str, str] | None = None) -> None:
    """Manifest of raw audit ids plus canonical redirects for remote MCP consumers."""
    manifest = {"companies": sorted(company_ids)}
    if aliases is not None:
        manifest["issuer_aliases"] = dict(sorted(aliases.items()))
    _write_json(data_dir() / "index.json", manifest)


def read_index_aliases() -> dict[str, str]:
    """Cheap alias lookup, without fetching every company in a no-clone client."""
    idx = _read_json(_data_file("index.json")) or {}
    aliases = idx.get("issuer_aliases", {})
    if not isinstance(aliases, dict):
        return {}
    if any(not isinstance(b, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", a)
           or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", b) for a, b in aliases.items()):
        return {}  # reject malformed manifest rather than silently truncate paths
    return aliases


def list_company_ids() -> list[str]:
    d = data_dir() / "companies"
    if d.exists():
        return sorted(p.stem for p in d.glob("*.json"))
    idx = _read_json(_data_file("index.json"))  # remote fallback
    return sorted(idx.get("companies", [])) if idx else []


def read_all_companies() -> list[Company]:
    return [c for cid in list_company_ids() if (c := read_company(cid))]


def issuer_redirects(*, asked: str | None = None, reviewed: dict[str, str] | None = None) -> dict[str, str]:
    """Revalidate persisted preferences against independent identity evidence.

    Bulk/local callers use all available profiles. A no-clone point lookup reads
    only the manifest and relevant endpoints, never recursively calls itself or
    fetches the entire remote corpus. Reviewed mappings can resolve missing aliases.
    """
    from .company_identity import canonical_alias_map, resolve_alias
    from .config import load_issuer_aliases

    reviewed = load_issuer_aliases() if reviewed is None else reviewed
    previous = read_index_aliases()
    if asked is None or (data_dir() / "companies").exists():
        profiles = read_all_companies()
    else:
        # Remote manifest is generated by full-corpus identity validation.
        # Check its relevant endpoints again; malformed chains fail closed.
        prior_target = previous.get(asked)
        if prior_target in previous:
            previous = {}  # generated manifests are flat; corrupt remote chain
        targets = {asked, resolve_alias(asked, previous), resolve_alias(asked, reviewed)}
        if len(targets) == 1:
            return {}
        profiles = [c for cid in sorted(targets) if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", cid)
                    and (c := read_company(cid))]
    redirects = canonical_alias_map(profiles, reviewed, previous)
    # A flat manifest can legitimately encode a transitive group: an intermediate
    # same-host member links a domainless exact-name alias to its representative.
    # If two endpoints alone cannot prove identity, validate only the bounded
    # manifest sibling group. Never trust the manifest as evidence of equivalence.
    if asked is not None and not (data_dir() / "companies").exists():
        claimed = previous.get(asked)
        if claimed and asked not in redirects:
            siblings = sorted(cid for cid, target in previous.items()
                              if target == claimed and cid != asked)
            if len(siblings) <= 8:
                fetched = {c.id for c in profiles}
                profiles += [c for cid in siblings if cid not in fetched
                             and (c := read_company(cid))]
                checked = canonical_alias_map(profiles, reviewed, previous)
                if checked.get(asked) == claimed:
                    redirects = {asked: claimed}
    available = {c.id for c in profiles}
    for cid in reviewed:
        target = resolve_alias(cid, reviewed)
        if cid not in available and target in available and cid != target:
            redirects[cid] = redirects.get(target, target)
    return redirects


# ── claims ───────────────────────────────────────────────────────────────────


def write_claims(company_id: str, claims: list[Claim]) -> None:
    _write_json(
        data_dir() / "claims" / f"{company_id}.json",
        [c.model_dump(mode="json") for c in claims],
    )


def read_claims(company_id: str) -> list[Claim]:
    raw = _read_json(_data_file(f"claims/{company_id}.json")) or []
    return [Claim.model_validate(c) for c in raw]


# ── history (append-only per company/metric) ─────────────────────────────────


def append_history(company_id: str, metric: str, resolved: ResolvedValue) -> None:
    row = {
        "as_of": resolved.as_of,
        "value": resolved.value,
        "confidence": resolved.confidence,
        "estimate_type": resolved.estimate_type.value,
        "supporting_claims": resolved.supporting_claims,
    }
    _append_jsonl(data_dir() / "history" / company_id / f"{metric}.jsonl", [row])


def read_history(company_id: str, metric: str) -> list[dict]:
    return _read_jsonl(_data_file(f"history/{company_id}/{metric}.jsonl"))


def last_history(company_id: str, metric: str) -> ResolvedValue | None:
    rows = read_history(company_id, metric)
    if not rows:
        return None
    r = rows[-1]
    return ResolvedValue(
        metric=metric, value=r["value"], as_of=r["as_of"],
        estimate_type=r["estimate_type"], confidence=r["confidence"],
    )


# ── events feed ──────────────────────────────────────────────────────────────


def append_events(events: list[Event]) -> None:
    if not events:
        return
    rows = [e.model_dump(mode="json") for e in events]
    _append_jsonl(data_dir() / "events" / "feed.jsonl", rows)
    # also a dated shard for convenience
    if events:
        day = str(events[0].detected_at)[:10]
        _append_jsonl(data_dir() / "events" / f"{day}.jsonl", rows)


def read_events(since: str | None = None) -> list[dict]:
    rows = _read_jsonl(_data_file("events/feed.jsonl"))
    if since:
        rows = [r for r in rows if str(r.get("detected_at", ""))[:10] >= since]
    return rows


# ── universe + digest ────────────────────────────────────────────────────────


def write_universe(universe: dict) -> None:
    _write_json(data_dir() / "universe.json", universe)


def read_universe() -> dict | None:
    return _read_json(_data_file("universe.json"))


def write_digest(day: str, markdown: str) -> None:
    atomic_write_text(data_dir() / "digest" / f"{day}.md", markdown)
