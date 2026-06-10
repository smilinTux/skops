"""monitoring/icinga.py — Icinga / Nagios ingest adapter.

Maps Nagios-plugin check-results to normalized events using the universal
plugin exit-code contract:

    0 -> OK
    1 -> WARNING
    2 -> CRITICAL
    3 -> UNKNOWN  (and any out-of-range code)

Accepts an Icinga2 check-result payload (``{"results": [...]}`` from the API)
or a bare list of result dicts. Each result carries host_name / service_name /
exit_status / plugin_output.
"""

from __future__ import annotations

import logging
from typing import Any

from .port import MonitoringAdapter, MonitoringEvent, Severity

logger = logging.getLogger("skops.monitoring.icinga")

_EXIT_MAP: dict[int, Severity] = {
    0: Severity.OK,
    1: Severity.WARN,
    2: Severity.CRIT,
    3: Severity.UNKNOWN,
}


class IcingaAdapter(MonitoringAdapter):
    source = "icinga"

    def parse(self, payload: Any) -> list[MonitoringEvent]:
        results = self._extract_results(payload)
        if results is None:
            logger.debug("icinga payload not parseable: %s", type(payload).__name__)
            return []

        events: list[MonitoringEvent] = []
        for res in results:
            if not isinstance(res, dict):
                continue
            host = res.get("host_name") or res.get("host") or ""
            service = res.get("service_name") or res.get("service") or ""
            check = service or host
            if not check:
                continue

            severity = self._exit_to_severity(res.get("exit_status"))
            message = str(res.get("plugin_output", "")).strip()[:200]
            # CI is the host the check ran against (falls back to service name).
            ci = host or service

            events.append(MonitoringEvent(
                source=self.source,
                check=check,
                ci=ci,
                severity=severity,
                message=message,
                raw=res,
            ))
        return events

    @staticmethod
    def _extract_results(payload: Any) -> list | None:
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            results = payload.get("results")
            if isinstance(results, list):
                return results
        return None

    @staticmethod
    def _exit_to_severity(exit_status: Any) -> Severity:
        try:
            code = int(exit_status)
        except (TypeError, ValueError):
            return Severity.UNKNOWN
        return _EXIT_MAP.get(code, Severity.UNKNOWN)
