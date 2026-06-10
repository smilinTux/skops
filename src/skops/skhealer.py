"""skhealer.py — auto-remediation dispatcher.

Subscribes to sk-alert *.error/*.critical events (polled from the skalert log),
then dispatches:
  L0 — systemd/monit restart
  L1 — KEDB runbook (itil_kedb_search → hybrid_search_docs in skmem-pg)
  L2 — agent-reasoning stub (confidence gate → acts)

After each attempt: verify via doctor.py (or a simple health probe).
  success → close incident + log + optionally grow KEDB
  failure → itil_incident_create + escalate via sk-alert
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .config import (
    EMBED_MAX_CHARS,
    EMBED_MODEL,
    EMBED_URL,
    PG_DSN,
    SK_HOME,
    SKOPS_AGENT,
    SKOPS_STATE_DIR,
)

logger = logging.getLogger("skops.skhealer")

# ── Constants ────────────────────────────────────────────────────────────────
SKALERT_LOG = Path(os.environ.get(
    "SKALERT_LOG",
    os.path.expanduser("~/.skcapstone/agents/lumina/logs/skalert.log"),
))
HEAL_LOG = SKOPS_STATE_DIR / "heal.log"

# Confidence gate for L2 agent action (0.0–1.0)
L2_CONFIDENCE_THRESHOLD = float(os.environ.get("SKOPS_L2_CONFIDENCE", "0.75"))

# Map of service name patterns → systemd unit names (L0 restart map)
_SERVICE_UNIT_MAP: dict[str, str] = {
    "skcapstone": "skcapstone-mcp.service",
    "skchat": "skchat.service",
    "skmemory": "skmemory.service",
    "skwhisper": "skwhisper@lumina.service",
    "hermes": "hermes.service",
    "syncthing": "syncthing@lumina.service",
}


# ---------------------------------------------------------------------------
# Alert event dataclass
# ---------------------------------------------------------------------------

@dataclass
class AlertEvent:
    """Parsed sk-alert log line."""
    timestamp: str
    level: str           # info / warn / crit
    message: str
    service: str = ""    # extracted CI/service name
    raw_line: str = ""

    @property
    def is_actionable(self) -> bool:
        return self.level in ("crit", "warn", "critical", "warning")


def _parse_skalert_line(line: str) -> Optional[AlertEvent]:
    """Parse a skalert.log line into an AlertEvent.

    Format: "2026-06-10 12:34:56 sent level=crit key=none :: skchat daemon down"
    """
    line = line.strip()
    if not line:
        return None
    # Match: "YYYY-MM-DD HH:MM:SS sent level=<level> key=... :: <message>"
    m = re.match(
        r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+sent\s+level=(\S+)\s+.*?::\s+(.*)",
        line,
    )
    if not m:
        return None
    ts, level, msg = m.group(1), m.group(2), m.group(3).strip()
    # Extract service from message (first word that matches a known service)
    service = ""
    for svc_key in _SERVICE_UNIT_MAP:
        if svc_key.lower() in msg.lower():
            service = svc_key
            break
    return AlertEvent(timestamp=ts, level=level, message=msg, service=service, raw_line=line)


# ---------------------------------------------------------------------------
# L0 — systemd restart
# ---------------------------------------------------------------------------

def l0_restart(service: str, dry_run: bool = False) -> bool:
    """Attempt a systemd unit restart (L0 remediation).

    Args:
        service: Service key (e.g. "skchat") or full unit name.
        dry_run: If True, log intent but do not actually restart.

    Returns:
        True if restart command succeeded (exit code 0).
    """
    unit = _SERVICE_UNIT_MAP.get(service, service)
    if not unit.endswith(".service") and not unit.endswith(".socket"):
        unit = f"{unit}.service"

    cmd = ["systemctl", "--user", "restart", unit]
    logger.info("L0 restart: %s (unit=%s)", service, unit)
    if dry_run:
        logger.info("L0 dry-run: would run %s", " ".join(cmd))
        return True
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode == 0:
            logger.info("L0 restart succeeded: %s", unit)
            return True
        logger.warning("L0 restart failed (rc=%d): %s", result.returncode, result.stderr.strip())
        return False
    except subprocess.TimeoutExpired:
        logger.error("L0 restart timed out: %s", unit)
        return False
    except FileNotFoundError:
        logger.error("systemctl not found — L0 restart unavailable")
        return False


# ---------------------------------------------------------------------------
# L1 — KEDB runbook lookup
# ---------------------------------------------------------------------------

def _embed_query(text: str) -> Optional[list[float]]:
    """Embed a query string using the mxbai-embed-large Ollama endpoint."""
    try:
        import urllib.request
        payload = json.dumps({"model": EMBED_MODEL, "input": text[:EMBED_MAX_CHARS]}).encode()
        req = urllib.request.Request(
            EMBED_URL, data=payload,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        return data.get("embeddings", [None])[0]
    except Exception as exc:
        logger.warning("embed_query failed: %s", exc)
        return None


def l1_runbook_lookup(symptom: str, top_k: int = 3) -> list[dict]:
    """Look up KEDB runbook entries matching the symptom.

    First tries skcapstone itil_kedb_search, then falls back to
    hybrid_search_docs in skmem-pg (source=runbook).

    Args:
        symptom: Alert message / incident description.
        top_k: Number of runbook candidates to return.

    Returns:
        List of dicts with keys: id, title, workaround, source, score.
    """
    results: list[dict] = []

    # --- Try skcapstone KEDB first ---
    try:
        from skcapstone.itil import ITILManager
        mgr = ITILManager(SK_HOME)
        kedb_entries = mgr.list_kedb()
        symptom_lower = symptom.lower()
        for ke in kedb_entries:
            score = 0.0
            for sym in ke.symptoms:
                if any(tok in symptom_lower for tok in sym.lower().split()):
                    score += 1.0
            if score > 0:
                results.append({
                    "id": ke.id,
                    "title": ke.title,
                    "workaround": ke.workaround,
                    "source": "kedb",
                    "score": score,
                })
        results.sort(key=lambda x: x["score"], reverse=True)
        if results:
            logger.info("L1 KEDB: %d hits for symptom=%r", len(results), symptom[:60])
    except Exception as exc:
        logger.warning("KEDB lookup failed: %s", exc)

    # --- Fall back / augment with skmem-pg hybrid_search_docs ---
    if len(results) < top_k:
        try:
            vec = _embed_query(symptom)
            if vec:
                import psycopg2
                conn = psycopg2.connect(PG_DSN)
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT id, title, content, source, score "
                            "FROM hybrid_search_docs(%s, %s::vector(1024), %s, NULL, NULL, 2.0) "
                            "WHERE source = 'runbook' LIMIT %s",
                            (symptom[:EMBED_MAX_CHARS], vec, top_k, top_k),
                        )
                        for row in cur.fetchall():
                            doc_id, title, content, source, score = row
                            results.append({
                                "id": str(doc_id),
                                "title": title or "",
                                "workaround": (content or "")[:500],
                                "source": "skmem-pg/runbook",
                                "score": float(score or 0),
                            })
                finally:
                    conn.close()
        except Exception as exc:
            logger.warning("skmem-pg runbook lookup failed: %s", exc)

    return results[:top_k]


# ---------------------------------------------------------------------------
# L2 — agent-reasoning stub
# ---------------------------------------------------------------------------

def l2_agent_reason(symptom: str, runbooks: list[dict]) -> tuple[float, str]:
    """Agent-reasoning stub: returns (confidence, action_description).

    In P1 this is a heuristic stub.  Full LLM reasoning comes in P2.
    Returns confidence < L2_CONFIDENCE_THRESHOLD when unsure → falls through to incident.

    Args:
        symptom: Alert message.
        runbooks: Runbook candidates from L1.

    Returns:
        (confidence 0.0–1.0, action_description string)
    """
    if not runbooks:
        return 0.0, "No runbooks found; cannot reason."

    best = runbooks[0]
    # Simple heuristic: score > 2 → high confidence restart candidate
    if best["score"] >= 2.0 and best.get("workaround"):
        workaround = best["workaround"]
        # If workaround mentions restart, we can handle it
        if any(tok in workaround.lower() for tok in ["restart", "systemctl", "systemd"]):
            return 0.85, f"Runbook suggests: {workaround[:200]}"
        return 0.6, f"Runbook found but action unclear: {workaround[:200]}"

    return 0.3, "Low-confidence match; escalating to human."


# ---------------------------------------------------------------------------
# Health verification
# ---------------------------------------------------------------------------

def verify_service(service: str) -> bool:
    """Verify a service is healthy after remediation.

    First tries systemctl is-active, then a simple TCP probe if configured.

    Args:
        service: Service key or unit name.

    Returns:
        True if service appears healthy.
    """
    unit = _SERVICE_UNIT_MAP.get(service, service)
    if not unit.endswith(".service"):
        unit = f"{unit}.service"
    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True, text=True, timeout=10,
        )
        is_active = result.stdout.strip() == "active"
        logger.info("verify_service %s → %s", unit, "OK" if is_active else "FAIL")
        return is_active
    except Exception as exc:
        logger.warning("verify_service error for %s: %s", service, exc)
        return False


# ---------------------------------------------------------------------------
# Escalation
# ---------------------------------------------------------------------------

def escalate_to_incident(service: str, symptom: str, agent: str, remediation_log: list[str]) -> str:
    """Create an ITIL incident when all remediation levels fail.

    Args:
        service: Service name.
        symptom: Original alert message.
        agent: Agent identity.
        remediation_log: Steps tried.

    Returns:
        Incident ID of the created record.
    """
    try:
        from skcapstone.itil import ITILManager
        mgr = ITILManager(SK_HOME)
        impact = "Auto-heal failed. Escalating to human operator.\n" + "\n".join(remediation_log)
        inc = mgr.create_incident(
            title=symptom[:100],
            severity="sev2",
            source="daemon_error",
            affected_services=[service] if service else [],
            impact=impact,
            managed_by=agent,
            created_by="skops.skhealer",
            tags=["auto-heal-failed", "skops"],
        )
        logger.warning("ESCALATED: incident %s created for service=%s", inc.id, service)

        # sk-alert
        _sk_alert(f"skops heal FAILED: {symptom[:80]} | inc={inc.id}", level="crit")
        return inc.id
    except Exception as exc:
        logger.error("escalate_to_incident failed: %s", exc)
        return "unknown"


def _sk_alert(msg: str, level: str = "warn") -> None:
    """Send a Telegram alert via sk-alert bash script."""
    try:
        sk_alert_bin = Path(os.environ.get("SK_ALERT_BIN", os.path.expanduser("~/.skenv/bin/sk-alert")))
        if sk_alert_bin.exists():
            subprocess.run(
                [str(sk_alert_bin), "-l", level, msg],
                timeout=15, check=False, capture_output=True,
            )
    except Exception as exc:
        logger.warning("sk-alert failed: %s", exc)


# ---------------------------------------------------------------------------
# Heal log
# ---------------------------------------------------------------------------

def _append_heal_log(event: str) -> None:
    HEAL_LOG.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).isoformat()
    try:
        with HEAL_LOG.open("a") as fh:
            fh.write(f"{ts} {event}\n")
    except Exception:
        pass


def _grow_kedb(service: str, symptom: str, workaround: str, agent: str) -> None:
    """Add a new KEDB entry if this was a novel fix."""
    try:
        from skcapstone.itil import ITILManager
        mgr = ITILManager(SK_HOME)
        existing = mgr.list_kedb()
        # Avoid duplicates by symptom key
        sym_key = symptom.lower()[:80]
        for ke in existing:
            for s in ke.symptoms:
                if s.lower()[:80] == sym_key:
                    return  # already in KEDB
        ke = mgr.create_kedb_entry(
            title=f"Auto-fix: {symptom[:80]}",
            symptoms=[symptom[:200]],
            workaround=workaround,
            managed_by=agent,
        )
        logger.info("KEDB grown: %s", ke.id)
    except Exception as exc:
        logger.warning("grow_kedb failed: %s", exc)


# ---------------------------------------------------------------------------
# Main heal flow
# ---------------------------------------------------------------------------

def heal(alert: AlertEvent, agent: str = SKOPS_AGENT, dry_run: bool = False) -> dict:
    """Run the full heal dispatch for one alert event.

    Args:
        alert: Parsed AlertEvent.
        agent: Agent identity.
        dry_run: If True, do not actually restart services or create records.

    Returns:
        Dict with keys: level_used, success, incident_id, log.
    """
    symptom = alert.message
    service = alert.service
    log: list[str] = [f"Alert: {symptom}"]
    result = {"level_used": None, "success": False, "incident_id": None, "log": log}

    # L0 — restart if we know the service
    if service and service in _SERVICE_UNIT_MAP:
        log.append(f"L0: attempting restart of {service}")
        ok = l0_restart(service, dry_run=dry_run)
        if ok:
            time.sleep(3)  # Brief settle time
            if verify_service(service):
                result.update({"level_used": "L0", "success": True})
                log.append("L0: restart succeeded, service verified healthy")
                _append_heal_log(f"L0 OK service={service} symptom={symptom[:80]}")
                if not dry_run:
                    _grow_kedb(service, symptom, f"systemctl --user restart {_SERVICE_UNIT_MAP[service]}", agent)
                return result
            else:
                log.append("L0: restart ran but service still unhealthy")
        else:
            log.append("L0: restart command failed")

    # L1 — KEDB runbook lookup
    log.append("L1: looking up KEDB runbook")
    runbooks = l1_runbook_lookup(symptom)
    if runbooks:
        best = runbooks[0]
        log.append(f"L1: found runbook '{best['title']}' (score={best['score']:.1f})")

        # L2 — agent reasoning (confidence gate)
        confidence, action = l2_agent_reason(symptom, runbooks)
        log.append(f"L2: confidence={confidence:.2f} action={action[:100]}")

        if confidence >= L2_CONFIDENCE_THRESHOLD:
            # Execute if it's a restart action
            if service and "restart" in action.lower():
                ok = l0_restart(service, dry_run=dry_run)
                if ok and verify_service(service):
                    result.update({"level_used": "L2", "success": True})
                    log.append("L2: action succeeded")
                    _append_heal_log(f"L2 OK service={service} confidence={confidence:.2f}")
                    return result
            log.append(f"L2: action not auto-executable: {action[:100]}")
        else:
            log.append(f"L2: confidence {confidence:.2f} < threshold {L2_CONFIDENCE_THRESHOLD:.2f} — escalating")
    else:
        log.append("L1: no runbooks found")

    # All levels exhausted — escalate
    if not dry_run:
        inc_id = escalate_to_incident(service, symptom, agent, log)
        result["incident_id"] = inc_id
    result["log"] = log
    _append_heal_log(f"ESCALATED service={service} symptom={symptom[:80]}")
    return result


# ---------------------------------------------------------------------------
# Alert log poller
# ---------------------------------------------------------------------------

def poll_skalert_log(since_line: int = 0) -> tuple[list[AlertEvent], int]:
    """Poll the skalert.log for new actionable events.

    Args:
        since_line: Line number to start reading from (state tracking).

    Returns:
        (list of AlertEvents, new_since_line)
    """
    if not SKALERT_LOG.exists():
        return [], since_line

    events: list[AlertEvent] = []
    try:
        lines = SKALERT_LOG.read_text(errors="replace").splitlines()
    except Exception:
        return [], since_line

    for line in lines[since_line:]:
        ev = _parse_skalert_line(line)
        if ev and ev.is_actionable:
            events.append(ev)

    return events, len(lines)


# ---------------------------------------------------------------------------
# Daemon
# ---------------------------------------------------------------------------

def run_heal_daemon(interval_seconds: int = 60, agent: str = SKOPS_AGENT) -> None:
    """Poll skalert.log and heal actionable events."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [skops.skhealer] %(levelname)s %(message)s",
    )
    logger.info("skhealer daemon starting (interval=%ds, agent=%s)", interval_seconds, agent)
    seen_lines = 0
    while True:
        try:
            events, seen_lines = poll_skalert_log(seen_lines)
            for ev in events:
                logger.info("Healing alert: level=%s service=%s msg=%r", ev.level, ev.service, ev.message[:80])
                result = heal(ev, agent=agent)
                logger.info("Heal result: %s", {k: v for k, v in result.items() if k != "log"})
        except KeyboardInterrupt:
            logger.info("skhealer stopped.")
            break
        except Exception as exc:
            logger.error("heal daemon error: %s", exc)
        time.sleep(interval_seconds)
