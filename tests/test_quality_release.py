from copy import deepcopy
import pytest

from openpitch.pipeline.quality_release import assert_rehearsal, verify_legacy_values


def _approved():
    full = {"profiles": 703, "usable_fields": 1112, "withheld_fields": 3, "profiles_3plus_families": 106}
    top = {"profiles": 50, "usable_fields": 186, "withheld_fields": 2, "profiles_3plus_families": 36}
    return {"failures": [], "source_unchanged": True, "archival_files_unchanged": True,
            "rank_metadata_preserved": True, "new_events": 0, "new_historical_rows": 0,
            "all": {"replayed": full}, "fixed_baseline_top50": {"replayed": top},
            "replayed_top50": deepcopy(top)}


def test_approved_minimum_coverage_is_fail_closed():
    report = _approved()
    assert_rehearsal(report)
    for field, value in (("usable_fields", 1111), ("profiles", 702), ("withheld_fields", 4)):
        invalid = deepcopy(report)
        invalid["all"]["replayed"][field] = value
        with pytest.raises(ValueError):
            assert_rehearsal(invalid)
    invalid = deepcopy(report)
    invalid["fixed_baseline_top50"]["replayed"]["profiles_3plus_families"] = 35
    with pytest.raises(ValueError):
        assert_rehearsal(invalid)
    invalid = deepcopy(report)
    invalid["rank_metadata_preserved"] = False
    with pytest.raises(ValueError):
        assert_rehearsal(invalid)


def test_legacy_wire_verification(tmp_path):
    (tmp_path / "companies").mkdir()
    (tmp_path / "claims").mkdir()
    (tmp_path / "companies/acme.json").write_text('{"metrics":{"notable_customers":{"value":{"names":["Apple"]}}}}')
    path = tmp_path / "claims/acme.json"
    path.write_text('[{"metric":"notable_customers","value":{"names":["Apple"]}}]')
    verify_legacy_values(tmp_path)
    path.write_text('[{"metric":"notable_customers","value":["Apple"]}]')
    with pytest.raises(ValueError):
        verify_legacy_values(tmp_path)
