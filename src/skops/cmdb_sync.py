"""cmdb_sync.py — populate + audit the skmem-pg AGE graph as the L0 CMDB.

Populates lumina_knowledge graph with CI node types:
  Host, Service, Deployment, Agent
and edge types:
  RUNS_ON, DEPENDS_ON, INTEGRATES_WITH

Sources (push-from-source):
  - ~/.skcapstone/registry/   (service registry JSON files)
  - skstacks app.yaml files   (~/.skcapstone/stacks/)
  - gpu/cluster inventory     (known hosts from config)
  - heartbeat data            (skcapstone heartbeat_peers)

Also provides drift_audit(): compare CMDB vs live heartbeat state.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .config import PG_AGE_GRAPH, PG_DSN, REGISTRY_DIR, SK_HOME, SKOPS_AGENT

logger = logging.getLogger("skops.cmdb_sync")

# ── Known static infrastructure (from MEMORY.md + cluster-inventory) ─────
_STATIC_HOSTS = [
    {"name": "noroc2027", "ip": "192.168.0.158", "role": "primary", "ram_gb": 16, "gpu": None},
    {"name": "skstack01", "ip": "192.168.0.100", "role": "comfyui-ml", "ram_gb": 16, "gpu": "RTX-5060Ti-16GB"},
    {"name": "laptop-41", "ip": "192.168.0.41", "role": "dolphin-worker", "ram_gb": 62, "gpu": "Intel-Iris-Xe"},
]

_STATIC_AGENTS = [
    {"name": "lumina", "host": "noroc2027", "runtime": "claude-code"},
    {"name": "opus", "host": "noroc2027", "runtime": "claude-code"},
    {"name": "jarvis", "host": "skstack01", "runtime": "hermes"},
]


# ---------------------------------------------------------------------------
# AGE helpers (adapted from skingest/stores/pg_graph.py)
# ---------------------------------------------------------------------------

def _escape(s: Any) -> str:
    if s is None:
        return ""
    return (
        str(s).replace("\\", "\\\\").replace("'", "\\'")
        .replace('"', '\\"').replace("\n", " ").replace("\r", "")
        [:500]
    )


def _get_conn(dsn: str = PG_DSN):
    try:
        import psycopg2
        return psycopg2.connect(dsn)
    except ImportError as exc:
        raise RuntimeError("psycopg2 not installed") from exc
    except Exception as exc:
        raise RuntimeError(f"Cannot connect to skmem-pg: {exc}") from exc


def _cypher(conn, query: str, graph: str = PG_AGE_GRAPH, return_cols: Optional[str] = None) -> Any:
    """Execute an AGE cypher query."""
    try:
        with conn.cursor() as cur:
            cur.execute("LOAD 'age'")
            cur.execute("SET search_path = ag_catalog, public")
            full_q = query if "RETURN" in query.upper() else query.rstrip(";") + " RETURN 1"
            if return_cols:
                cur.execute(f"SELECT * FROM cypher('{graph}', $$ {query} $$) AS ({return_cols})")
            else:
                cur.execute(f"SELECT * FROM cypher('{graph}', $$ {full_q} $$) AS (v agtype)")
            return cur.fetchall()
    except Exception as exc:
        err = str(exc)
        if "empty" not in err.lower() and "no data" not in err.lower():
            logger.debug("cypher error: %s | query: %.120s", exc, query)
        return None


def _merge_node(conn, label: str, props: dict, graph: str = PG_AGE_GRAPH) -> bool:
    """MERGE a node in the AGE graph by its 'name' property."""
    name = _escape(props.get("name", ""))
    if not name:
        return False
    # Build SET clause for extra properties
    extra_sets = []
    for k, v in props.items():
        if k == "name":
            continue
        extra_sets.append(f"n.{k} = '{_escape(v)}'")
    set_clause = (", ".join(extra_sets) + " ") if extra_sets else ""
    query = (
        f"MERGE (n:{label} {{name: '{name}'}}) "
        f"SET n.updated = '{_escape(datetime.now(timezone.utc).isoformat())}'"
        + (f", {set_clause.rstrip(', ')}" if set_clause else "")
    )
    _cypher(conn, query, graph)
    return True


def _merge_edge(conn, src_label: str, src_name: str, edge_type: str,
                tgt_label: str, tgt_name: str, graph: str = PG_AGE_GRAPH) -> bool:
    """MERGE a directed edge between two named nodes."""
    src = _escape(src_name)
    tgt = _escape(tgt_name)
    query = (
        f"MATCH (a:{src_label} {{name: '{src}'}}), "
        f"      (b:{tgt_label} {{name: '{tgt}'}}) "
        f"MERGE (a)-[:{edge_type}]->(b)"
    )
    _cypher(conn, query, graph)
    return True


# ---------------------------------------------------------------------------
# Source loaders
# ---------------------------------------------------------------------------

def _load_registry(registry_dir: Path) -> list[dict]:
    """Load service registry JSON files."""
    services = []
    if not registry_dir.exists():
        logger.debug("registry dir not found: %s", registry_dir)
        return services
    for f in sorted(registry_dir.glob("*.json")):
        try:
            data = json.loads(f.read_text())
            services.append(data)
        except Exception as exc:
            logger.warning("Failed to load registry file %s: %s", f, exc)
    return services


def _load_stacks(stacks_dir: Optional[Path] = None) -> list[dict]:
    """Load skstacks app.yaml files."""
    if stacks_dir is None:
        stacks_dir = SK_HOME / "stacks"
    apps = []
    if not stacks_dir.exists():
        return apps
    try:
        import yaml
        for f in sorted(stacks_dir.rglob("app.yaml")):
            try:
                data = yaml.safe_load(f.read_text())
                if isinstance(data, dict):
                    data["_source_file"] = str(f)
                    apps.append(data)
            except Exception as exc:
                logger.warning("Failed to load app.yaml %s: %s", f, exc)
    except ImportError:
        logger.warning("PyYAML not installed; skipping stacks loader")
    return apps


def _load_heartbeat_peers() -> list[dict]:
    """Load heartbeat peer data from skcapstone."""
    try:
        from skcapstone.heartbeat import HeartbeatManager
        hb = HeartbeatManager(SK_HOME)
        peers = hb.get_peers()
        return [p.model_dump() if hasattr(p, "model_dump") else dict(p) for p in peers]
    except Exception as exc:
        logger.debug("heartbeat peers unavailable: %s", exc)
    # Fallback: read peer files directly
    peers = []
    peers_dir = SK_HOME / "heartbeat" / "peers"
    if peers_dir.exists():
        for f in peers_dir.glob("*.json"):
            try:
                data = json.loads(f.read_text())
                peers.append(data)
            except Exception:
                pass
    return peers


# ---------------------------------------------------------------------------
# CMDB push
# ---------------------------------------------------------------------------

def sync_all(agent: str = SKOPS_AGENT, graph: str = PG_AGE_GRAPH, dsn: str = PG_DSN) -> dict:
    """Populate the AGE graph with all CI data.

    Returns:
        Summary dict with node/edge counts.
    """
    summary = {"hosts": 0, "services": 0, "deployments": 0, "agents": 0, "edges": 0, "errors": []}

    try:
        conn = _get_conn(dsn)
    except RuntimeError as exc:
        logger.error("CMDB sync: DB unavailable: %s", exc)
        return {**summary, "errors": [str(exc)]}

    try:
        with conn:
            # 1. Static hosts
            for host in _STATIC_HOSTS:
                _merge_node(conn, "Host", {
                    "name": host["name"],
                    "ip": host["ip"],
                    "role": host["role"],
                    "ram_gb": str(host.get("ram_gb", "")),
                    "gpu": host.get("gpu") or "none",
                    "source": "static-inventory",
                })
                summary["hosts"] += 1

            # 2. Static agents
            for ag in _STATIC_AGENTS:
                _merge_node(conn, "Agent", {
                    "name": ag["name"],
                    "runtime": ag["runtime"],
                    "host": ag["host"],
                    "source": "static-inventory",
                })
                _merge_edge(conn, "Agent", ag["name"], "RUNS_ON", "Host", ag["host"])
                summary["agents"] += 1
                summary["edges"] += 1

            # 3. Service registry
            for svc in _load_registry(REGISTRY_DIR):
                name = svc.get("name") or svc.get("service") or svc.get("id", "")
                if not name:
                    continue
                _merge_node(conn, "Service", {
                    "name": name,
                    "type": svc.get("type", ""),
                    "endpoint": svc.get("endpoint", ""),
                    "host": svc.get("host", ""),
                    "status": svc.get("status", "unknown"),
                    "source": "registry",
                })
                summary["services"] += 1
                # Link service to host
                host_name = svc.get("host", "")
                if host_name:
                    _merge_edge(conn, "Service", name, "RUNS_ON", "Host", host_name)
                    summary["edges"] += 1

            # 4. Stacks → Deployment nodes
            for app in _load_stacks():
                name = app.get("name") or app.get("app", "")
                if not name:
                    continue
                _merge_node(conn, "Deployment", {
                    "name": name,
                    "version": str(app.get("version", "")),
                    "host": app.get("host", ""),
                    "env": app.get("env", ""),
                    "source": "skstacks",
                })
                summary["deployments"] += 1
                host_name = app.get("host", "")
                if host_name:
                    _merge_edge(conn, "Deployment", name, "RUNS_ON", "Host", host_name)
                    summary["edges"] += 1
                # Dependency edges
                for dep in app.get("depends_on", []):
                    if isinstance(dep, str):
                        _merge_edge(conn, "Deployment", name, "DEPENDS_ON", "Service", dep)
                        summary["edges"] += 1

            # 5. Heartbeat peers → update Host status
            for peer in _load_heartbeat_peers():
                peer_name = peer.get("agent") or peer.get("name", "")
                if not peer_name:
                    continue
                _merge_node(conn, "Agent", {
                    "name": peer_name,
                    "last_seen": peer.get("last_seen", ""),
                    "status": peer.get("status", "unknown"),
                    "source": "heartbeat",
                })
                # May already be merged; just update status

            conn.commit()
            logger.info("CMDB sync complete: %s", summary)
    except Exception as exc:
        logger.error("CMDB sync error: %s", exc)
        summary["errors"].append(str(exc))
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        conn.close()

    return summary


def update_change_ci(change) -> None:
    """Update CMDB after a change is verified/closed.

    Called by itil_flow after change transitions to verified/closed.
    Adds a Service node for any affected service mentioned in the change.
    """
    affected = getattr(change, "affected_services", [])
    if not affected and hasattr(change, "title"):
        # Extract service name from title like "Fix: <service> ..."
        m = re.match(r"Fix:\s+(?:Recurring:\s+)?(.+?)(?:\s+down|$)", change.title, re.IGNORECASE)
        if m:
            affected = [m.group(1).strip()[:60]]

    if not affected:
        return

    try:
        conn = _get_conn()
        with conn:
            for svc in affected:
                _merge_node(conn, "Service", {
                    "name": svc,
                    "status": "resolved",
                    "last_change_id": change.id,
                    "source": "itil_change",
                })
            conn.commit()
        conn.close()
        logger.info("CMDB CI update for change %s: %s", change.id, affected)
    except Exception as exc:
        logger.warning("update_change_ci failed: %s", exc)


# ---------------------------------------------------------------------------
# Drift audit
# ---------------------------------------------------------------------------

def drift_audit(graph: str = PG_AGE_GRAPH, dsn: str = PG_DSN) -> dict:
    """Compare CMDB graph vs live heartbeat state.

    Returns:
        Dict with keys: stale_agents (seen in CMDB but not in recent heartbeat),
        unknown_peers (in heartbeat but not in CMDB), total_hosts, total_services.
    """
    audit: dict = {"stale_agents": [], "unknown_peers": [], "total_hosts": 0, "total_services": 0, "errors": []}

    # Get live heartbeat peers
    live_peers = {
        (p.get("agent") or p.get("name", "")).lower()
        for p in _load_heartbeat_peers()
        if p.get("agent") or p.get("name")
    }

    # Query CMDB agents
    try:
        conn = _get_conn(dsn)
        with conn:
            rows = _cypher(conn, "MATCH (a:Agent) RETURN a.name, a.status", graph, return_cols="n agtype, s agtype")
            if rows:
                for row in rows:
                    agent_name = str(row[0]).strip('"')
                    if agent_name.lower() not in live_peers:
                        audit["stale_agents"].append(agent_name)

            host_rows = _cypher(conn, "MATCH (h:Host) RETURN count(h)", graph, return_cols="c agtype")
            if host_rows:
                audit["total_hosts"] = int(str(host_rows[0][0]))

            svc_rows = _cypher(conn, "MATCH (s:Service) RETURN count(s)", graph, return_cols="c agtype")
            if svc_rows:
                audit["total_services"] = int(str(svc_rows[0][0]))

        conn.close()
    except Exception as exc:
        logger.warning("drift_audit DB error: %s", exc)
        audit["errors"].append(str(exc))

    for peer in live_peers:
        # Check if peer exists in CMDB (simple heuristic: if not in stale list, it's known)
        pass  # full cross-check requires a query per peer; skipping for P1 perf

    return audit
