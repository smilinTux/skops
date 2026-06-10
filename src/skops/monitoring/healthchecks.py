"""monitoring/healthchecks.py — Healthchecks.io adapter (dead-man's-switch).

Parses the Healthchecks.io `/api/v3/checks/` payload (either ``{"checks": [...]}``
or a bare list). Healthchecks is a dead-man's-switch: a *missing* ping means the
job is down. The check `status` field carries that verdict:

    up    -> OK     (pinged within period+grace)
    grace -> WARN   (period elapsed, still inside grace window)
    down  -> CRIT   (missed ping past grace — the dead-man fired)
    new / paused -> UNKNOWN (never pinged / intentionally disabled — no incident)
"""

from __future__ import annotations

import logging
from typing import Any

from .port import MonitoringAdapter, MonitoringEvent, Severity

logger = logging.getLogger("skops.monitoring.healthchecks")

_STATUS_MAP: dict[str, Severity] = {
    "up": Severity.OK,
    "grace": Severity.WARN,
    "down": Severity.CRIT,
    "new": Severity.UNKNOWN,
    "paused": Severity.UNKNOWN,
}


class HealthchecksAdapter(MonitoringAdapter):
    source = "healthchecks"

    def parse(self, payload: Any) -> list[MonitoringEvent]:
        checks = self._extract_checks(payload)
        if checks is None:
            logger.debug("healthchecks payload not parseable: %s", type(payload).__name__)
            return []

        events: list[MonitoringEvent] = []
        for chk in checks:
            if not isinstance(chk, dict):
                continue
            name = chk.get("name") or chk.get("slug") or chk.get("unique_key") or ""
            if not name:
                continue
            status = str(chk.get("status", "")).lower()
            severity = _STATUS_MAP.get(status, Severity.UNKNOWN)
            message = self._message(status, chk)
            ci = self._ci(chk, name)

            events.append(MonitoringEvent(
                source=self.source,
                check=name,
                ci=ci,
                severity=severity,
                message=message,
                raw=chk,
            ))
        return events

    @staticmethod
    def _extract_checks(payload: Any) -> list | None:
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            checks = payload.get("checks")
            if isinstance(checks, list):
                return checks
        return None

    @staticmethod
    def _message(status: str, chk: dict) -> str:
        last = chk.get("last_ping")
        if status == "down":
            return f"dead-man's-switch fired — no ping (last: {last or 'never'})"
        if status == "grace":
            return f"in grace window (last ping: {last})"
        if status == "new":
            return "never pinged"
        return f"status={status}"

    @staticmethod
    def _ci(chk: dict, name: str) -> str:
        # Prefer the first tag as a CI grouping hint; else the check name.
        tags = str(chk.get("tags", "")).split()
        return tags[0] if tags else name
