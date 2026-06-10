"""Tests for skops.managers — persona registry + schedule generation."""
from __future__ import annotations

import pytest

from skops.managers.personas import (
    ALL_MANAGERS,
    MANAGERS_BY_NAME,
    OPS_STEWARD,
    INCIDENT_MANAGER,
    get_manager,
    list_managers,
)
from skops.managers.schedule import build_jobs_yaml


# ---------------------------------------------------------------------------
# Unit: persona registry
# ---------------------------------------------------------------------------

class TestPersonaRegistry:
    def test_all_managers_have_required_fields(self):
        for m in ALL_MANAGERS:
            assert m.name, f"Manager missing name: {m}"
            assert m.role, f"Manager {m.name} missing role"
            assert m.soul_persona, f"Manager {m.name} missing soul_persona"
            assert m.tools, f"Manager {m.name} missing tools"
            assert m.governance_interval, f"Manager {m.name} missing governance_interval"

    def test_get_manager_known(self):
        m = get_manager("ops-steward")
        assert m is not None
        assert m.name == "ops-steward"

    def test_get_manager_unknown_returns_none(self):
        assert get_manager("nonexistent") is None

    def test_list_managers_l0(self):
        l0 = list_managers(level="L0")
        assert len(l0) >= 1
        assert all(m.level == "L0" for m in l0)

    def test_ops_steward_is_l0(self):
        assert OPS_STEWARD.level == "L0"

    def test_managers_by_name_complete(self):
        for m in ALL_MANAGERS:
            assert m.name in MANAGERS_BY_NAME

    def test_to_dict_includes_all_keys(self):
        d = OPS_STEWARD.to_dict()
        for key in ("name", "role", "soul_persona", "capability", "tools",
                    "governance_interval", "governance_description", "level"):
            assert key in d, f"Missing key: {key}"

    def test_incident_manager_has_itil_tools(self):
        has_incident_tool = any(
            "itil_incident" in t for t in INCIDENT_MANAGER.tools
        )
        assert has_incident_tool

    def test_ops_steward_has_all_itil_tool_categories(self):
        tools_str = " ".join(OPS_STEWARD.tools)
        assert "itil_incident" in tools_str
        assert "itil_problem" in tools_str
        assert "itil_change" in tools_str


# ---------------------------------------------------------------------------
# Unit: schedule generation
# ---------------------------------------------------------------------------

class TestScheduleGeneration:
    def test_build_jobs_yaml_contains_all_managers(self):
        yaml = build_jobs_yaml()
        for m in ALL_MANAGERS:
            assert m.name in yaml, f"Manager {m.name} missing from jobs YAML"

    def test_build_jobs_yaml_has_jobs_key(self):
        yaml = build_jobs_yaml()
        assert "jobs:" in yaml

    def test_build_jobs_yaml_contains_host(self):
        yaml = build_jobs_yaml(host="testhost")
        assert "testhost" in yaml

    def test_register_governance_jobs_dry_run(self, tmp_path):
        from skops.managers.schedule import register_governance_jobs
        yaml = register_governance_jobs(dry_run=True, jobs_yaml_path=tmp_path / "jobs.yaml")
        # Should return YAML without writing
        assert "jobs:" in yaml
        assert not (tmp_path / "jobs.yaml").exists()

    def test_register_governance_jobs_writes_companion(self, tmp_path):
        from skops.managers.schedule import register_governance_jobs
        jobs_path = tmp_path / "jobs.yaml"
        register_governance_jobs(dry_run=False, jobs_yaml_path=jobs_path)
        companion = tmp_path / "skops-jobs.yaml"
        assert companion.exists()
        content = companion.read_text()
        assert "skops" in content
