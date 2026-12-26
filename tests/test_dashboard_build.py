"""Regression tests for the flaky build-dashboard bug.

Two failure modes were observed: (1) a dashboard build racing a concurrent `run`
that rewrites data/companies/*.json crashed with JSONDecodeError because the
non-atomic write truncated a file a reader caught mid-write; (2) a short read
silently shipped a near-empty "all pending" dashboard. Atomic writes fix (1); a
fail-loud guard in build() fixes (2).
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from openpitch import store
from openpitch.models import Company
from openpitch.pipeline import dashboard


def test_atomic_write_no_partial_reads_under_concurrency(tmp_path):
    """A reader must never see an empty/torn file while it's being rewritten."""
    path = tmp_path / "c.json"
    store.atomic_write_text(path, json.dumps({"id": "acme", "metrics": list(range(50))}))

    stop = False

    def writer():
        while not stop:
            store._write_json(path, {"id": "acme", "metrics": list(range(50))})

    t = threading.Thread(target=writer, daemon=True)
    t.start()
    errors = 0
    t0 = time.time()
    reads = 0
    while time.time() - t0 < 1.5:
        try:
            json.loads(path.read_text())  # would raise JSONDecodeError on a torn read
            reads += 1
        except json.JSONDecodeError:
            errors += 1
    stop = True
    t.join(timeout=1)

    assert reads > 0
    assert errors == 0, f"{errors} torn reads — atomic write is not atomic"
    # the os.replace temp files must not pile up
    assert not list(tmp_path.glob(".tmp-*"))


def test_atomic_write_replaces_content(tmp_path):
    p = tmp_path / "x.json"
    store.atomic_write_text(p, "first")
    store.atomic_write_text(p, "second")
    assert p.read_text() == "second"
    assert not list(tmp_path.glob(".tmp-*"))


def _company(cid: str, *, in_universe: bool = True) -> Company:
    from datetime import date

    return Company(id=cid, name=cid.title(), last_updated=date(2026, 6, 14),
                   in_universe=in_universe, universe_rank=1)


def test_build_aborts_on_short_read(tmp_path, monkeypatch):
    """If fewer companies load than exist on disk, build() must raise, not ship."""
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(store, "list_company_ids", lambda: ["a", "b", "c", "d"])
    monkeypatch.setattr(store, "read_all_companies", lambda: [_company("a")])  # 1 of 4
    monkeypatch.setattr(store, "read_universe", lambda: {"selected": []})

    with pytest.raises(RuntimeError, match="read 1 of 4"):
        dashboard.build()


def test_build_aborts_when_universe_undercount(tmp_path, monkeypatch):
    """Even if the file count matches, far fewer in-universe than last time -> abort."""
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    loaded = [_company("a")]
    monkeypatch.setattr(store, "list_company_ids", lambda: ["a"])
    monkeypatch.setattr(store, "read_all_companies", lambda: loaded)
    monkeypatch.setattr(store, "read_universe", lambda: {"selected": [str(i) for i in range(50)]})

    with pytest.raises(RuntimeError, match="universe.json selects 50"):
        dashboard.build()


# ── visualizations (v0.1.3): pure SVG/aggregate helpers ──────────────────────


def _rv(value, *, low=None, high=None, conf=0.8):
    from datetime import date
    from openpitch.models import EstimateType, Range, ResolvedValue
    rng = Range(low=low, high=high) if low is not None else None
    return ResolvedValue(metric="valuation", value=value, unit="USD", range=rng,
                         as_of=date(2026, 5, 1), estimate_type=EstimateType.CONSENSUS,
                         confidence=conf)


def test_range_bar_only_with_a_real_spread():
    # a genuine low<high spread renders a bar with the range in the label
    svg = dashboard._range_bar(_rv(15.4e9, low=15e9, high=16e9))
    assert 'class="rangebar"' in svg and "$15.0B" in svg and "$16.0B" in svg
    # no range, or a collapsed range, renders nothing
    assert dashboard._range_bar(_rv(15.4e9)) == ""
    assert dashboard._range_bar(_rv(15e9, low=15e9, high=15e9)) == ""


def test_sparkline_needs_real_movement(monkeypatch):
    from openpitch.pipeline import history_repair
    # ≥2 distinct-date points that actually move -> a polyline
    monkeypatch.setattr(history_repair, "served_history", lambda cid, m: [
        {"as_of": "2026-03-01", "value": 11e9}, {"as_of": "2026-05-01", "value": 3e9}])
    assert 'class="spark"' in dashboard._sparkline("pi", "valuation")
    # a flat series (or one point) is not a trajectory -> nothing (no "broken" flat line)
    monkeypatch.setattr(history_repair, "served_history", lambda cid, m: [
        {"as_of": "2026-03-01", "value": 5e9}, {"as_of": "2026-05-01", "value": 5e9}])
    assert dashboard._sparkline("x", "valuation") == ""
    monkeypatch.setattr(history_repair, "served_history", lambda cid, m: [
        {"as_of": "2026-05-01", "value": 5e9}])
    assert dashboard._sparkline("x", "valuation") == ""


def test_market_map_aggregates_valuation_by_sector():
    from datetime import date
    from openpitch.models import Company
    def co(cid, cat, val):
        return Company(id=cid, name=cid.title(), category=cat, last_updated=date(2026, 5, 1),
                       metrics={"valuation": _rv(val)})
    html = dashboard._market_map([
        co("a", "foundation-model", 900e9), co("b", "foundation-model", 100e9),
        co("c", "ai-infra", 200e9), co("d", "robotics", 0),  # 0 valuation excluded
    ])
    # sectors aggregate and sort desc; foundation-model (1.0T, 2 cos) leads ai-infra
    assert "foundation-model · $1.0T · 2 cos" in html
    assert "ai-infra · $200.0B · 1 cos" in html
    assert html.index("foundation-model") < html.index("ai-infra")
    assert "robotics" not in html  # no resolved valuation -> not summed


@pytest.mark.parametrize("cloudflare", [False, True])
def test_canonical_urls_always_point_to_production(monkeypatch, cloudflare):
    monkeypatch.setattr(dashboard, "_CLOUDFLARE", cloudflare)
    site = "https://getopenpitch.com"
    from types import SimpleNamespace

    assert dashboard._page_url("company/cognition.html") == f"{site}/company/cognition"
    sitemap = dashboard._sitemap(["cognition"], extra=["compare/openpitch-vs-pitchbook.html"])
    assert f"<loc>{site}/quality</loc>" in sitemap
    assert f"<loc>{site}/compare/openpitch-vs-pitchbook</loc>" in sitemap
    assert "lastmod" not in sitemap
    assert "avierovich.github.io" not in sitemap
    assert f"Sitemap: {site}/sitemap.xml" in dashboard._ROBOTS
    monkeypatch.setattr(dashboard, "_freshness_text", lambda: "Source dates vary.")
    llms = dashboard._llms_txt(SimpleNamespace(total_profiles=42))
    assert f"[Market map]({site}/market)" in llms
    assert f"[Agent card (A2A)]({site}/.well-known/agent.json)" in llms
    assert f'canonical" href="{site}/"' in dashboard._html("OpenPitch", "")
    assert f'content="{site}/social-preview.png"' in dashboard._html("OpenPitch", "")
    assert f'content="{site}/"' in dashboard._html("OpenPitch", "")
    assert f'"url": "{site}/"' in dashboard._json_ld(SimpleNamespace(total_profiles=42))
