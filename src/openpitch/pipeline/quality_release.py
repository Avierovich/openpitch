"""Fail-closed controlled migration: validate copy then sync explicit paths only.

Never collect sources or touch historical archives. Requires exact checkout SHA.
The workflow publishes only after the staged dataset and builds succeed.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from .. import store
from ..paths import data_dir, REPO_ROOT
from .migration_rehearsal import rehearse

SYNC_DIRECTORIES = ("companies", "claims", "funding-ledger")
SYNC_FILES = ("index.json", "universe.json")
REPORT = "quality/migration-rehearsal.json"


def _fingerprint(root: Path, paths: tuple[str, ...]) -> str:
    h = hashlib.sha256()
    for name in paths:
        target = root / name
        files = [target] if target.is_file() else sorted(p for p in target.rglob("*") if p.is_file())
        for file in files:
            h.update(str(file.relative_to(root)).encode() + b"\0")
            h.update(hashlib.sha256(file.read_bytes()).digest())
    return h.hexdigest()


def assert_rehearsal(report: dict) -> None:
    """Exact approved corpus / minimum usable coverage / maximum held counts."""
    if (report.get("failures") or not report.get("source_unchanged")
            or not report.get("archival_files_unchanged") or not report.get("rank_metadata_preserved")
            or report.get("new_events") != 0 or report.get("new_historical_rows") != 0):
        raise ValueError("Migration preservation checks failed")
    full = report["all"]["replayed"]
    top = report["fixed_baseline_top50"]["replayed"]
    dynamic = report["replayed_top50"]
    if (full["profiles"] != 703 or full["usable_fields"] < 1112 or full["withheld_fields"] > 3
            or full["profiles_3plus_families"] < 106):
        raise ValueError("Full corpus differs from approved minimum coverage")
    if any(row["profiles"] != 50 or row["profiles_3plus_families"] < 36
           or row["usable_fields"] < 186 or row["withheld_fields"] > 2 for row in (top, dynamic)):
        raise ValueError("Top50 falls below approved rehearsal coverage")


def verify_legacy_values(root: Path) -> None:
    for file in sorted((root / "companies").glob("*.json")):
        profile = json.loads(file.read_text())
        for value in profile.get("metrics", {}).values():
            if isinstance(value.get("value"), list):
                raise ValueError(f"Legacy client incompatible company metric: {file.name}")
    for file in sorted((root / "claims").glob("*.json")):
        for claim in json.loads(file.read_text()):
            if isinstance(claim.get("value"), list):
                raise ValueError(f"Legacy client incompatible raw claim: {file.name}")


def _verify_copy(source: Path, copy: Path) -> None:
    for file in sorted((source / "claims").glob("*.json")):
        rows = json.loads(file.read_text())
        new = json.loads((copy / "claims" / file.name).read_text())
        if new[:len(rows)] != rows:
            raise ValueError(f"Original claim receipt prefix changed: {file.name}")
    for file in sorted((source / "companies").glob("*.json")):
        old, new = json.loads(file.read_text()), json.loads((copy / "companies" / file.name).read_text())
        keys = set(old) | set(new)
        if any(old.get(k) != new.get(k) for k in keys - {"metrics", "quarantined_claims"}):
            raise ValueError(f"Original profile metadata changed: {file.name}")
    if _fingerprint(source, ("history", "events", "digest")) != _fingerprint(copy, ("history", "events", "digest")):
        raise ValueError("History or events archive changed")
    for name in SYNC_FILES:
        if (source / name).read_bytes() != (copy / name).read_bytes():
            raise ValueError(f"Rank/index strategy changed: {name}")
    verify_legacy_values(copy)


def apply(expected_base: str, pilot: Path) -> dict:
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True).strip()
    if expected_base != sha:
        raise ValueError(f"Expected exact base {expected_base}, checkout is {sha}")
    source = data_dir().resolve()
    immutable = ("history", "events", "digest")
    inputs = (*SYNC_DIRECTORIES, *SYNC_FILES, *immutable)
    before = _fingerprint(source, inputs)
    pilot_hash = hashlib.sha256(pilot.read_bytes()).hexdigest()
    report_path = source / REPORT
    if report_path.exists():
        prev = json.loads(report_path.read_text())
        if prev.get("release_output_sha256") == before and prev.get("pilot_sha256") == pilot_hash:
            assert_rehearsal(prev)
            verify_legacy_values(source)
            return {**prev, "already_applied": True}
    with tempfile.TemporaryDirectory(prefix="openpitch-quality-repair-") as directory:
        copy = Path(directory) / "data"
        report = rehearse(copy, pilot)
        assert_rehearsal(report)
        _verify_copy(source, copy)
        if before != _fingerprint(source, inputs):
            raise ValueError("Source changed while migration staged")
        if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True).strip() != sha:
            raise ValueError("Checkout base changed while migration staged")
        # Restrict sync to named directories and named JSON files; no deletion,
        # no live cache or archive writes. Only stage validated data.
        for name in SYNC_DIRECTORIES:
            for file in sorted((copy / name).glob("*.json")):
                target = source / name / file.name
                if not target.exists() or file.read_bytes() != target.read_bytes():
                    store.atomic_write_text(target, file.read_text())
        for name in SYNC_FILES:
            if (copy / name).read_bytes() != (source / name).read_bytes():
                raise RuntimeError(f"Unexpected rank/index sync change: {name}")
        if _fingerprint(source, immutable) != _fingerprint(copy, immutable):
            raise RuntimeError("Archive hash mismatch after sync")
        output = _fingerprint(source, inputs)
        if output != _fingerprint(copy, inputs):
            raise RuntimeError("Synced data differ from validated staging copy")
        report.update(release_input_sha256=before, release_output_sha256=output,
                      release_base_sha=sha, pilot_sha256=pilot_hash)
        store._write_json(report_path, report)
        return report
