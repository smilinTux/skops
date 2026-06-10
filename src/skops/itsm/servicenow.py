"""itsm/servicenow.py — ServiceNow adapter (L3: enterprise ITSM, Table API).

ServiceNow's Table API returns `{"result": [...]}`, each record a flat dict of
field name → value (or, for reference fields, `{"display_value": ..., "value": ...}`).
The `sys_class_name` distinguishes incident / change_request / problem. State is a
numeric code; priority is "1".."5".

State codes (incident default): 1=New 2=In Progress 3=On Hold 6=Resolved 7=Closed.
Priority: 1=Critical .. 4=Low → P1..P4.
"""

from __future__ import annotations

import logging
from typing import Any

from .port import (
    ITSMAdapter,
    ITSMTicket,
    TicketKind,
    TicketState,
)

logger = logging.getLogger("skops.itsm.servicenow")

_CLASS_TO_KIND: dict[str, TicketKind] = {
    "incident": TicketKind.INCIDENT,
    "change_request": TicketKind.CHANGE,
    "problem": TicketKind.PROBLEM,
    "sc_request": TicketKind.REQUEST,
}

_STATE_MAP: dict[int, TicketState] = {
    1: TicketState.OPEN,          # New
    2: TicketState.IN_PROGRESS,
    3: TicketState.IN_PROGRESS,   # On Hold
    6: TicketState.RESOLVED,
    7: TicketState.CLOSED,
    8: TicketState.CLOSED,        # Canceled
}

# ServiceNow priority "1"(Critical)..4(Low) → P1..P4.
_PRIORITY_MAP: dict[int, str] = {1: "P1", 2: "P2", 3: "P3", 4: "P4", 5: "P4"}


class ServiceNowAdapter(ITSMAdapter):
    source = "servicenow"

    def parse_tickets(self, payload: Any) -> list[ITSMTicket]:
        records = self._extract(payload)
        if records is None:
            logger.debug("servicenow payload not parseable: %s", type(payload).__name__)
            return []

        out: list[ITSMTicket] = []
        for r in records:
            if not isinstance(r, dict):
                continue
            number = str(r.get("number") or r.get("sys_id") or "").strip()
            title = str(r.get("short_description") or "").strip()
            if not number or not title:
                continue

            cls = str(r.get("sys_class_name") or "incident").strip().lower()
            kind = _CLASS_TO_KIND.get(cls, TicketKind.INCIDENT)
            state = _STATE_MAP.get(self._int(r.get("state")), TicketState.UNKNOWN)
            priority = _PRIORITY_MAP.get(self._int(r.get("priority")), "P3")
            ci = self._ref_value(r.get("cmdb_ci"))

            out.append(ITSMTicket(
                source=self.source,
                ref=number,
                kind=kind,
                title=title,
                ci=ci,
                state=state,
                priority=priority,
                description=str(r.get("description") or "")[:1000],
                raw=r,
            ))
        return out

    @staticmethod
    def _extract(payload: Any) -> list | None:
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            v = payload.get("result")
            if isinstance(v, list):
                return v
            if isinstance(v, dict):  # single-record Table API GET
                return [v]
        return None

    @staticmethod
    def _int(v: Any) -> int:
        try:
            return int(v)
        except (TypeError, ValueError):
            return -1

    @staticmethod
    def _ref_value(v: Any) -> str:
        """Reference fields come as {"display_value":..,"value":..} or a bare string."""
        if isinstance(v, dict):
            return str(v.get("display_value") or v.get("value") or "")
        return str(v or "")

    def fetch(self) -> list[ITSMTicket]:
        if self.transport is None:
            raise RuntimeError("servicenow: no transport injected (live fetch unavailable)")
        url = f"{self.base_url}/api/now/table/incident?sysparm_query=active=true"
        payload = self.transport.get(url, token=self.token)
        return self.parse_tickets(payload)
