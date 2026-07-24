"""monitoring/ingest.py — CRIT monitoring events → ITIL incidents (itsm-port).

The wiring that connects the monitoring port to skops' existing incident flow.
Reuses ~80%: the ITILManager getter from itil_flow and a FlowState-style JSON
dedup ledger so repeated down-signals for the same check collapse to ONE
incident (no duplicate spam).

Flow:  adapter.parse(payload) -> [MonitoringEvent] -> ingest_events()
       for each is_actionable (CRIT) event not already seen:
           mgr.create_incident(**event.to_incident_kwargs())
           mark event.dedup_key seen
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Iterable, Optional

from ..config import SKOPS_AGENT, SKOPS_STATE_DIR

# Reuse the exact ITILManager accessor itil_flow already uses — no reimplementation.
from ..itil_flow import _get_itil_manager
from .port import MonitoringEvent

logger = logging.getLogger("skops.monitoring.ingest")


class IngestState:
    """Persistent dedup ledger — mirrors itil_flow.FlowState's JSON-on-disk pattern."""

    def __init__(self, state_dir: Path = SKOPS_STATE_DIR) -> None:
        self._path = Path(state_dir) / "monitoring_ingest_state.json"
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._data: dict = self._load()

    def _load(self) -> dict:
        if self._path.exists():
            try:
                return json.loads(self._path.read_text())
            except Exception:
                pass
        return {"open_incidents": {}}  # dedup_key -> incident_id

    def save(self) -> None:
        self._path.write_text(json.dumps(self._data, indent=2))

    def already_open(self, dedup_key: str) -> bool:
        return dedup_key in self._data["open_incidents"]

    def mark_open(self, dedup_key: str, incident_id: str) -> None:
        self._data["open_incidents"][dedup_key] = incident_id
        self.save()

    def clear(self, dedup_key: str) -> None:
        """Forget a dedup key (e.g. once its incident is resolved/recovered)."""
        if dedup_key in self._data["open_incidents"]:
            del self._data["open_incidents"][dedup_key]
            self.save()


def ingest_events(
    events: Iterable[MonitoringEvent],
    agent: str = SKOPS_AGENT,
    state: Optional[IngestState] = None,
) -> dict:
    """Turn CRIT monitoring events into ITIL incidents (deduped).

    Args:
        events:  Normalized events from any adapter.
        agent:   Agent identity for created records.
        state:   Dedup ledger (created fresh if None).

    Returns:
        Summary: created (incident ids), deduped, skipped_not_actionable, errors.
    """
    if state is None:
        state = IngestState()

    events = list(events)
    summary: dict = {
        "created": [],
        "deduped": 0,
        "skipped_not_actionable": 0,
        "errors": [],
    }

    actionable = [e for e in events if e.is_actionable]
    summary["skipped_not_actionable"] = len(events) - len(actionable)
    if not actionable:
        return summary

    try:
        mgr = _get_itil_manager()
    except RuntimeError as exc:
        logger.error("ingest: cannot get ITILManager: %s", exc)
        return {**summary, "error": str(exc)}

    for ev in actionable:
        if state.already_open(ev.dedup_key):
            summary["deduped"] += 1
            logger.debug("deduped %s (already open)", ev.dedup_key)
            continue
        try:
            inc = mgr.create_incident(
                managed_by=agent,
                created_by="skops.monitoring.ingest",
                **ev.to_incident_kwargs(),
            )
            inc_id = getattr(inc, "id", str(inc))
            state.mark_open(ev.dedup_key, inc_id)
            summary["created"].append(inc_id)
            logger.info("monitoring incident %s from %s", inc_id, ev.dedup_key)
        except Exception as exc:
            # Do NOT mark deduped on failure — allow a later retry to succeed.
            logger.error("failed to create incident for %s: %s", ev.dedup_key, exc)
            summary["errors"].append(f"{ev.dedup_key}: {exc}")

    return summary


# Convenience: parse + ingest in one call, used by the CLI.
_ADAPTERS = {
    "gatus": "skops.monitoring.gatus.GatusAdapter",
    "healthchecks": "skops.monitoring.healthchecks.HealthchecksAdapter",
    "icinga": "skops.monitoring.icinga.IcingaAdapter",
}


def ingest_payload(source: str, payload, agent: str = SKOPS_AGENT,
                   state: Optional[IngestState] = None) -> dict:
    """Parse a raw payload with the named adapter, then ingest its events."""
    from . import get_adapter
    adapter = get_adapter(source)
    if adapter is None:
        return {"error": f"unknown monitoring source: {source}"}
    events = adapter.parse(payload)
    summary = ingest_events(events, agent=agent, state=state)
    summary["parsed"] = len(events)
    return summary
