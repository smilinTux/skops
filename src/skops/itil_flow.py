"""itil_flow.py — ITIL state-machine orchestrator daemon.

Watches the ITIL coord store (~/.skcapstone/coordination/itil/) and fires
automatic lifecycle transitions:

    alert        → itil_incident_create
    recurring    → itil_problem_create   (N>=2 incidents, same CI/title-cluster)
    problem      → itil_change_propose   (root_cause set)
    change(PIR)  → CMDB CI update        (change closed/verified)
    stale        → auto-close            (incidents open > STALE_INCIDENT_TTL_H)

Design rule: NEVER reimplements ITIL logic — calls skcapstone itil.py directly.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from .config import (
    ITIL_DIR,
    RECURRING_THRESHOLD,
    SK_HOME,
    SKOPS_AGENT,
    SKOPS_STATE_DIR,
    STALE_INCIDENT_TTL_H,
)

logger = logging.getLogger("skops.itil_flow")


# ---------------------------------------------------------------------------
# Helpers — thin wrappers around skcapstone itil.ITILManager
# ---------------------------------------------------------------------------

def _get_itil_manager():
    """Return a live skcapstone ITILManager."""
    try:
        from skcapstone.itil import ITILManager
        return ITILManager(SK_HOME)
    except ImportError as exc:
        raise RuntimeError(
            "skcapstone not installed — run: pip install -e ~/.skenv/skcapstone"
        ) from exc


def _ci_key(title: str) -> str:
    """Normalise an incident title to a CI-cluster key."""
    t = title.lower().strip()
    # Strip prefix like "inc-xxx" or severity tags
    t = re.sub(r"\binc-[0-9a-f]+\b", "", t)
    t = re.sub(r"\bsev\d\b", "", t)
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:80]


def _parse_dt(iso: Optional[str]) -> Optional[datetime]:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso)
    except ValueError:
        return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# State persistence (simple JSON on disk)
# ---------------------------------------------------------------------------

class FlowState:
    """Persistent flow-orchestrator state (what we've already acted on)."""

    def __init__(self, state_dir: Path = SKOPS_STATE_DIR) -> None:
        self._path = Path(state_dir) / "flow_state.json"
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._data: dict = self._load()

    def _load(self) -> dict:
        if self._path.exists():
            try:
                return json.loads(self._path.read_text())
            except Exception:
                pass
        return {
            "promoted_to_problem": [],   # incident IDs already promoted
            "promoted_to_change": [],    # problem IDs already promoted
            "ci_updated_changes": [],    # change IDs whose CI update ran
            "closed_stale": [],          # incident IDs auto-closed
        }

    def save(self) -> None:
        self._path.write_text(json.dumps(self._data, indent=2))

    def already_promoted_incident(self, inc_id: str) -> bool:
        return inc_id in self._data["promoted_to_problem"]

    def mark_incident_promoted(self, inc_id: str) -> None:
        if inc_id not in self._data["promoted_to_problem"]:
            self._data["promoted_to_problem"].append(inc_id)
        self.save()

    def already_promoted_problem(self, prb_id: str) -> bool:
        return prb_id in self._data["promoted_to_change"]

    def mark_problem_promoted(self, prb_id: str) -> None:
        if prb_id not in self._data["promoted_to_change"]:
            self._data["promoted_to_change"].append(prb_id)
        self.save()

    def already_ci_updated(self, chg_id: str) -> bool:
        return chg_id in self._data["ci_updated_changes"]

    def mark_ci_updated(self, chg_id: str) -> None:
        if chg_id not in self._data["ci_updated_changes"]:
            self._data["ci_updated_changes"].append(chg_id)
        self.save()

    def already_closed_stale(self, inc_id: str) -> bool:
        return inc_id in self._data["closed_stale"]

    def mark_stale_closed(self, inc_id: str) -> None:
        if inc_id not in self._data["closed_stale"]:
            self._data["closed_stale"].append(inc_id)
        self.save()


# ---------------------------------------------------------------------------
# Transition handlers
# ---------------------------------------------------------------------------

def _transition_recurring_to_problem(mgr, state: FlowState, agent: str) -> list[str]:
    """Group open incidents by CI-key; promote clusters with N>=RECURRING_THRESHOLD."""
    from skcapstone.itil import IncidentStatus

    incidents = mgr.list_incidents()
    open_statuses = {
        IncidentStatus.DETECTED,
        IncidentStatus.ACKNOWLEDGED,
        IncidentStatus.INVESTIGATING,
        IncidentStatus.ESCALATED,
    }
    open_incs = [
        i for i in incidents
        if i.status in open_statuses and not i.related_problem_id
    ]

    clusters: dict[str, list] = defaultdict(list)
    for inc in open_incs:
        clusters[_ci_key(inc.title)].append(inc)

    promoted = []
    for ci_key, group in clusters.items():
        if len(group) < RECURRING_THRESHOLD:
            continue
        # Filter out incidents already promoted
        unpromoted = [i for i in group if not state.already_promoted_incident(i.id)]
        if not unpromoted:
            continue

        # Create the problem
        affected = list({svc for i in group for svc in i.affected_services})
        inc_ids = [i.id for i in group]
        try:
            prb = mgr.create_problem(
                title=f"Recurring: {group[0].title}",
                managed_by=agent,
                created_by="skops.itil_flow",
                related_incident_ids=inc_ids,
            )
            logger.info("PROMOTED %d incidents → problem %s  (ci_key=%r)", len(group), prb.id, ci_key)

            # Link incidents back to problem
            for inc in group:
                try:
                    mgr.update_incident(
                        inc.id,
                        agent=agent,
                        note=f"Promoted to problem {prb.id} (recurring, N={len(group)})",
                        related_problem_id=prb.id,
                    )
                    state.mark_incident_promoted(inc.id)
                except Exception as link_err:
                    logger.warning("Failed to link incident %s to problem: %s", inc.id, link_err)

            promoted.append(prb.id)
        except Exception as exc:
            logger.error("Failed to create problem for ci_key=%r: %s", ci_key, exc)

    return promoted


def _transition_problem_to_change(mgr, state: FlowState, agent: str) -> list[str]:
    """Problems with root_cause set get a change proposed."""
    from skcapstone.itil import ProblemStatus

    problems = mgr.list_problems()
    promoted = []
    for prb in problems:
        if prb.status == ProblemStatus.RESOLVED:
            continue
        if not prb.root_cause:
            continue
        if state.already_promoted_problem(prb.id):
            continue
        if prb.related_change_id:
            state.mark_problem_promoted(prb.id)
            continue

        try:
            chg = mgr.create_change(
                title=f"Fix: {prb.title}",
                change_type="standard",
                risk="medium",
                managed_by=agent,
                created_by="skops.itil_flow",
                related_problem_id=prb.id,
                rollback_plan="Revert to previous known-good state.",
                test_plan="Verify symptom absent post-implementation; run doctor.py health checks.",
            )
            logger.info("PROPOSED change %s for problem %s", chg.id, prb.id)
            state.mark_problem_promoted(prb.id)
            promoted.append(chg.id)
        except Exception as exc:
            logger.error("Failed to create change for problem %s: %s", prb.id, exc)

    return promoted


def _transition_change_to_cmdb(mgr, state: FlowState, agent: str) -> list[str]:
    """Changes that are verified/closed trigger a CMDB CI update via cmdb_sync."""
    from skcapstone.itil import ChangeStatus

    changes = mgr.list_changes()
    updated = []
    terminal = {ChangeStatus.VERIFIED, ChangeStatus.CLOSED}
    for chg in changes:
        if chg.status not in terminal:
            continue
        if state.already_ci_updated(chg.id):
            continue
        try:
            from .cmdb_sync import update_change_ci
            update_change_ci(chg)
            logger.info("CMDB CI update triggered for change %s", chg.id)
        except Exception as exc:
            logger.warning("CMDB CI update failed for change %s: %s (non-fatal)", chg.id, exc)
        # Mark done regardless — don't retry endlessly if CMDB is down
        state.mark_ci_updated(chg.id)
        updated.append(chg.id)

    return updated


def _auto_close_stale_incidents(mgr, state: FlowState, agent: str) -> list[str]:
    """Auto-close incidents that are resolved and have been open > STALE_INCIDENT_TTL_H hours."""
    from skcapstone.itil import IncidentStatus

    incidents = mgr.list_incidents()
    cutoff = _now() - timedelta(hours=STALE_INCIDENT_TTL_H)
    closed = []

    for inc in incidents:
        if inc.status == IncidentStatus.CLOSED:
            continue
        if state.already_closed_stale(inc.id):
            continue

        detected_dt = _parse_dt(inc.detected_at)
        if detected_dt is None:
            continue

        # Only auto-close resolved incidents past TTL; or detected-with-no-ack past 2x TTL
        should_close = False
        if inc.status == IncidentStatus.RESOLVED and detected_dt < cutoff:
            should_close = True
        elif inc.status == IncidentStatus.DETECTED and detected_dt < (cutoff - timedelta(hours=STALE_INCIDENT_TTL_H)):
            should_close = True

        if not should_close:
            continue

        try:
            # Resolve first if not already resolved
            if inc.status != IncidentStatus.RESOLVED:
                mgr.update_incident(
                    inc.id,
                    agent=agent,
                    new_status="resolved",
                    note="Auto-resolved by skops.itil_flow (stale, no updates)",
                    resolution_summary="Auto-closed: no activity within TTL window.",
                )
            mgr.update_incident(
                inc.id,
                agent=agent,
                new_status="closed",
                note=f"Auto-closed by skops.itil_flow (stale > {STALE_INCIDENT_TTL_H}h)",
            )
            logger.info("AUTO-CLOSED stale incident %s (%s)", inc.id, inc.title)
            state.mark_stale_closed(inc.id)
            closed.append(inc.id)
        except Exception as exc:
            logger.error("Failed to auto-close incident %s: %s", inc.id, exc)

    return closed


# ---------------------------------------------------------------------------
# Main orchestration tick
# ---------------------------------------------------------------------------

def run_tick(agent: str = SKOPS_AGENT, state: Optional[FlowState] = None) -> dict:
    """Run one orchestration tick. Returns a summary dict.

    Args:
        agent: Agent identity to use when writing ITIL records.
        state: Persistent FlowState (created fresh if None).

    Returns:
        Dict with keys: promoted_problems, proposed_changes, cmdb_updates, stale_closed.
    """
    if state is None:
        state = FlowState()

    try:
        mgr = _get_itil_manager()
    except RuntimeError as exc:
        logger.error("Cannot get ITILManager: %s", exc)
        return {"error": str(exc)}

    summary: dict = {
        "promoted_problems": [],
        "proposed_changes": [],
        "cmdb_updates": [],
        "stale_closed": [],
        "errors": [],
    }

    try:
        summary["promoted_problems"] = _transition_recurring_to_problem(mgr, state, agent)
    except Exception as exc:
        logger.error("recurring→problem transition error: %s", exc)
        summary["errors"].append(f"recurring→problem: {exc}")

    try:
        summary["proposed_changes"] = _transition_problem_to_change(mgr, state, agent)
    except Exception as exc:
        logger.error("problem→change transition error: %s", exc)
        summary["errors"].append(f"problem→change: {exc}")

    try:
        summary["cmdb_updates"] = _transition_change_to_cmdb(mgr, state, agent)
    except Exception as exc:
        logger.error("change→CMDB transition error: %s", exc)
        summary["errors"].append(f"change→CMDB: {exc}")

    try:
        summary["stale_closed"] = _auto_close_stale_incidents(mgr, state, agent)
    except Exception as exc:
        logger.error("stale-close error: %s", exc)
        summary["errors"].append(f"stale-close: {exc}")

    return summary


# ---------------------------------------------------------------------------
# Daemon loop
# ---------------------------------------------------------------------------

def run_daemon(interval_seconds: int = 300, agent: str = SKOPS_AGENT) -> None:
    """Run the orchestrator as a long-lived daemon.

    Args:
        interval_seconds: Poll interval (default 5m).
        agent: Agent identity.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [skops.itil_flow] %(levelname)s %(message)s",
    )
    logger.info("itil_flow daemon starting (interval=%ds, agent=%s)", interval_seconds, agent)
    state = FlowState()

    while True:
        try:
            summary = run_tick(agent=agent, state=state)
            total_actions = sum(
                len(v) for k, v in summary.items() if k != "errors" and isinstance(v, list)
            )
            if total_actions or summary.get("errors"):
                logger.info("Tick summary: %s", json.dumps(summary))
            else:
                logger.debug("Tick: no actions")
        except KeyboardInterrupt:
            logger.info("itil_flow daemon stopped.")
            sys.exit(0)
        except Exception as exc:
            logger.error("Tick error: %s", exc)

        time.sleep(interval_seconds)
