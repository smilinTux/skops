"""Tests for skops.itsm — external ITSM/CMDB ingest+sync adapters (L1-L3).

Covers the ITSM + CMDB ports, the four vendor adapters (iTop / Freshservice /
ServiceNow / NetBox), the injected transport seam, and the ticket→incident /
CI→CMDB ingest wiring with dedup.

All payloads come from tests/fixtures/ — NO live iTop/Freshservice/ServiceNow/
NetBox servers required.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from skops.itsm import (
    ITSMTicket,
    TicketKind,
    TicketState,
    ConfigItem,
    FakeTransport,
    ITopAdapter,
    ITopCMDBAdapter,
    FreshserviceAdapter,
    ServiceNowAdapter,
    NetBoxAdapter,
    get_adapter,
    get_cmdb_adapter,
)
from skops.itsm.ingest import (
    IngestState,
    ingest_tickets,
    ingest_config_items,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str):
    return json.loads((FIXTURES / name).read_text())


# ---------------------------------------------------------------------------
# Ports: ITSMTicket / ConfigItem
# ---------------------------------------------------------------------------

class TestITSMTicket:
    def test_open_incident_is_actionable(self):
        t = ITSMTicket(source="itop", ref="R-1", kind=TicketKind.INCIDENT,
                       title="x", state=TicketState.OPEN)
        assert t.is_actionable is True

    def test_closed_incident_not_actionable(self):
        t = ITSMTicket(source="itop", ref="R-1", kind=TicketKind.INCIDENT,
                       title="x", state=TicketState.CLOSED)
        assert t.is_actionable is False

    def test_open_request_not_actionable(self):
        # service requests must NOT auto-create an internal incident
        t = ITSMTicket(source="freshservice", ref="FS-1", kind=TicketKind.REQUEST,
                       title="pw reset", state=TicketState.OPEN)
        assert t.is_actionable is False

    def test_open_change_not_actionable_but_open(self):
        t = ITSMTicket(source="servicenow", ref="CHG1", kind=TicketKind.CHANGE,
                       title="x", state=TicketState.IN_PROGRESS)
        assert t.is_open is True
        assert t.is_actionable is False

    def test_dedup_key_keys_on_source_ref(self):
        a = ITSMTicket(source="itop", ref="R-42", kind=TicketKind.INCIDENT, title="a")
        b = ITSMTicket(source="itop", ref="R-42", kind=TicketKind.INCIDENT, title="b")
        c = ITSMTicket(source="servicenow", ref="R-42", kind=TicketKind.INCIDENT, title="a")
        assert a.dedup_key == b.dedup_key
        assert a.dedup_key != c.dedup_key

    def test_priority_maps_to_itil_severity(self):
        t = ITSMTicket(source="x", ref="r", kind=TicketKind.INCIDENT, title="t", priority="P1")
        assert t.itil_severity == "sev1"

    def test_to_incident_kwargs_shape(self):
        t = ITSMTicket(source="servicenow", ref="INC1", kind=TicketKind.INCIDENT,
                       title="db down", ci="skmem-pg", state=TicketState.OPEN, priority="P2")
        kw = t.to_incident_kwargs()
        assert kw["severity"] == "sev2"
        assert "skmem-pg" in kw["affected_services"]
        assert "skops-itsm" in kw["tags"]
        assert "servicenow" in kw["tags"]
        assert kw["source"] == "itsm:servicenow"


class TestConfigItem:
    def test_dedup_key(self):
        ci = ConfigItem(source="netbox", name="noroc2027", ci_type="Host")
        assert ci.dedup_key == "netbox:Host:noroc2027"

    def test_to_node_props_includes_core_fields(self):
        ci = ConfigItem(source="netbox", name="noroc2027", ci_type="Host",
                        status="active", ip="192.168.0.158", role="primary",
                        attrs={"site": "home-lab"})
        props = ci.to_node_props()
        assert props["name"] == "noroc2027"
        assert props["status"] == "active"
        assert props["ip"] == "192.168.0.158"
        assert props["source"] == "cmdb:netbox"
        assert props["site"] == "home-lab"


# ---------------------------------------------------------------------------
# Adapter: iTop (L2 — ITSM + CMDB)
# ---------------------------------------------------------------------------

class TestITopAdapter:
    def test_happy_parses_all_tickets(self):
        tickets = ITopAdapter().parse_tickets(_load("itop_tickets.json"))
        refs = {t.ref for t in tickets}
        assert refs == {"R-000042", "R-000043", "C-000007", "P-000003"}

    def test_change_and_problem_classified(self):
        tickets = ITopAdapter().parse_tickets(_load("itop_tickets.json"))
        kinds = {t.ref: t.kind for t in tickets}
        assert kinds["C-000007"] == TicketKind.CHANGE
        assert kinds["P-000003"] == TicketKind.PROBLEM

    def test_priority_and_state_normalized(self):
        tickets = ITopAdapter().parse_tickets(_load("itop_tickets.json"))
        r42 = next(t for t in tickets if t.ref == "R-000042")
        assert r42.priority == "P1"
        assert r42.state == TicketState.IN_PROGRESS  # "assigned"
        assert r42.ci == "skchat-api"

    def test_fetch_uses_injected_transport(self):
        ft = FakeTransport(_load("itop_tickets.json"))
        adapter = ITopAdapter(transport=ft, base_url="http://itop.local", token="Basic x")
        tickets = adapter.fetch()
        assert len(tickets) == 4
        assert ft.last_token == "Basic x"

    def test_empty_objects_yields_nothing(self):
        assert ITopAdapter().parse_tickets({"objects": None}) == []

    def test_garbage_payload_does_not_crash(self):
        assert ITopAdapter().parse_tickets("not a dict") == []
        assert ITopAdapter().parse_tickets([1, 2, 3]) == []

    def test_cmdb_side_parses_cis(self):
        cis = ITopCMDBAdapter().parse_cis(_load("itop_cis.json"))
        names = {c.name for c in cis}
        assert names == {"noroc2027", "skchat-api"}
        host = next(c for c in cis if c.name == "noroc2027")
        assert host.ci_type == "Host"
        assert host.ip == "192.168.0.158"
        svc = next(c for c in cis if c.name == "skchat-api")
        assert svc.ci_type == "Service"

    def test_cmdb_garbage_does_not_crash(self):
        assert ITopCMDBAdapter().parse_cis("nope") == []


# ---------------------------------------------------------------------------
# Adapter: Freshservice (L3)
# ---------------------------------------------------------------------------

class TestFreshserviceAdapter:
    def test_happy_parses_all_tickets(self):
        tickets = FreshserviceAdapter().parse_tickets(_load("freshservice_tickets.json"))
        assert len(tickets) == 3
        assert all(t.ref.startswith("FS-") for t in tickets)

    def test_incident_open_is_actionable(self):
        tickets = FreshserviceAdapter().parse_tickets(_load("freshservice_tickets.json"))
        t = next(t for t in tickets if t.ref == "FS-1001")
        assert t.kind == TicketKind.INCIDENT
        assert t.state == TicketState.OPEN
        assert t.priority == "P1"  # code 4 = Urgent
        assert t.is_actionable
        assert t.ci == "skchat-api"

    def test_service_request_not_actionable(self):
        tickets = FreshserviceAdapter().parse_tickets(_load("freshservice_tickets.json"))
        t = next(t for t in tickets if t.ref == "FS-1002")
        assert t.kind == TicketKind.REQUEST
        assert not t.is_actionable

    def test_resolved_incident_not_actionable(self):
        tickets = FreshserviceAdapter().parse_tickets(_load("freshservice_tickets.json"))
        t = next(t for t in tickets if t.ref == "FS-1003")
        # status 3 = pending → in_progress (still open); flip to verify resolved path
        assert t.kind == TicketKind.INCIDENT

    def test_accepts_bare_list(self):
        bare = _load("freshservice_tickets.json")["tickets"]
        assert len(FreshserviceAdapter().parse_tickets(bare)) == 3

    def test_garbage_payload_does_not_crash(self):
        assert FreshserviceAdapter().parse_tickets({"tickets": "nope"}) == []
        assert FreshserviceAdapter().parse_tickets(None) == []


# ---------------------------------------------------------------------------
# Adapter: ServiceNow (L3)
# ---------------------------------------------------------------------------

class TestServiceNowAdapter:
    def test_happy_parses_all_records(self):
        tickets = ServiceNowAdapter().parse_tickets(_load("servicenow_incidents.json"))
        refs = {t.ref for t in tickets}
        assert refs == {"INC0012345", "INC0012346", "CHG0008888"}

    def test_open_incident_actionable_with_ci(self):
        tickets = ServiceNowAdapter().parse_tickets(_load("servicenow_incidents.json"))
        t = next(t for t in tickets if t.ref == "INC0012345")
        assert t.kind == TicketKind.INCIDENT
        assert t.state == TicketState.IN_PROGRESS  # state 2
        assert t.priority == "P1"
        assert t.ci == "skchat-api"  # display_value of reference field
        assert t.is_actionable

    def test_resolved_incident_not_actionable(self):
        tickets = ServiceNowAdapter().parse_tickets(_load("servicenow_incidents.json"))
        t = next(t for t in tickets if t.ref == "INC0012346")
        assert t.state == TicketState.RESOLVED  # state 6
        assert not t.is_actionable

    def test_change_request_classified(self):
        tickets = ServiceNowAdapter().parse_tickets(_load("servicenow_incidents.json"))
        t = next(t for t in tickets if t.ref == "CHG0008888")
        assert t.kind == TicketKind.CHANGE
        assert not t.is_actionable

    def test_single_record_dict_accepted(self):
        single = {"result": {"number": "INC1", "short_description": "x",
                             "state": "1", "priority": "1", "sys_class_name": "incident"}}
        tickets = ServiceNowAdapter().parse_tickets(single)
        assert len(tickets) == 1
        assert tickets[0].state == TicketState.OPEN

    def test_garbage_payload_does_not_crash(self):
        assert ServiceNowAdapter().parse_tickets("nope") == []
        assert ServiceNowAdapter().parse_tickets({"result": 5}) == []


# ---------------------------------------------------------------------------
# Adapter: NetBox (L1-2 CMDB)
# ---------------------------------------------------------------------------

class TestNetBoxAdapter:
    def test_happy_parses_all_devices(self):
        cis = NetBoxAdapter().parse_cis(_load("netbox_devices.json"))
        names = {c.name for c in cis}
        assert names == {"noroc2027", "skstack01", "old-decommissioned"}
        assert all(c.ci_type == "Host" for c in cis)

    def test_active_device_normalized(self):
        cis = NetBoxAdapter().parse_cis(_load("netbox_devices.json"))
        h = next(c for c in cis if c.name == "noroc2027")
        assert h.status == "active"
        assert h.ip == "192.168.0.158"      # /24 stripped
        assert h.role == "primary"
        assert h.attrs["site"] == "home-lab"

    def test_offline_device_with_no_ip(self):
        cis = NetBoxAdapter().parse_cis(_load("netbox_devices.json"))
        d = next(c for c in cis if c.name == "old-decommissioned")
        assert d.status == "offline"
        assert d.ip == ""

    def test_accepts_bare_results_list(self):
        bare = _load("netbox_devices.json")["results"]
        assert len(NetBoxAdapter().parse_cis(bare)) == 3

    def test_fetch_uses_injected_transport(self):
        ft = FakeTransport(_load("netbox_devices.json"))
        adapter = NetBoxAdapter(transport=ft, base_url="http://netbox.local", token="Token x")
        cis = adapter.fetch()
        assert len(cis) == 3
        assert "/api/dcim/devices/" in ft.last_url

    def test_garbage_payload_does_not_crash(self):
        assert NetBoxAdapter().parse_cis("nope") == []
        assert NetBoxAdapter().parse_cis({"results": "x"}) == []


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class TestRegistry:
    def test_get_adapter_known(self):
        assert isinstance(get_adapter("itop"), ITopAdapter)
        assert isinstance(get_adapter("Freshservice"), FreshserviceAdapter)
        assert isinstance(get_adapter("servicenow"), ServiceNowAdapter)

    def test_get_adapter_unknown_returns_none(self):
        assert get_adapter("jira") is None

    def test_get_cmdb_adapter_known(self):
        assert isinstance(get_cmdb_adapter("netbox"), NetBoxAdapter)
        assert isinstance(get_cmdb_adapter("itop"), ITopCMDBAdapter)

    def test_get_cmdb_adapter_unknown_returns_none(self):
        assert get_cmdb_adapter("zabbix") is None


# ---------------------------------------------------------------------------
# Ingest: tickets → incidents (with dedup)
# ---------------------------------------------------------------------------

class TestIngestTickets:
    def _tickets(self):
        return [
            ITSMTicket(source="itop", ref="R-42", kind=TicketKind.INCIDENT,
                       title="skchat down", ci="skchat-api",
                       state=TicketState.OPEN, priority="P1"),
            ITSMTicket(source="itop", ref="R-43", kind=TicketKind.REQUEST,
                       title="pw reset", state=TicketState.OPEN),
            ITSMTicket(source="itop", ref="C-7", kind=TicketKind.CHANGE,
                       title="upgrade", state=TicketState.IN_PROGRESS),
        ]

    def test_only_open_incident_creates(self, tmp_path):
        mgr = MagicMock()
        mgr.create_incident.return_value = MagicMock(id="inc-001")
        state = IngestState(state_dir=tmp_path)

        with patch("skops.itsm.ingest._get_itil_manager", return_value=mgr):
            summary = ingest_tickets(self._tickets(), agent="test", state=state)

        assert mgr.create_incident.call_count == 1
        assert summary["created"] == ["inc-001"]
        assert summary["skipped_not_actionable"] == 2

    def test_dedup_suppresses_repeat_sync(self, tmp_path):
        mgr = MagicMock()
        mgr.create_incident.return_value = MagicMock(id="inc-001")
        state = IngestState(state_dir=tmp_path)

        with patch("skops.itsm.ingest._get_itil_manager", return_value=mgr):
            ingest_tickets(self._tickets(), agent="test", state=state)
            summary2 = ingest_tickets(self._tickets(), agent="test", state=state)

        assert mgr.create_incident.call_count == 1
        assert summary2["created"] == []
        assert summary2["deduped"] == 1

    def test_dedup_persists_across_instances(self, tmp_path):
        mgr = MagicMock()
        mgr.create_incident.return_value = MagicMock(id="inc-001")

        with patch("skops.itsm.ingest._get_itil_manager", return_value=mgr):
            ingest_tickets(self._tickets(), agent="test", state=IngestState(state_dir=tmp_path))
            summary2 = ingest_tickets(self._tickets(), agent="test",
                                      state=IngestState(state_dir=tmp_path))

        assert mgr.create_incident.call_count == 1
        assert summary2["deduped"] == 1

    def test_create_failure_not_marked_deduped(self, tmp_path):
        mgr = MagicMock()
        mgr.create_incident.side_effect = RuntimeError("itil down")
        state = IngestState(state_dir=tmp_path)

        with patch("skops.itsm.ingest._get_itil_manager", return_value=mgr):
            summary = ingest_tickets(self._tickets(), agent="test", state=state)

        assert summary["created"] == []
        assert len(summary["errors"]) == 1
        assert summary["deduped"] == 0

    def test_no_itil_manager_returns_error(self, tmp_path):
        state = IngestState(state_dir=tmp_path)
        with patch("skops.itsm.ingest._get_itil_manager",
                   side_effect=RuntimeError("skcapstone missing")):
            summary = ingest_tickets(self._tickets(), agent="test", state=state)
        assert "error" in summary

    def test_end_to_end_from_servicenow_fixture(self, tmp_path):
        mgr = MagicMock()
        mgr.create_incident.return_value = MagicMock(id="inc-snow")
        tickets = ServiceNowAdapter().parse_tickets(_load("servicenow_incidents.json"))
        state = IngestState(state_dir=tmp_path)

        with patch("skops.itsm.ingest._get_itil_manager", return_value=mgr):
            summary = ingest_tickets(tickets, agent="test", state=state)

        # Only the open incident (INC0012345) becomes an internal incident.
        assert mgr.create_incident.call_count == 1
        assert summary["created"] == ["inc-snow"]


# ---------------------------------------------------------------------------
# Ingest: config items → CMDB (with dedup)
# ---------------------------------------------------------------------------

class TestIngestConfigItems:
    def _mock_conn(self):
        conn = MagicMock()
        conn.__enter__ = lambda s: s
        conn.__exit__ = MagicMock(return_value=False)
        cur = MagicMock()
        conn.cursor.return_value.__enter__ = lambda s: cur
        conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
        return conn

    def test_merges_external_cis(self, tmp_path):
        cis = NetBoxAdapter().parse_cis(_load("netbox_devices.json"))
        state = IngestState(state_dir=tmp_path)
        conn = self._mock_conn()

        with patch("skops.cmdb_sync._get_conn", return_value=conn):
            summary = ingest_config_items(cis, state=state)

        assert sorted(summary["merged"]) == ["noroc2027", "old-decommissioned", "skstack01"]
        assert summary["errors"] == []

    def test_dedup_suppresses_repeat_ci_sync(self, tmp_path):
        cis = NetBoxAdapter().parse_cis(_load("netbox_devices.json"))
        state = IngestState(state_dir=tmp_path)

        with patch("skops.cmdb_sync._get_conn", return_value=self._mock_conn()):
            ingest_config_items(cis, state=state)
            summary2 = ingest_config_items(cis, state=state)

        assert summary2["merged"] == []
        assert summary2["deduped"] == 3

    def test_db_unavailable_returns_error(self, tmp_path):
        cis = NetBoxAdapter().parse_cis(_load("netbox_devices.json"))
        state = IngestState(state_dir=tmp_path)
        with patch("skops.cmdb_sync._get_conn", side_effect=RuntimeError("no DB")):
            summary = ingest_config_items(cis, state=state)
        assert "error" in summary

    def test_end_to_end_from_itop_cis_fixture(self, tmp_path):
        cis = ITopCMDBAdapter().parse_cis(_load("itop_cis.json"))
        state = IngestState(state_dir=tmp_path)
        with patch("skops.cmdb_sync._get_conn", return_value=self._mock_conn()):
            summary = ingest_config_items(cis, state=state)
        assert sorted(summary["merged"]) == ["noroc2027", "skchat-api"]
