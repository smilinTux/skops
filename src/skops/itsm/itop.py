"""itsm/itop.py — iTop adapter (L2: self-hosted ITIL + CMDB).

iTop exposes a single REST/JSON endpoint (`/webservices/rest.php`) driven by an
`operation` field. `core/get` returns an `objects` map keyed by `Class::key`,
each carrying a `fields` dict. We normalize the UserRequest / Incident / Change /
Problem classes into ITSMTickets, and FunctionalCI / Server classes into
ConfigItems — one vendor, both ports.

Standalone-testable: parse_tickets()/parse_cis() take the decoded `core/get`
payload directly (a fixture). Live fetch goes through the injected transport.
"""

from __future__ import annotations

import logging
from typing import Any

from .port import (
    CMDBAdapter,
    ConfigItem,
    ITSMAdapter,
    ITSMTicket,
    TicketKind,
    TicketState,
)

logger = logging.getLogger("skops.itsm.itop")

# iTop finalclass / class → normalized TicketKind.
_CLASS_TO_KIND: dict[str, TicketKind] = {
    "userrequest": TicketKind.REQUEST,
    "incident": TicketKind.INCIDENT,
    "change": TicketKind.CHANGE,
    "normalchange": TicketKind.CHANGE,
    "routinechange": TicketKind.CHANGE,
    "emergencychange": TicketKind.CHANGE,
    "problem": TicketKind.PROBLEM,
}

# iTop status → normalized TicketState.
_STATUS_TO_STATE: dict[str, TicketState] = {
    "new": TicketState.OPEN,
    "assigned": TicketState.IN_PROGRESS,
    "approved": TicketState.IN_PROGRESS,
    "pending": TicketState.IN_PROGRESS,
    "escalated_tto": TicketState.IN_PROGRESS,
    "escalated_ttr": TicketState.IN_PROGRESS,
    "resolved": TicketState.RESOLVED,
    "closed": TicketState.CLOSED,
    "rejected": TicketState.CLOSED,
}

# iTop priority "1".."4" → normalized "P1".."P4".
_PRIORITY = {"1": "P1", "2": "P2", "3": "P3", "4": "P4"}


def _classify(fields: dict, obj_class: str) -> TicketKind:
    final = str(fields.get("finalclass") or obj_class or "").lower()
    if final in _CLASS_TO_KIND:
        return _CLASS_TO_KIND[final]
    # UserRequest defaults to incident-like handling only if explicitly an incident
    for key, kind in _CLASS_TO_KIND.items():
        if key in final:
            return kind
    return TicketKind.REQUEST


class ITopAdapter(ITSMAdapter):
    """iTop ITSM side — UserRequest/Incident/Change/Problem → ITSMTicket."""

    source = "itop"

    def parse_tickets(self, payload: Any) -> list[ITSMTicket]:
        objects = self._extract_objects(payload)
        if objects is None:
            logger.debug("itop payload not parseable: %s", type(payload).__name__)
            return []

        tickets: list[ITSMTicket] = []
        for obj_key, obj in objects.items():
            if not isinstance(obj, dict):
                continue
            fields = obj.get("fields")
            if not isinstance(fields, dict):
                continue
            obj_class = obj.get("class") or str(obj_key).split("::")[0]
            ref = fields.get("ref") or str(obj.get("key") or obj_key)
            title = str(fields.get("title") or "").strip()
            if not ref or not title:
                continue

            kind = _classify(fields, obj_class)
            # A UserRequest with high priority + incident-class is treated as incident.
            if kind == TicketKind.REQUEST and "incident" in str(obj_class).lower():
                kind = TicketKind.INCIDENT

            state = _STATUS_TO_STATE.get(str(fields.get("status", "")).lower(),
                                         TicketState.UNKNOWN)
            priority = _PRIORITY.get(str(fields.get("priority", "")).strip(), "P3")
            ci = str(fields.get("functionalci_id_friendlyname") or "").strip()

            tickets.append(ITSMTicket(
                source=self.source,
                ref=str(ref),
                kind=kind,
                title=title,
                ci=ci,
                state=state,
                priority=priority,
                description=str(fields.get("description") or "")[:1000],
                raw=obj,
            ))
        return tickets

    @staticmethod
    def _extract_objects(payload: Any) -> dict | None:
        if isinstance(payload, dict):
            objs = payload.get("objects")
            if isinstance(objs, dict):
                return objs
            # A core/get can return {"objects": null} when nothing matched.
            if "objects" in payload:
                return {}
        return None

    def fetch(self) -> list[ITSMTicket]:
        """Live: POST a core/get operation via the injected transport."""
        if self.transport is None:
            raise RuntimeError("itop: no transport injected (live fetch unavailable)")
        body = {
            "operation": "core/get",
            "class": "UserRequest",
            "key": "SELECT UserRequest WHERE status NOT IN ('closed','resolved')",
            "output_fields": "*",
        }
        url = f"{self.base_url}/webservices/rest.php?version=1.3"
        payload = self.transport.post(url, body=body, token=self.token)
        return self.parse_tickets(payload)


# iTop CMDB classes → graph label.
_CI_CLASS_TO_LABEL = {
    "server": "Host",
    "physicaldevice": "Host",
    "virtualmachine": "Host",
    "functionalci": "Service",
    "applicationsolution": "Service",
    "webapplication": "Service",
}


class ITopCMDBAdapter(CMDBAdapter):
    """iTop CMDB side — FunctionalCI / Server classes → ConfigItem."""

    source = "itop"

    def parse_cis(self, payload: Any) -> list[ConfigItem]:
        objects = ITopAdapter._extract_objects(payload)
        if objects is None:
            logger.debug("itop cmdb payload not parseable: %s", type(payload).__name__)
            return []

        cis: list[ConfigItem] = []
        for obj_key, obj in objects.items():
            if not isinstance(obj, dict):
                continue
            fields = obj.get("fields")
            if not isinstance(fields, dict):
                continue
            name = str(fields.get("name") or fields.get("friendlyname") or "").strip()
            if not name:
                continue
            obj_class = str(obj.get("class") or fields.get("finalclass")
                            or str(obj_key).split("::")[0] or "").lower()
            label = _CI_CLASS_TO_LABEL.get(obj_class, "Service")

            cis.append(ConfigItem(
                source=self.source,
                name=name,
                ci_type=label,
                status=str(fields.get("status") or "production").lower(),
                ip=str(fields.get("managementip") or fields.get("ip") or ""),
                role=str(fields.get("type") or fields.get("brand_name") or ""),
                attrs={"itop_class": obj_class},
                raw=obj,
            ))
        return cis
