"""skops.monitoring — L1 monitoring ingest adapters (ports/adapters, itsm-port).

The monitoring port (`MonitoringAdapter` + `MonitoringEvent` + `Severity`) plus
three concrete adapters that normalize external monitoring signals into the
common event shape:

    GatusAdapter         — Gatus HTTP/TCP/SSH endpoint health results
    HealthchecksAdapter  — Healthchecks.io dead-man's-switch (missing ping = down)
    IcingaAdapter        — Icinga/Nagios check-results (exit 0/1/2/3)

CRIT/down events flow into incident creation via skops.monitoring.ingest, which
reuses the existing itil_flow machinery (L1 itsm-port).
"""

from __future__ import annotations

from typing import Optional

from .gatus import GatusAdapter
from .healthchecks import HealthchecksAdapter
from .icinga import IcingaAdapter
from .port import MonitoringAdapter, MonitoringEvent, Severity

__all__ = [
    "MonitoringAdapter",
    "MonitoringEvent",
    "Severity",
    "GatusAdapter",
    "HealthchecksAdapter",
    "IcingaAdapter",
    "get_adapter",
    "ADAPTERS",
]

ADAPTERS: dict[str, type[MonitoringAdapter]] = {
    "gatus": GatusAdapter,
    "healthchecks": HealthchecksAdapter,
    "icinga": IcingaAdapter,
}


def get_adapter(source: str) -> Optional[MonitoringAdapter]:
    """Return an adapter instance for the named source, or None if unknown."""
    cls = ADAPTERS.get((source or "").lower())
    return cls() if cls else None
