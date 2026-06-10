"""reporting.py — reporting digest job.

Reads service_health + itil_status → formats → sends via sk-alert/SKAlert.
Registered as a skscheduler job (daily at 08:00, weekly extended on Monday).
"""

from __future__ import annotations

import logging
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..config import SK_HOME, SKOPS_AGENT, SKOPS_STATE_DIR

logger = logging.getLogger("skops.wiring.reporting")


# ---------------------------------------------------------------------------
# Data collection
# ---------------------------------------------------------------------------

def _get_itil_status() -> dict:
    """Get ITIL dashboard stats via skcapstone ITILManager."""
    try:
        from skcapstone.itil import ITILManager
        mgr = ITILManager(SK_HOME)
        return mgr.get_status()
    except Exception as exc:
        logger.warning("itil_status unavailable: %s", exc)
        return {}


def _get_service_health() -> dict:
    """Get service health snapshot via skcapstone health tools."""
    try:
        from skcapstone.mcp_tools.health_tools import get_service_health
        result = get_service_health()
        if hasattr(result, "text"):
            import json
            return json.loads(result.text)
        return result if isinstance(result, dict) else {}
    except Exception:
        pass
    # Fallback: check heartbeat
    try:
        from skcapstone.heartbeat import HeartbeatManager
        hb = HeartbeatManager(SK_HOME)
        return {"heartbeat": str(hb.get_health())}
    except Exception as exc:
        logger.debug("service_health fallback failed: %s", exc)
    return {}


def _compute_mttr(itil_status: dict) -> Optional[float]:
    """Rough MTTR estimate from resolved incidents (hours)."""
    try:
        incidents = itil_status.get("incidents", {}).get("open_list", [])
        return None  # Full MTTR needs timestamps on resolved records; stub for P1
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Formatters
# ---------------------------------------------------------------------------

def format_daily_digest(
    itil_status: Optional[dict] = None,
    service_health: Optional[dict] = None,
    extended: bool = False,
) -> str:
    """Format a digest message suitable for sk-alert/Telegram.

    Args:
        itil_status: Dict from ITILManager.get_status() or None.
        service_health: Dict from service health check or None.
        extended: If True, include extra trend/SLA summary (weekly mode).

    Returns:
        Formatted string digest.
    """
    if itil_status is None:
        itil_status = _get_itil_status()
    if service_health is None:
        service_health = _get_service_health()

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"*skops {'Weekly' if extended else 'Daily'} Digest* — {now}"]

    # ITIL summary
    inc = itil_status.get("incidents", {})
    prb = itil_status.get("problems", {})
    chg = itil_status.get("changes", {})
    kedb = itil_status.get("kedb", {})

    open_inc = inc.get("open", 0)
    total_inc = inc.get("total", 0)
    active_prb = prb.get("active", 0)
    pending_chg = chg.get("pending", 0)
    kedb_count = kedb.get("total", 0)

    status_emoji = "✅" if open_inc == 0 else ("🔥" if open_inc > 3 else "⚠️")
    lines.append(f"{status_emoji} Incidents: {open_inc} open / {total_inc} total")
    lines.append(f"🔍 Problems: {active_prb} active")
    lines.append(f"📋 Changes: {pending_chg} pending")
    lines.append(f"📚 KEDB: {kedb_count} entries")

    # Open incidents list
    open_list = inc.get("open_list", [])
    if open_list:
        lines.append("\n*Open Incidents:*")
        for i in open_list[:5]:
            sev = i.get("severity", "?").upper()
            title = i.get("title", "")[:50]
            status = i.get("status", "?")
            lines.append(f"  [{sev}] {title} ({status})")
        if len(open_list) > 5:
            lines.append(f"  ...and {len(open_list)-5} more")

    # Service health
    if service_health:
        lines.append("\n*Service Health:*")
        for key, val in list(service_health.items())[:6]:
            if isinstance(val, dict):
                status = val.get("status", val.get("state", "?"))
                lines.append(f"  {key}: {status}")
            else:
                lines.append(f"  {key}: {str(val)[:40]}")

    if extended:
        lines.append("\n*MTTR:* (full calculation in P2)")
        lines.append("*Trend:* (extended analysis in P2)")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------

def _send_skalert(msg: str, level: str = "info") -> bool:
    """Send message via sk-alert bash script."""
    try:
        sk_alert_bin = Path(os.environ.get(
            "SK_ALERT_BIN", os.path.expanduser("~/.skenv/bin/sk-alert")
        ))
        if not sk_alert_bin.exists():
            logger.warning("sk-alert binary not found at %s", sk_alert_bin)
            return False
        result = subprocess.run(
            [str(sk_alert_bin), "-l", level, msg],
            timeout=20, capture_output=True, text=True, check=False,
        )
        return result.returncode == 0
    except Exception as exc:
        logger.error("sk-alert delivery failed: %s", exc)
        return False


def _save_digest_log(digest: str) -> None:
    """Save digest to state dir for record-keeping."""
    log_dir = SKOPS_STATE_DIR / "digests"
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    log_file = log_dir / f"digest-{ts}.md"
    log_file.write_text(digest + "\n")


# ---------------------------------------------------------------------------
# Entrypoints
# ---------------------------------------------------------------------------

def send_daily_digest(agent: str = SKOPS_AGENT, extended: bool = False) -> dict:
    """Compile and send the daily (or weekly) ops digest.

    Args:
        agent: Agent identity (logged).
        extended: If True, send extended weekly digest.

    Returns:
        Dict with keys: digest (str), sent (bool).
    """
    digest = format_daily_digest(extended=extended)
    _save_digest_log(digest)

    sent = _send_skalert(digest, level="info")
    if sent:
        logger.info("Digest sent (%s mode)", "weekly" if extended else "daily")
    else:
        logger.warning("Digest NOT sent via sk-alert (offline?)")

    return {"digest": digest, "sent": sent}


def send_weekly_digest(agent: str = SKOPS_AGENT) -> dict:
    """Send extended weekly digest."""
    return send_daily_digest(agent=agent, extended=True)
