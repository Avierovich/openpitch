"""Both Manifest companies raised $60M; domain, not the headline name, identifies them."""

from pathlib import Path

import yaml

from openpitch.pipeline import discover


def _legal_manifest():
    return {"id": "manifest", "name": "Manifest", "domain": "manifest.law", "category": "vertical-app"}


def _discovery_fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(discover, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(discover, "_public_company_names", frozenset)
    path = tmp_path / "discovered.yaml"
    path.write_text(yaml.safe_dump({"companies": [_legal_manifest()]}))
    return path


def test_manifest_discovery_separates_two_companies(tmp_path, monkeypatch):
    path = _discovery_fixture(tmp_path, monkeypatch)
    found = discover._normalize({"companies": [
        {"name": "Manifest", "domain": "https://www.manifest.sh/"},
        {"name": "Manifest OS", "domain": "https://manifestos.com/series-a"},
        {"name": "Manifest"},
    ]})

    assert discover.merge_discovered(found) == 1
    assert discover.merge_discovered(found) == 0
    rows = yaml.safe_load(path.read_text())["companies"]
    assert rows[0] == _legal_manifest()
    assert [(c["id"], c["name"], c["domain"]) for c in rows[1:]] == [
        ("manifest-harbor", "Manifest (Harbor)", "manifest.sh"),
    ]


def test_manifest_harbor_is_seeded_without_a_duplicate(tmp_path, monkeypatch):
    path = _discovery_fixture(tmp_path, monkeypatch)
    root = Path(__file__).resolve().parents[1]
    data = yaml.safe_load((root / "config" / "watchlist.yaml").read_text())
    harbor = next(c for c in data["companies"] if c["id"] == "manifest-harbor")
    assert harbor["domain"] == "manifest.sh"
    (tmp_path / "watchlist.yaml").write_text(yaml.safe_dump({"companies": [harbor]}))
    candidates = discover._normalize({"companies": [
        {"name": "Harbor", "domain": "manifest.sh"},
        {"name": "Manifest OS", "domain": "manifest.law"},
    ]})
    assert discover.merge_discovered(candidates) == 0
    assert yaml.safe_load(path.read_text())["companies"] == [_legal_manifest()]


def test_discover_command_routes_manifest_to_harbor(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from openpitch.pipeline import llm, run

    path = _discovery_fixture(tmp_path, monkeypatch)

    class Provider:
        def complete_json(self, *_args, **_kwargs):
            return {"companies": [
                {"name": "Manifest", "domain": "manifest.sh", "category": "data-eval"},
            ]}

    monkeypatch.setattr(llm, "get_provider", Provider)
    monkeypatch.setattr(discover, "discover", lambda *, llm: discover._normalize(llm.complete_json()))
    monkeypatch.setattr(discover, "backfill", lambda *, llm: [])
    result = CliRunner().invoke(run.app, ["discover"])

    assert result.exit_code == 0, result.output
    assert "1 new added" in result.output
    assert [row["id"] for row in yaml.safe_load(path.read_text())["companies"]] == [
        "manifest", "manifest-harbor",
    ]
