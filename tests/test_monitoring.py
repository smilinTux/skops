"""Tests for skops.monitoring — L1 monitoring ingest adapters (itsm-port).

Covers the monitoring port + the three adapters (Gatus, Healthchecks.io,
Icinga/Nagios) + the CRIT→incident ingest wiring with dedup.

All payloads come from tests/fixtures/ — no live monitoring servers required.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from skops.monitoring import (
    MonitoringEvent,
    Severity,
    GatusAdapter,
    HealthchecksAdapter,
    IcingaAdapter,
)
from skops.monitoring.ingest import ingest_events, IngestState

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str):
    return json.loads((FIXTURES / name).read_text())


# ---------------------------------------------------------------------------
# Port: MonitoringEvent
# ---------------------------------------------------------------------------

class TestMonitoringEvent:
    def test_crit_is_actionable(self):
        ev = MonitoringEvent(source="gatus", check="x", ci="x", severity=Severity.CRIT, message="down")
        assert ev.is_actionable is True

    def test_ok_is_not_actionable(self):
        ev = MonitoringEvent(source="gatus", check="x", ci="x", severity=Severity.OK, message="up")
        assert ev.is_actionable is False

    def test_dedup_key_stable(self):
        a = MonitoringEvent(source="gatus", check="skchat-api", ci="skchat", severity=Severity.CRIT, message="502")
        b = MonitoringEvent(source="gatus", check="skchat-api", ci="skchat", severity=Severity.CRIT, message="503")
        # Dedup key keys on source+check+severity, NOT the volatile message
        assert a.dedup_key == b.dedup_key

    def test_dedup_key_differs_by_severity(self):
        a = MonitoringEvent(source="gatus", check="skchat-api", ci="skchat", severity=Severity.CRIT, message="x")
        b = MonitoringEvent(source="gatus", check="skchat-api", ci="skchat", severity=Severity.WARN, message="x")
        assert a.dedup_key != b.dedup_key

    def test_to_incident_kwargs_shape(self):
        ev = MonitoringEvent(
            source="icinga", check="skmem-pg", ci="noroc2027",
            severity=Severity.CRIT, message="connection refused",
        )
        kwargs = ev.to_incident_kwargs()
        assert "title" in kwargs
        assert kwargs["severity"] in ("sev1", "sev2", "sev3", "sev4")
        assert "noroc2027" in kwargs["affected_services"]
        assert "skops-monitoring" in kwargs["tags"]
        assert "icinga" in kwargs["tags"]


# ---------------------------------------------------------------------------
# Adapter: Gatus
# ---------------------------------------------------------------------------

class TestGatusAdapter:
    def test_happy_parses_all_checks(self):
        events = GatusAdapter().parse(_load("gatus_results.json"))
        # 3 endpoints (skchat-api, skmem-pg, noroc2027-ssh); latest result each
        names = {e.check for e in events}
        assert names == {"skchat-api", "skmem-pg", "noroc2027-ssh"}

    def test_failed_http_is_crit(self):
        events = GatusAdapter().parse(_load("gatus_results.json"))
        skchat = next(e for e in events if e.check == "skchat-api")
        # latest result is the 502 failure
        assert skchat.severity == Severity.CRIT
        assert skchat.is_actionable
        assert "502" in skchat.message

    def test_successful_tcp_is_ok(self):
        events = GatusAdapter().parse(_load("gatus_results.json"))
        pg = next(e for e in events if e.check == "skmem-pg")
        assert pg.severity == Severity.OK
        assert not pg.is_actionable

    def test_failed_ssh_is_crit(self):
        events = GatusAdapter().parse(_load("gatus_results.json"))
        ssh = next(e for e in events if e.check == "noroc2027-ssh")
        assert ssh.severity == Severity.CRIT

    def test_empty_payload_yields_nothing(self):
        assert GatusAdapter().parse([]) == []

    def test_endpoint_without_results_skipped(self):
        bad = [{"name": "ghost", "group": "core", "results": []}]
        assert GatusAdapter().parse(bad) == []

    def test_garbage_payload_does_not_crash(self):
        # Dict instead of list, missing keys — must degrade gracefully
        assert GatusAdapter().parse({"not": "a list"}) == []


# ---------------------------------------------------------------------------
# Adapter: Healthchecks.io
# ---------------------------------------------------------------------------

class TestHealthchecksAdapter:
    def test_happy_parses_all_checks(self):
        events = HealthchecksAdapter().parse(_load("healthchecks.json"))
        assert len(events) == 4

    def test_down_is_crit(self):
        events = HealthchecksAdapter().parse(_load("healthchecks.json"))
        curate = next(e for e in events if e.check == "skwhisper-curate")
        assert curate.severity == Severity.CRIT
        assert curate.is_actionable

    def test_up_is_ok(self):
        events = HealthchecksAdapter().parse(_load("healthchecks.json"))
        backup = next(e for e in events if e.check == "nightly-backup")
        assert backup.severity == Severity.OK

    def test_grace_is_warn(self):
        events = HealthchecksAdapter().parse(_load("healthchecks.json"))
        pulse = next(e for e in events if e.check == "heartbeat-pulse")
        assert pulse.severity == Severity.WARN

    def test_new_never_pinged_is_unknown_not_actionable(self):
        events = HealthchecksAdapter().parse(_load("healthchecks.json"))
        new = next(e for e in events if e.check == "new-check-never-pinged")
        # 'new' (never pinged) must NOT raise an incident
        assert new.severity == Severity.UNKNOWN
        assert not new.is_actionable

    def test_accepts_bare_list(self):
        # The /api/v3/checks payload can also be just a list
        bare = _load("healthchecks.json")["checks"]
        events = HealthchecksAdapter().parse(bare)
        assert len(events) == 4

    def test_garbage_payload_does_not_crash(self):
        assert HealthchecksAdapter().parse({"checks": "nope"}) == []


# ---------------------------------------------------------------------------
# Adapter: Icinga / Nagios
# ---------------------------------------------------------------------------

class TestIcingaAdapter:
    def test_happy_parses_all_results(self):
        events = IcingaAdapter().parse(_load("icinga_checkresults.json"))
        assert len(events) == 4

    def test_exit_0_is_ok(self):
        events = IcingaAdapter().parse(_load("icinga_checkresults.json"))
        disk = next(e for e in events if e.check == "disk /")
        assert disk.severity == Severity.OK
        assert not disk.is_actionable

    def test_exit_1_is_warn(self):
        events = IcingaAdapter().parse(_load("icinga_checkresults.json"))
        load = next(e for e in events if e.check == "load")
        assert load.severity == Severity.WARN

    def test_exit_2_is_crit(self):
        events = IcingaAdapter().parse(_load("icinga_checkresults.json"))
        pg = next(e for e in events if e.check == "skmem-pg")
        assert pg.severity == Severity.CRIT
        assert pg.is_actionable
        assert pg.ci == "noroc2027"

    def test_exit_3_is_unknown(self):
        events = IcingaAdapter().parse(_load("icinga_checkresults.json"))
        dolphin = next(e for e in events if e.check == "dolphin-ollama")
        assert dolphin.severity == Severity.UNKNOWN

    def test_out_of_range_exit_is_unknown(self):
        weird = {"results": [{"host_name": "h", "service_name": "s", "exit_status": 99, "plugin_output": "?"}]}
        events = IcingaAdapter().parse(weird)
        assert events[0].severity == Severity.UNKNOWN

    def test_garbage_payload_does_not_crash(self):
        assert IcingaAdapter().parse("not json") == []


# ---------------------------------------------------------------------------
# Ingest wiring: CRIT → incident + dedup
# ---------------------------------------------------------------------------

class TestIngest:
    def _events(self):
        return [
            MonitoringEvent(source="icinga", check="skmem-pg", ci="noroc2027",
                            severity=Severity.CRIT, message="connection refused"),
            MonitoringEvent(source="gatus", check="skchat-api", ci="skchat",
                            severity=Severity.OK, message="up"),
            MonitoringEvent(source="gatus", check="noroc2027-ssh", ci="noroc2027",
                            severity=Severity.WARN, message="slow"),
        ]

    def test_only_crit_creates_incident(self, tmp_path):
        mgr = MagicMock()
        mgr.create_incident.return_value = MagicMock(id="inc-001")
        state = IngestState(state_dir=tmp_path)

        with patch("skops.monitoring.ingest._get_itil_manager", return_value=mgr):
            summary = ingest_events(self._events(), agent="test", state=state)

        # Exactly one CRIT → one incident; OK + WARN do not
        assert mgr.create_incident.call_count == 1
        assert summary["created"] == ["inc-001"]
        assert summary["skipped_not_actionable"] == 2

    def test_dedup_suppresses_repeat_crit(self, tmp_path):
        mgr = MagicMock()
        mgr.create_incident.return_value = MagicMock(id="inc-001")
        state = IngestState(state_dir=tmp_path)

        with patch("skops.monitoring.ingest._get_itil_manager", return_value=mgr):
            ingest_events(self._events(), agent="test", state=state)
            # Second sweep with the SAME crit event must not create a duplicate
            summary2 = ingest_events(self._events(), agent="test", state=state)

        assert mgr.create_incident.call_count == 1  # still just one, total
        assert summary2["created"] == []
        assert summary2["deduped"] == 1

    def test_dedup_state_persists_across_instances(self, tmp_path):
        mgr = MagicMock()
        mgr.create_incident.return_value = MagicMock(id="inc-001")

        with patch("skops.monitoring.ingest._get_itil_manager", return_value=mgr):
            ingest_events(self._events(), agent="test", state=IngestState(state_dir=tmp_path))
            # Fresh state object, same dir → reloads dedup ledger from disk
            summary2 = ingest_events(self._events(), agent="test", state=IngestState(state_dir=tmp_path))

        assert mgr.create_incident.call_count == 1
        assert summary2["deduped"] == 1

    def test_incident_create_failure_is_captured(self, tmp_path):
        mgr = MagicMock()
        mgr.create_incident.side_effect = RuntimeError("itil down")
        state = IngestState(state_dir=tmp_path)

        with patch("skops.monitoring.ingest._get_itil_manager", return_value=mgr):
            summary = ingest_events(self._events(), agent="test", state=state)

        assert summary["created"] == []
        assert len(summary["errors"]) == 1
        # Failed create must NOT be marked deduped (so a retry can succeed)
        assert summary["deduped"] == 0

    def test_no_itil_manager_returns_error(self, tmp_path):
        state = IngestState(state_dir=tmp_path)
        with patch("skops.monitoring.ingest._get_itil_manager",
                   side_effect=RuntimeError("skcapstone missing")):
            summary = ingest_events(self._events(), agent="test", state=state)
        assert "error" in summary

    def test_end_to_end_from_icinga_fixture(self, tmp_path):
        """Full path: parse Icinga fixture → ingest → one CRIT incident."""
        mgr = MagicMock()
        mgr.create_incident.return_value = MagicMock(id="inc-pg")
        events = IcingaAdapter().parse(_load("icinga_checkresults.json"))
        state = IngestState(state_dir=tmp_path)

        with patch("skops.monitoring.ingest._get_itil_manager", return_value=mgr):
            summary = ingest_events(events, agent="test", state=state)

        # Only the exit=2 (skmem-pg CRITICAL) becomes an incident
        assert mgr.create_incident.call_count == 1
        assert summary["created"] == ["inc-pg"]
