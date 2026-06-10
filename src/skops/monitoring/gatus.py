"""monitoring/gatus.py — Gatus adapter.

Parses Gatus endpoint-status payloads (the `/api/v1/endpoints/statuses` shape):
a list of endpoints, each with a `results` array of timestamped checks
(HTTP / TCP / SSH / etc.). The latest result decides the current severity —
a failed result (`success == false`) is CRIT (down), success is OK.
"""

from __future__ import annotations

import logging
from typing import Any

from .port import MonitoringAdapter, MonitoringEvent, Severity

logger = logging.getLogger("skops.monitoring.gatus")


class GatusAdapter(MonitoringAdapter):
    source = "gatus"

    def parse(self, payload: Any) -> list[MonitoringEvent]:
        if not isinstance(payload, list):
            logger.debug("gatus payload is not a list: %s", type(payload).__name__)
            return []

        events: list[MonitoringEvent] = []
        for endpoint in payload:
            if not isinstance(endpoint, dict):
                continue
            name = endpoint.get("name") or endpoint.get("key") or ""
            if not name:
                continue
            results = endpoint.get("results") or []
            if not isinstance(results, list) or not results:
                # No data yet for this endpoint — nothing to report.
                continue
            latest = results[-1]
            if not isinstance(latest, dict):
                continue

            success = bool(latest.get("success"))
            severity = Severity.OK if success else Severity.CRIT
            message = self._message(latest, success)
            ci = endpoint.get("group") or self._host_to_ci(latest) or name

            events.append(MonitoringEvent(
                source=self.source,
                check=name,
                ci=ci,
                severity=severity,
                message=message,
                raw=latest,
            ))
        return events

    @staticmethod
    def _message(result: dict, success: bool) -> str:
        if success:
            status = result.get("status")
            return f"OK (status {status})" if status else "OK"
        errors = result.get("errors") or []
        if errors:
            return "; ".join(str(e) for e in errors)[:200]
        status = result.get("status")
        if status:
            return f"HTTP {status}"
        # Fall back to first failing condition
        for cond in result.get("conditions") or []:
            if isinstance(cond, dict) and not cond.get("success", True):
                return f"condition failed: {cond.get('condition', '?')}"
        return "check failed"

    @staticmethod
    def _host_to_ci(result: dict) -> str:
        host = result.get("hostname") or ""
        # Strip :port for a cleaner CI label
        return host.split(":")[0] if host else ""
