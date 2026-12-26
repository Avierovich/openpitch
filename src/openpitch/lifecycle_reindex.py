"""Offline lifecycle ranking metadata refresh; never recollect or publish events.

Run with OPENPITCH_DATA_DIR pointing at a staged copy first. Without --apply this
only prints a plan. Keep raw claims, profile metrics, and history unchanged.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import store
from .company_identity import canonical_alias_map
from .config import load_issuer_aliases
from .lifecycle import eligible
from .models import Company
from .paths import data_dir
from .pipeline.quality import write_report
from .pipeline.score import select_universe


def reindex(*, apply: bool = False) -> dict:
    root = data_dir()
    # Read only local shards; missing/corrupt inputs abort rather than fetch remote.
    paths = sorted((root / "companies").glob("*.json"))
    if not paths:
        raise ValueError("Metadata reindex requires a local company corpus")
    raw = {p.stem: json.loads(p.read_text()) for p in paths}
    rows = [Company.model_validate(doc) for doc in raw.values()]
    if {c.id for c in rows} != set(raw):
        raise ValueError("Company IDs differ from local filenames")
    prev = json.loads((root / "universe.json").read_text())
    previous_aliases = json.loads((root / "index.json").read_text()).get("issuer_aliases", {})
    redirects = canonical_alias_map(rows, load_issuer_aliases(), previous_aliases)
    universe = select_universe(rows, prev_ids=prev.get("selected"), previous_aliases=previous_aliases)
    universe["exits"] = sorted(universe["exits"])
    if prev.get("selected") == universe["selected"] and prev.get("ranked") == universe["ranked"]:
        universe["entries"] = prev.get("entries", [])
        universe["exits"] = prev.get("exits", [])
    changed = []
    for c in rows:
        doc = raw[c.id]
        fields = {k: getattr(c, k) for k in ("in_universe", "universe_rank", "vc_attention_score")}
        if any(doc.get(k) != v for k, v in fields.items()):
            changed.append(c.id)
            if apply:
                doc.update(fields)
                store.atomic_write_text(Path(root / "companies" / f"{c.id}.json"), json.dumps(
                    doc, ensure_ascii=False, indent=2) + "\n")
    if apply:
        store.write_universe(universe)
        store.write_index(list(raw), redirects)
        write_report()
    return {"profiles": len(rows), "aliases": len(redirects),
            "eligible_canonical": sum(c.id not in redirects and eligible(c) for c in rows),
            "archived": sorted(c.id for c in rows if c.id not in redirects and not eligible(c)),
            "changed_rank_metadata": len(changed), "selected": universe["selected"],
            "entries": universe["entries"], "exits": universe["exits"], "applied": apply}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write local rank/index/quality metadata.")
    print(json.dumps(reindex(apply=parser.parse_args().apply), indent=2))
