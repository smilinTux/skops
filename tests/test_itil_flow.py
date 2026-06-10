"""Tests for skops.itil_flow — state-machine orchestrator."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from skops.itil_flow import (
    FlowState,
    _ci_key,
    _parse_dt,
    run_tick,
)


# ---------------------------------------------------------------------------
# Unit: _ci_key
# ---------------------------------------------------------------------------

class TestCiKey:
    def test_normalises_whitespace(self):
        assert _ci_key("  skchat daemon DOWN  ") == "skchat daemon down"

    def test_strips_severity(self):
        key = _ci_key("sev1 skchat down")
        assert "sev1" not in key
        assert "skchat" in key

    def test_truncates_at_80(self):
        long_title = "x " * 50
        assert len(_ci_key(long_title)) <= 80

    def test_empty_title(self):
        assert _ci_key("") == ""


# ---------------------------------------------------------------------------
# Unit: FlowState
# ---------------------------------------------------------------------------

class TestFlowState:
    def test_round_trip(self, tmp_path):
        state = FlowState(state_dir=tmp_path)
        assert not state.already_promoted_incident("inc-abc")
        state.mark_incident_promoted("inc-abc")
        assert state.already_promoted_incident("inc-abc")

        # Reload from disk
        state2 = FlowState(state_dir=tmp_path)
        assert state2.already_promoted_incident("inc-abc")

    def test_problem_promotion_tracking(self, tmp_path):
        state = FlowState(state_dir=tmp_path)
        state.mark_problem_promoted("prb-111")
        assert state.already_promoted_problem("prb-111")
        assert not state.already_promoted_problem("prb-999")

    def test_stale_close_tracking(self, tmp_path):
        state = FlowState(state_dir=tmp_path)
        state.mark_stale_closed("inc-stale")
        assert state.already_closed_stale("inc-stale")
        assert not state.already_closed_stale("inc-fresh")


# ---------------------------------------------------------------------------
# Unit: _parse_dt
# ---------------------------------------------------------------------------

class TestParseDt:
    def test_valid_iso(self):
        dt = _parse_dt("2026-06-10T04:31:51.158674+00:00")
        assert dt is not None
        assert dt.year == 2026

    def test_none_input(self):
        assert _parse_dt(None) is None

    def test_invalid_input(self):
        assert _parse_dt("not-a-date") is None


# ---------------------------------------------------------------------------
# Integration: run_tick (mocked skcapstone)
# ---------------------------------------------------------------------------

class TestRunTick:
    def _make_mock_incident(self, inc_id: str, title: str, status: str = "detected",
                             related_problem_id=None, affected_services=None, detected_at=None):
        """Helper to create a mock Incident-like object."""
        from datetime import datetime, timezone, timedelta
        inc = MagicMock()
        inc.id = inc_id
        inc.title = title
        inc.status = MagicMock()
        inc.status.__eq__ = lambda self, other: str(self) == str(other)

        # Use real enum-like values
        from skops.itil_flow import _ci_key
        inc.related_problem_id = related_problem_id
        inc.affected_services = affected_services or []
        inc.detected_at = detected_at or (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        return inc

    def test_no_skcapstone_returns_error(self, tmp_path):
        """run_tick returns error dict when skcapstone not importable."""
        with patch("skops.itil_flow._get_itil_manager", side_effect=RuntimeError("not installed")):
            from skops.itil_flow import FlowState
            state = FlowState(tmp_path)
            result = run_tick(agent="test-agent", state=state)
        assert "error" in result

    def test_returns_expected_keys(self, tmp_path):
        """run_tick always returns a dict with the expected summary keys."""
        mock_mgr = MagicMock()
        mock_mgr.list_incidents.return_value = []
        mock_mgr.list_problems.return_value = []
        mock_mgr.list_changes.return_value = []

        with patch("skops.itil_flow._get_itil_manager", return_value=mock_mgr):
            from skops.itil_flow import FlowState
            state = FlowState(tmp_path)
            result = run_tick(agent="test-agent", state=state)

        assert "promoted_problems" in result
        assert "proposed_changes" in result
        assert "cmdb_updates" in result
        assert "stale_closed" in result
        assert "errors" in result

    def test_no_recurring_promotion_below_threshold(self, tmp_path):
        """Single incident does not trigger problem promotion."""
        mock_mgr = MagicMock()

        from datetime import datetime, timezone, timedelta
        from unittest.mock import MagicMock as MM
        from skops.itil_flow import _ci_key

        inc1 = MM()
        inc1.id = "inc-001"
        inc1.title = "skchat daemon down"
        inc1.status = MM()
        inc1.status.__hash__ = lambda s: hash("detected")
        # Make the "in" check work by returning True for open statuses check
        inc1.related_problem_id = None
        inc1.affected_services = ["skchat"]
        inc1.detected_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

        mock_mgr.list_incidents.return_value = [inc1]
        mock_mgr.list_problems.return_value = []
        mock_mgr.list_changes.return_value = []

        with patch("skops.itil_flow._get_itil_manager", return_value=mock_mgr):
            from skops.itil_flow import FlowState
            state = FlowState(tmp_path)
            result = run_tick(agent="test-agent", state=state)

        # Should not promote — only 1 incident
        assert result["promoted_problems"] == []
