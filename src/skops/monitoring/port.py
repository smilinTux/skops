"""monitoring/port.py — the L1 monitoring port (ports/adapters).

Defines the clean interface that every monitoring source plugs into:

    MonitoringAdapter.parse(payload) -> list[MonitoringEvent]

A `MonitoringEvent` is the normalized, source-agnostic shape. CRIT/down events
flow into skops' incident creation (the itsm-port at L1) via
`skops.monitoring.ingest`. The three concrete adapters (Gatus, Healthchecks.io,
Icinga/Nagios) implement this port — they translate their wire payload into the
common shape and never talk to ITIL directly (separation of concerns).

Design rule (matches skhealer/cmdb_sync): adapters parse fixture/sample payloads
standalone — no live monitoring server required.
"""

from __future__ import annotations

import enum
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class Severity(str, enum.Enum):
    """Normalized severity, source-agnostic.

    Ordering mirrors plugin exit semantics: OK < WARN < CRIT, with UNKNOWN as a
    distinct non-OK-but-not-down state (never auto-creates an incident).
    """

    OK = "ok"
    WARN = "warn"
    CRIT = "crit"
    UNKNOWN = "unknown"


# Map normalized severity → ITIL incident severity (sev1..sev4).
_SEV_TO_ITIL: dict[Severity, str] = {
    Severity.CRIT: "sev2",
    Severity.WARN: "sev3",
    Severity.UNKNOWN: "sev4",
    Severity.OK: "sev4",
}


@dataclass
class MonitoringEvent:
    """Normalized monitoring signal — the common shape every adapter emits.

    Attributes:
        source: Originating adapter ("gatus" / "healthchecks" / "icinga").
        check:  The check/monitor name (e.g. "skchat-api", "disk /").
        ci:     Configuration item / host the check pertains to.
        severity: Normalized Severity.
        message: Human-readable plugin/check output.
        raw:    The original per-check payload (for debugging / audit).
    """

    source: str
    check: str
    ci: str
    severity: Severity
    message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_actionable(self) -> bool:
        """Only CRIT/down events create incidents. WARN/UNKNOWN/OK do not.

        (WARN is surfaced/logged but does not auto-open an incident at L1 —
        avoids alert fatigue; matches the design's 'something broke'→incident.)
        """
        return self.severity == Severity.CRIT

    @property
    def dedup_key(self) -> str:
        """Stable key for incident dedup.

        Keys on source+check+severity (NOT the volatile message) so repeated
        signals for the same down check collapse to one incident, the same way
        FlowState.already_promoted_incident gates the itil_flow transitions.
        """
        return f"{self.source}:{self.check}:{self.severity.value}"

    def to_incident_kwargs(self) -> dict[str, Any]:
        """Translate this event into ITILManager.create_incident kwargs."""
        return {
            "title": f"{self.check}: {self.message}"[:100] or f"{self.check} down",
            "severity": _SEV_TO_ITIL.get(self.severity, "sev3"),
            "source": "monitoring",
            "affected_services": [self.ci] if self.ci else [],
            "impact": f"[{self.source}] {self.check} on {self.ci}: {self.message}",
            "tags": ["skops-monitoring", self.source],
        }


class MonitoringAdapter(ABC):
    """The monitoring port. Each source is an adapter implementing parse()."""

    #: Adapter identifier, stamped onto every emitted event's `source`.
    source: str = "monitoring"

    @abstractmethod
    def parse(self, payload: Any) -> list[MonitoringEvent]:
        """Normalize a source payload into MonitoringEvents.

        Must degrade gracefully — malformed/garbage payloads return [] rather
        than raising, so a bad poll never crashes the ingest sweep.
        """
        raise NotImplementedError
