"""Tests for skops.skhealer — auto-remediation dispatcher."""
from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from skops.skhealer import (
    AlertEvent,
    _parse_skalert_line,
    l2_agent_reason,
)


# ---------------------------------------------------------------------------
# Unit: AlertEvent
# ---------------------------------------------------------------------------

class TestAlertEvent:
    def test_actionable_critical(self):
        ev = AlertEvent(timestamp="2026-01-01 00:00:00", level="crit", message="skchat down", service="skchat")
        assert ev.is_actionable is True

    def test_actionable_warn(self):
        ev = AlertEvent(timestamp="2026-01-01 00:00:00", level="warn", message="disk 90%", service="")
        assert ev.is_actionable is True

    def test_not_actionable_info(self):
        ev = AlertEvent(timestamp="2026-01-01 00:00:00", level="info", message="skops started", service="")
        assert ev.is_actionable is False


# ---------------------------------------------------------------------------
# Unit: _parse_skalert_line
# ---------------------------------------------------------------------------

class TestParseSkalertLine:
    def test_valid_crit_line(self):
        line = "2026-06-10 04:31:51 sent level=crit key=none :: skchat daemon down"
        ev = _parse_skalert_line(line)
        assert ev is not None
        assert ev.level == "crit"
        assert "skchat daemon down" in ev.message
        assert ev.service == "skchat"

    def test_valid_warn_line(self):
        line = "2026-06-10 10:00:00 sent level=warn key=disk-low :: disk 90% on noroc2027"
        ev = _parse_skalert_line(line)
        assert ev is not None
        assert ev.level == "warn"

    def test_dedup_line_skipped(self):
        line = "2026-06-10 04:31:51 dedup(once) skip key=skchat-down"
        ev = _parse_skalert_line(line)
        assert ev is None

    def test_empty_line(self):
        assert _parse_skalert_line("") is None

    def test_garbage_line(self):
        assert _parse_skalert_line("not a skalert line at all") is None

    def test_extracts_service(self):
        line = "2026-06-10 12:00:00 sent level=crit key=none :: skwhisper lumina daemon down"
        ev = _parse_skalert_line(line)
        assert ev is not None
        assert ev.service == "skwhisper"


# ---------------------------------------------------------------------------
# Unit: l2_agent_reason
# ---------------------------------------------------------------------------

class TestL2AgentReason:
    def test_no_runbooks_returns_low_confidence(self):
        confidence, action = l2_agent_reason("skchat down", [])
        assert confidence == 0.0
        assert "No runbooks" in action

    def test_high_score_restart_runbook(self):
        runbooks = [{"id": "rb-001", "title": "skchat restart", "workaround": "systemctl restart skchat", "score": 3.0}]
        confidence, action = l2_agent_reason("skchat daemon down", runbooks)
        assert confidence >= 0.8
        assert "restart" in action.lower()

    def test_low_score_gives_low_confidence(self):
        runbooks = [{"id": "rb-001", "title": "disk space", "workaround": "free up disk", "score": 1.5}]
        confidence, action = l2_agent_reason("disk full", runbooks)
        assert confidence < 0.85  # no restart → lower confidence


# ---------------------------------------------------------------------------
# Integration: heal (mocked externals)
# ---------------------------------------------------------------------------

class TestHeal:
    def test_l0_success_path(self, tmp_path):
        """L0 restart succeeds → heal returns success."""
        from skops.skhealer import heal

        ev = AlertEvent(
            timestamp="2026-06-10 10:00:00",
            level="crit",
            message="skchat daemon down",
            service="skchat",
        )

        with patch("skops.skhealer.l0_restart", return_value=True), \
             patch("skops.skhealer.verify_service", return_value=True), \
             patch("skops.skhealer._grow_kedb"), \
             patch("skops.skhealer._append_heal_log"):
            result = heal(ev, agent="test-agent", dry_run=False)

        assert result["success"] is True
        assert result["level_used"] == "L0"

    def test_l0_fail_escalates(self, tmp_path):
        """L0 fails, no runbook → escalates to incident."""
        from skops.skhealer import heal

        ev = AlertEvent(
            timestamp="2026-06-10 10:00:00",
            level="crit",
            message="skchat daemon down",
            service="skchat",
        )

        with patch("skops.skhealer.l0_restart", return_value=True), \
             patch("skops.skhealer.verify_service", return_value=False), \
             patch("skops.skhealer.l1_runbook_lookup", return_value=[]), \
             patch("skops.skhealer.escalate_to_incident", return_value="inc-test"), \
             patch("skops.skhealer._append_heal_log"):
            result = heal(ev, agent="test-agent", dry_run=False)

        assert result["success"] is False
        assert result["incident_id"] == "inc-test"

    def test_dry_run_does_not_create_incident(self):
        """dry_run=True: heal does not call escalate_to_incident."""
        from skops.skhealer import heal

        ev = AlertEvent(
            timestamp="2026-06-10 10:00:00",
            level="crit",
            message="unknown service failure",
            service="",
        )

        with patch("skops.skhealer.l1_runbook_lookup", return_value=[]), \
             patch("skops.skhealer.escalate_to_incident") as mock_esc, \
             patch("skops.skhealer._append_heal_log"):
            result = heal(ev, agent="test-agent", dry_run=True)

        mock_esc.assert_not_called()
