"""itsm/ingest.py — external ITSM tickets → ITIL records + external CIs → CMDB.

The wiring that connects the ITSM/CMDB ports to skops' existing internals. Reuses
~80%: the ITILManager accessor from itil_flow, the AGE-graph merge from cmdb_sync,
and a FlowState-style JSON dedup ledger (mirrors monitoring.IngestState) so
repeated syncs of the same external ticket/CI collapse to ONE internal record.

Flows:
    ITSM:  adapter.parse_tickets(payload) -> [ITSMTicket]
           for each is_actionable (OPEN incident) not already seen:
               mgr.create_incident(**ticket.to_incident_kwargs())  ; mark seen
    CMDB:  adapter.parse_cis(payload) -> [ConfigItem]
           for each not already merged:
               cmdb_sync._merge_node(conn, ci.ci_type, ci.to_node_props()) ; mark
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Iterable, Optional

from ..config import SKOPS_AGENT, SKOPS_STATE_DIR

# Reuse the exact ITILManager accessor itil_flow already uses — no reimplementation.
from ..itil_flow import _get_itil_manager
from .port import ConfigItem, ITSMTicket

logger = logging.getLogger("skops.itsm.ingest")


class IngestState:
    """Persistent dedup ledger — mirrors monitoring.IngestState / FlowState.

    Tracks two namespaces in one file:
      synced_tickets:  ticket.dedup_key -> internal record id
      synced_cis:      ci.dedup_key     -> ci name (proof it was merged)
    """

    def __init__(self, state_dir: Path = SKOPS_STATE_DIR) -> None:
        self._path = Path(state_dir) / "itsm_ingest_state.json"
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._data: dict = self._load()

    def _load(self) -> dict:
        if self._path.exists():
            try:
                data = json.loads(self._path.read_text())
                data.setdefault("synced_tickets", {})
                data.setdefault("synced_cis", {})
                return data
            except Exception:
                pass
        return {"synced_tickets": {}, "synced_cis": {}}

    def save(self) -> None:
        self._path.write_text(json.dumps(self._data, indent=2))

    # — tickets —
    def ticket_synced(self, dedup_key: str) -> bool:
        return dedup_key in self._data["synced_tickets"]

    def mark_ticket(self, dedup_key: str, record_id: str) -> None:
        self._data["synced_tickets"][dedup_key] = record_id
        self.save()

    # — config items —
    def ci_synced(self, dedup_key: str) -> bool:
        return dedup_key in self._data["synced_cis"]

    def mark_ci(self, dedup_key: str, name: str) -> None:
        self._data["synced_cis"][dedup_key] = name
        self.save()


# ---------------------------------------------------------------------------
# ITSM: tickets → internal incidents
# ---------------------------------------------------------------------------

def ingest_tickets(
    tickets: Iterable[ITSMTicket],
    agent: str = SKOPS_AGENT,
    state: Optional[IngestState] = None,
) -> dict:
    """Turn actionable external tickets (OPEN incidents) into ITIL incidents (deduped).

    Returns summary: created (ids), deduped, skipped_not_actionable, errors.
    """
    if state is None:
        state = IngestState()

    tickets = list(tickets)
    summary: dict = {
        "created": [],
        "deduped": 0,
        "skipped_not_actionable": 0,
        "errors": [],
    }

    actionable = [t for t in tickets if t.is_actionable]
    summary["skipped_not_actionable"] = len(tickets) - len(actionable)
    if not actionable:
        return summary

    try:
        mgr = _get_itil_manager()
    except RuntimeError as exc:
        logger.error("itsm ingest: cannot get ITILManager: %s", exc)
        return {**summary, "error": str(exc)}

    for tk in actionable:
        if state.ticket_synced(tk.dedup_key):
            summary["deduped"] += 1
            logger.debug("deduped %s (already synced)", tk.dedup_key)
            continue
        try:
            inc = mgr.create_incident(
                managed_by=agent,
                created_by="skops.itsm.ingest",
                **tk.to_incident_kwargs(),
            )
            inc_id = getattr(inc, "id", str(inc))
            state.mark_ticket(tk.dedup_key, inc_id)
            summary["created"].append(inc_id)
            logger.info("itsm incident %s from %s", inc_id, tk.dedup_key)
        except Exception as exc:
            # Do NOT mark synced on failure — allow a later retry to succeed.
            logger.error("failed to create incident for %s: %s", tk.dedup_key, exc)
            summary["errors"].append(f"{tk.dedup_key}: {exc}")

    return summary


# ---------------------------------------------------------------------------
# CMDB: external config items → internal AGE graph
# ---------------------------------------------------------------------------

def ingest_config_items(
    cis: Iterable[ConfigItem],
    state: Optional[IngestState] = None,
    dsn: Optional[str] = None,
) -> dict:
    """Merge external ConfigItems into the internal AGE-graph CMDB (deduped).

    Reuses cmdb_sync._merge_node / _get_conn — does NOT duplicate graph logic.
    Returns summary: merged (names), deduped, errors.
    """
    if state is None:
        state = IngestState()

    cis = list(cis)
    summary: dict = {"merged": [], "deduped": 0, "errors": []}

    pending = [c for c in cis if not state.ci_synced(c.dedup_key)]
    summary["deduped"] = len(cis) - len(pending)
    if not pending:
        return summary

    # Import lazily so a missing psycopg2 / DB only affects CMDB ingest, not ITSM.
    from .. import cmdb_sync
    from ..config import PG_DSN

    try:
        conn = cmdb_sync._get_conn(dsn or PG_DSN)
    except RuntimeError as exc:
        logger.error("cmdb ingest: DB unavailable: %s", exc)
        return {**summary, "error": str(exc)}

    try:
        with conn:
            for ci in pending:
                try:
                    cmdb_sync._merge_node(conn, ci.ci_type, ci.to_node_props())
                    state.mark_ci(ci.dedup_key, ci.name)
                    summary["merged"].append(ci.name)
                except Exception as exc:
                    logger.error("failed to merge CI %s: %s", ci.dedup_key, exc)
                    summary["errors"].append(f"{ci.dedup_key}: {exc}")
            conn.commit()
    except Exception as exc:
        logger.error("cmdb ingest error: %s", exc)
        summary["errors"].append(str(exc))
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass

    return summary


# ---------------------------------------------------------------------------
# Convenience: parse + ingest in one call (used by the CLI)
# ---------------------------------------------------------------------------

def ingest_itsm_payload(vendor: str, payload, agent: str = SKOPS_AGENT,
                        state: Optional[IngestState] = None) -> dict:
    """Parse a raw ITSM payload with the named adapter, then ingest its tickets."""
    from . import get_adapter
    adapter = get_adapter(vendor)
    if adapter is None:
        return {"error": f"unknown ITSM vendor: {vendor}"}
    tickets = adapter.parse_tickets(payload)
    summary = ingest_tickets(tickets, agent=agent, state=state)
    summary["parsed"] = len(tickets)
    return summary


def ingest_cmdb_payload(vendor: str, payload, state: Optional[IngestState] = None,
                        dsn: Optional[str] = None) -> dict:
    """Parse a raw CMDB payload with the named adapter, then ingest its CIs."""
    from . import get_cmdb_adapter
    adapter = get_cmdb_adapter(vendor)
    if adapter is None:
        return {"error": f"unknown CMDB vendor: {vendor}"}
    cis = adapter.parse_cis(payload)
    summary = ingest_config_items(cis, state=state, dsn=dsn)
    summary["parsed"] = len(cis)
    return summary
