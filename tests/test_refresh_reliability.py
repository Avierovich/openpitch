import json
from datetime import date

import pytest
from typer.testing import CliRunner

from openpitch import config, store
from openpitch.models import Company, SourceType
from openpitch.pipeline import dashboard, extract_cache, llm, sources
from openpitch.pipeline.classify import classify
from openpitch.pipeline.run import app
from openpitch.pipeline.sources.base import RawItem


class Unavailable:
    model = "test"

    def complete_json(self, system, user, schema):
        raise RuntimeError("503 UNAVAILABLE. high demand")


def test_provider_falls_back_on_503_but_not_auth():
    secondary = llm.MockLLM({"claims": []})
    assert llm.FallbackLLM([Unavailable(), secondary]).complete_json("", "", {}) == {"claims": []}

    class BadAuth(Unavailable):
        def complete_json(self, system, user, schema):
            raise RuntimeError("403 PERMISSION_DENIED")

    with pytest.raises(RuntimeError, match="403"):
        llm.FallbackLLM([BadAuth(), secondary]).complete_json("", "", {})


def test_classification_keeps_completed_batches():
    class FirstBatch(Unavailable):
        calls = 0

        def complete_json(self, system, user, schema):
            self.calls += 1
            if self.calls == 1:
                return {"companies": [{"id": "a", "category": "foundation-model",
                                       "subcategory": "llm"}]}
            return super().complete_json(system, user, schema)

    with pytest.warns(RuntimeWarning, match="saving completed batches"):
        result = classify([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}],
                          llm=FirstBatch(), batch=1)
    assert list(result) == ["a"]


def test_failed_extraction_never_poison_cache_or_advance_freshness(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPITCH_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "load_watchlist", lambda: [{"id": "acme", "name": "Acme"}])
    monkeypatch.setattr(llm, "get_provider", lambda: Unavailable())
    item = RawItem(company_id="acme", source_type=SourceType.NEWS, source_name="test",
                   url="https://example.com/story", text="Acme funding").finalize()

    class Adapter:
        @staticmethod
        def fetch(company):
            return [item]

    monkeypatch.setattr(sources, "ADAPTERS", [Adapter])
    store.write_company(Company(id="acme", name="Acme", last_updated=date(2026, 12, 17)))
    status = tmp_path / "refresh-status.json"
    status.write_text(json.dumps({"last_nonempty_source_pass":
                                  {"date": "2026-12-17", "profiles_processed": 4}}))
    result = CliRunner().invoke(app, ["run", "--no-gap-fill"])
    assert result.exit_code == 0, result.output
    assert extract_cache.load() == {}
    assert store.read_company("acme").last_updated == date(2026, 12, 17)
    payload = json.loads(status.read_text())
    assert payload["last_nonempty_source_pass"]["date"] == "2026-12-17"
    assert payload["last_attempt"]["profiles_processed"] == 0
    assert payload["last_attempt"]["extraction_failures"] == 1
    assert "2026-12-17" in dashboard._freshness_text()

    monkeypatch.setattr(dashboard, "DIST", tmp_path / "dist")
    result = CliRunner().invoke(app, ["build-dashboard"])
    assert result.exit_code == 0, result.output
    for filename in ("index.html", "llms.txt", "llms-full.txt"):
        rendered = (tmp_path / "dist" / filename).read_text()
        assert "Last nonempty live source pass: 2026-12-17" in rendered
        assert "refreshed daily" not in rendered
