"""itsm/freshservice.py — Freshservice adapter (L3: SaaS ITSM, REST API v2).

Freshservice API v2 returns `{"tickets": [...]}` (and `{"assets": [...]}` for the
CMDB side). Tickets carry numeric `status` and `priority` codes plus a `type`
("Incident" / "Service Request" / ...). We normalize those codes into the common
ITSMTicket shape.

Status codes (v2): 2=Open 3=Pending 4=Resolved 5=Closed.
Priority codes (v2): 1=Low 2=Medium 3=High 4=Urgent → P4..P1.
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

logger = logging.getLogger("skops.itsm.freshservice")

_STATUS_MAP: dict[int, TicketState] = {
    2: TicketState.OPEN,
    3: TicketState.IN_PROGRESS,   # Pending
    4: TicketState.RESOLVED,
    5: TicketState.CLOSED,
}

# Freshservice priority 1(Low)..4(Urgent) → P4..P1 (P1 = most urgent).
_PRIORITY_MAP: dict[int, str] = {1: "P4", 2: "P3", 3: "P2", 4: "P1"}

_TYPE_MAP: dict[str, TicketKind] = {
    "incident": TicketKind.INCIDENT,
    "service request": TicketKind.REQUEST,
    "change": TicketKind.CHANGE,
    "problem": TicketKind.PROBLEM,
}


class FreshserviceAdapter(ITSMAdapter):
    source = "freshservice"

    def parse_tickets(self, payload: Any) -> list[ITSMTicket]:
        tickets_raw = self._extract(payload, "tickets")
        if tickets_raw is None:
            logger.debug("freshservice payload not parseable: %s", type(payload).__name__)
            return []

        out: list[ITSMTicket] = []
        for t in tickets_raw:
            if not isinstance(t, dict):
                continue
            tid = t.get("id")
            subject = str(t.get("subject") or "").strip()
            if tid is None or not subject:
                continue

            kind = _TYPE_MAP.get(str(t.get("type", "")).strip().lower(), TicketKind.INCIDENT)
            state = self._state(t.get("status"))
            priority = _PRIORITY_MAP.get(self._int(t.get("priority")), "P3")
            ci = self._ci(t)

            out.append(ITSMTicket(
                source=self.source,
                ref=f"FS-{tid}",
                kind=kind,
                title=subject,
                ci=ci,
                state=state,
                priority=priority,
                description=str(t.get("description_text") or t.get("description") or "")[:1000],
                raw=t,
            ))
        return out

    @staticmethod
    def _extract(payload: Any, key: str) -> list | None:
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            v = payload.get(key)
            if isinstance(v, list):
                return v
        return None

    @staticmethod
    def _int(v: Any) -> int:
        try:
            return int(v)
        except (TypeError, ValueError):
            return -1

    @classmethod
    def _state(cls, raw: Any) -> TicketState:
        return _STATUS_MAP.get(cls._int(raw), TicketState.UNKNOWN)

    @staticmethod
    def _ci(t: dict) -> str:
        cf = t.get("custom_fields")
        if isinstance(cf, dict):
            ci = cf.get("affected_ci") or cf.get("ci")
            if ci:
                return str(ci)
        return ""

    def fetch(self) -> list[ITSMTicket]:
        if self.transport is None:
            raise RuntimeError("freshservice: no transport injected (live fetch unavailable)")
        url = f"{self.base_url}/api/v2/tickets"
        payload = self.transport.get(url, token=self.token)
        return self.parse_tickets(payload)
