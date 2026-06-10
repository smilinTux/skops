"""skops CLI — sovereign ITIL ops command-line interface.

Commands:
  skops flow            Run the ITIL orchestrator (one tick or daemon)
  skops heal            Run the auto-healer (one event or daemon)
  skops cmdb sync       Sync CMDB from sources
  skops cmdb audit      Drift audit: CMDB vs live state
  skops status          Ops dashboard (ITIL + service health + CMDB)
  skops report          Send digest report
  skops managers        List/show manager personas
  skops runbook index   Index runbooks into skmem-pg
  skops runbook create  Scaffold a new runbook template
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

from .config import ITIL_DIR, PG_DSN, RUNBOOKS_DIR, SK_HOME, SKOPS_AGENT

console = Console()


# ---------------------------------------------------------------------------
# Main group
# ---------------------------------------------------------------------------

@click.group()
@click.version_option(package_name="skops")
@click.option("--debug", is_flag=True, default=False, help="Enable debug logging")
def cli(debug: bool) -> None:
    """skops — sovereign ITIL ops (connective tissue + soul-driven manager agents)."""
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
    )


# ---------------------------------------------------------------------------
# skops flow
# ---------------------------------------------------------------------------

@cli.command("flow")
@click.option("--daemon", is_flag=True, default=False, help="Run as long-lived daemon")
@click.option("--interval", default=300, show_default=True, help="Daemon poll interval (seconds)")
@click.option("--agent", default=SKOPS_AGENT, show_default=True, help="Agent identity")
@click.option("--pidfile", default="", help="Write PID to file (daemon mode)")
def flow_cmd(daemon: bool, interval: int, agent: str, pidfile: str) -> None:
    """Run the ITIL state-machine orchestrator.

    Without --daemon: runs one tick and exits.
    With --daemon: runs continuously at --interval seconds.
    """
    from .itil_flow import run_tick, run_daemon, FlowState

    if pidfile:
        Path(pidfile).write_text(str(__import__("os").getpid()))

    if daemon:
        console.print(f"[bold green]itil_flow daemon[/bold green] starting (interval={interval}s, agent={agent})")
        run_daemon(interval_seconds=interval, agent=agent)
    else:
        console.print(f"[bold]itil_flow[/bold] running one tick (agent={agent})...")
        summary = run_tick(agent=agent)
        _print_json(summary)
        if summary.get("errors"):
            sys.exit(1)


# ---------------------------------------------------------------------------
# skops heal
# ---------------------------------------------------------------------------

@cli.command("heal")
@click.option("--daemon", is_flag=True, default=False, help="Run as polling daemon")
@click.option("--interval", default=60, show_default=True, help="Daemon poll interval (seconds)")
@click.option("--service", default="", help="Service name to heal")
@click.option("--symptom", default="", help="Symptom / alert message")
@click.option("--agent", default=SKOPS_AGENT, show_default=True)
@click.option("--dry-run", is_flag=True, default=False, help="Log intent but do not act")
@click.option("--no-l0", is_flag=True, default=False, help="Skip L0 restart (incident-only)")
def heal_cmd(daemon: bool, interval: int, service: str, symptom: str, agent: str, dry_run: bool, no_l0: bool) -> None:
    """Run the auto-remediation dispatcher.

    Without --daemon: heals a single alert (requires --symptom).
    With --daemon: polls skalert.log for new events.
    """
    from .skhealer import AlertEvent, heal, run_heal_daemon

    if daemon:
        console.print(f"[bold green]skhealer daemon[/bold green] starting (interval={interval}s, agent={agent})")
        run_heal_daemon(interval_seconds=interval, agent=agent)
        return

    if not symptom and not service:
        console.print("[red]Error: --symptom or --service required for single-shot mode.[/red]")
        sys.exit(1)

    ev = AlertEvent(
        timestamp=__import__("datetime").datetime.utcnow().isoformat(),
        level="crit",
        message=symptom or f"{service} down",
        service=service,
        raw_line="",
    )
    result = heal(ev, agent=agent, dry_run=dry_run)
    _print_json(result)
    if not result.get("success"):
        sys.exit(1)


# ---------------------------------------------------------------------------
# skops cmdb
# ---------------------------------------------------------------------------

@cli.group("cmdb")
def cmdb_group() -> None:
    """CMDB operations — sync sources to AGE graph, drift audit."""


@cmdb_group.command("sync")
@click.option("--agent", default=SKOPS_AGENT)
def cmdb_sync_cmd(agent: str) -> None:
    """Sync all CI sources into the skmem-pg AGE graph."""
    from .cmdb_sync import sync_all
    console.print("[bold]cmdb sync[/bold] starting...")
    summary = sync_all(agent=agent)
    _print_json(summary)
    if summary.get("errors"):
        console.print(f"[yellow]Completed with {len(summary['errors'])} error(s)[/yellow]")


@cmdb_group.command("audit")
def cmdb_audit_cmd() -> None:
    """Drift audit: compare CMDB graph vs live heartbeat state."""
    from .cmdb_sync import drift_audit
    audit = drift_audit()
    _print_json(audit)
    if audit.get("stale_agents"):
        console.print(f"[yellow]Stale agents:[/yellow] {', '.join(audit['stale_agents'])}")


# ---------------------------------------------------------------------------
# skops monitor — L1 monitoring ingest (Gatus / Healthchecks / Icinga)
# ---------------------------------------------------------------------------

@cli.command("monitor")
@click.argument("source", type=click.Choice(["gatus", "healthchecks", "icinga"]))
@click.option("--payload", "payload_file", default="-",
              help="Path to a JSON payload file ('-' for stdin).")
@click.option("--agent", default=SKOPS_AGENT, show_default=True)
@click.option("--dry-run", is_flag=True, default=False,
              help="Parse + report events but do NOT create incidents.")
def monitor_cmd(source: str, payload_file: str, agent: str, dry_run: bool) -> None:
    """Ingest a monitoring payload — CRIT events become ITIL incidents.

    Reads a JSON payload (file or stdin) from the named monitoring source,
    normalizes it via the matching adapter, and (unless --dry-run) creates
    deduped incidents for CRIT/down checks.
    """
    from .monitoring import get_adapter
    from .monitoring.ingest import ingest_events

    if payload_file == "-":
        raw = sys.stdin.read()
    else:
        raw = Path(payload_file).read_text()
    payload = json.loads(raw)

    adapter = get_adapter(source)
    events = adapter.parse(payload)

    if dry_run:
        _print_json({
            "source": source,
            "parsed": len(events),
            "events": [
                {"check": e.check, "ci": e.ci, "severity": e.severity.value,
                 "actionable": e.is_actionable, "message": e.message}
                for e in events
            ],
        })
        return

    summary = ingest_events(events, agent=agent)
    summary["parsed"] = len(events)
    _print_json(summary)
    if summary.get("error") or summary.get("errors"):
        sys.exit(1)


# ---------------------------------------------------------------------------
# skops itsm — external ITSM ingest (iTop / Freshservice / ServiceNow)
# ---------------------------------------------------------------------------

@cli.command("itsm")
@click.argument("vendor", type=click.Choice(["itop", "freshservice", "servicenow"]))
@click.option("--payload", "payload_file", default="-",
              help="Path to a JSON payload file ('-' for stdin).")
@click.option("--agent", default=SKOPS_AGENT, show_default=True)
@click.option("--dry-run", is_flag=True, default=False,
              help="Parse + report tickets but do NOT create incidents.")
def itsm_cmd(vendor: str, payload_file: str, agent: str, dry_run: bool) -> None:
    """Ingest an external ITSM payload — open incidents become ITIL incidents.

    Reads a JSON payload (file or stdin) from the named ITSM vendor, normalizes
    it via the matching adapter, and (unless --dry-run) creates deduped internal
    incidents for OPEN external incidents.
    """
    from .itsm import get_adapter
    from .itsm.ingest import ingest_tickets

    raw = sys.stdin.read() if payload_file == "-" else Path(payload_file).read_text()
    payload = json.loads(raw)

    adapter = get_adapter(vendor)
    tickets = adapter.parse_tickets(payload)

    if dry_run:
        _print_json({
            "vendor": vendor,
            "parsed": len(tickets),
            "tickets": [
                {"ref": t.ref, "kind": t.kind.value, "ci": t.ci,
                 "state": t.state.value, "priority": t.priority,
                 "actionable": t.is_actionable, "title": t.title}
                for t in tickets
            ],
        })
        return

    summary = ingest_tickets(tickets, agent=agent)
    summary["parsed"] = len(tickets)
    _print_json(summary)
    if summary.get("error") or summary.get("errors"):
        sys.exit(1)


# ---------------------------------------------------------------------------
# skops cmdb-ingest — external CMDB ingest (NetBox / iTop) → AGE graph
# ---------------------------------------------------------------------------

@cli.command("cmdb-ingest")
@click.argument("vendor", type=click.Choice(["netbox", "itop"]))
@click.option("--payload", "payload_file", default="-",
              help="Path to a JSON payload file ('-' for stdin).")
@click.option("--dry-run", is_flag=True, default=False,
              help="Parse + report CIs but do NOT merge into the AGE graph.")
def cmdb_ingest_cmd(vendor: str, payload_file: str, dry_run: bool) -> None:
    """Ingest an external CMDB payload — config items merge into the AGE graph.

    Reads a JSON payload (file or stdin) from the named CMDB source (NetBox
    devices / iTop CIs), normalizes it via the matching adapter, and (unless
    --dry-run) merges deduped ConfigItems into the internal skmem-pg AGE graph.
    """
    from .itsm import get_cmdb_adapter
    from .itsm.ingest import ingest_config_items

    raw = sys.stdin.read() if payload_file == "-" else Path(payload_file).read_text()
    payload = json.loads(raw)

    adapter = get_cmdb_adapter(vendor)
    cis = adapter.parse_cis(payload)

    if dry_run:
        _print_json({
            "vendor": vendor,
            "parsed": len(cis),
            "cis": [
                {"name": c.name, "type": c.ci_type, "status": c.status,
                 "ip": c.ip, "role": c.role}
                for c in cis
            ],
        })
        return

    summary = ingest_config_items(cis)
    summary["parsed"] = len(cis)
    _print_json(summary)
    if summary.get("error") or summary.get("errors"):
        sys.exit(1)


# ---------------------------------------------------------------------------
# skops status
# ---------------------------------------------------------------------------

@cli.command("status")
@click.option("--manager", default="", help="Show governance pass for a specific manager")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON")
def status_cmd(manager: str, as_json: bool) -> None:
    """Ops dashboard — ITIL + service health + CMDB summary."""
    try:
        from skcapstone.itil import ITILManager
        mgr = ITILManager(SK_HOME)
        itil = mgr.get_status()
    except Exception as exc:
        itil = {"error": str(exc)}

    try:
        from .cmdb_sync import drift_audit
        cmdb = drift_audit()
    except Exception as exc:
        cmdb = {"error": str(exc)}

    result = {
        "itil": itil,
        "cmdb": cmdb,
        "skops_version": "0.1.0",
        "agent": SKOPS_AGENT,
    }

    if manager:
        from .managers.personas import get_manager
        m = get_manager(manager)
        if m:
            result["manager"] = m.to_dict()
        else:
            console.print(f"[red]Unknown manager: {manager}[/red]")

    if as_json:
        _print_json(result)
        return

    # Rich dashboard
    inc = itil.get("incidents", {})
    prb = itil.get("problems", {})
    chg = itil.get("changes", {})
    kedb = itil.get("kedb", {})

    console.print(Panel.fit(
        f"[bold cyan]skops Status[/bold cyan] — agent: [green]{SKOPS_AGENT}[/green]",
        border_style="cyan",
    ))

    t = Table(box=box.SIMPLE, show_header=True)
    t.add_column("Domain", style="bold")
    t.add_column("Metric")
    t.add_column("Value")

    t.add_row("ITIL", "Open Incidents", f"[red]{inc.get('open', '?')}[/red] / {inc.get('total', '?')} total")
    t.add_row("", "Active Problems", f"[yellow]{prb.get('active', '?')}[/yellow] / {prb.get('total', '?')} total")
    t.add_row("", "Pending Changes", f"[blue]{chg.get('pending', '?')}[/blue] / {chg.get('total', '?')} total")
    t.add_row("", "KEDB Entries", str(kedb.get("total", "?")))
    t.add_row("CMDB", "Hosts", str(cmdb.get("total_hosts", "?")))
    t.add_row("", "Services", str(cmdb.get("total_services", "?")))
    t.add_row("", "Stale Agents", str(len(cmdb.get("stale_agents", []))))

    console.print(t)

    # Open incidents detail
    open_list = inc.get("open_list", [])
    if open_list:
        console.print("[bold red]Open Incidents:[/bold red]")
        for i in open_list[:8]:
            console.print(
                f"  [{i.get('id','?')}] [yellow]{i.get('severity','?').upper()}[/yellow] "
                f"{i.get('title','')[:60]} ({i.get('status','?')}) @{i.get('managed_by','?')}"
            )


# ---------------------------------------------------------------------------
# skops report
# ---------------------------------------------------------------------------

@cli.command("report")
@click.option("--weekly", is_flag=True, default=False, help="Send extended weekly digest")
@click.option("--print-only", is_flag=True, default=False, help="Print digest, do not send")
@click.option("--agent", default=SKOPS_AGENT)
def report_cmd(weekly: bool, print_only: bool, agent: str) -> None:
    """Compile and send ops digest report."""
    from .wiring.reporting import format_daily_digest, send_daily_digest, send_weekly_digest

    if print_only:
        digest = format_daily_digest(extended=weekly)
        console.print(digest)
        return

    result = send_weekly_digest(agent=agent) if weekly else send_daily_digest(agent=agent)
    console.print(result["digest"])
    if result["sent"]:
        console.print("[green]Digest sent via sk-alert.[/green]")
    else:
        console.print("[yellow]Digest NOT sent (sk-alert unavailable or offline).[/yellow]")


# ---------------------------------------------------------------------------
# skops managers
# ---------------------------------------------------------------------------

@cli.group("managers")
def managers_group() -> None:
    """Soul-driven ITIL manager agent operations."""


@managers_group.command("list")
@click.option("--level", default="", help="Filter by level (L0/L1/L2)")
def managers_list(level: str) -> None:
    """List all manager personas."""
    from .managers.personas import list_managers
    managers = list_managers(level=level or None)
    t = Table(box=box.SIMPLE, show_header=True)
    t.add_column("Name")
    t.add_column("Level")
    t.add_column("Role")
    t.add_column("Interval")
    for m in managers:
        t.add_row(m.name, m.level, m.role, m.governance_interval)
    console.print(t)


@managers_group.command("show")
@click.argument("name")
def managers_show(name: str) -> None:
    """Show full details for a manager persona."""
    from .managers.personas import get_manager
    m = get_manager(name)
    if not m:
        console.print(f"[red]Manager not found: {name}[/red]")
        sys.exit(1)
    _print_json(m.to_dict())


@managers_group.command("schedule")
@click.option("--dry-run", is_flag=True, default=False)
@click.option("--host", default="noroc2027", show_default=True)
def managers_schedule(dry_run: bool, host: str) -> None:
    """Register governance passes with skscheduler."""
    from .managers.schedule import register_governance_jobs
    yaml = register_governance_jobs(host=host, dry_run=dry_run)
    console.print(yaml)
    if not dry_run:
        console.print("[green]Written to ~/.skcapstone/config/skops-jobs.yaml[/green]")


# ---------------------------------------------------------------------------
# skops runbook
# ---------------------------------------------------------------------------

@cli.group("runbook")
def runbook_group() -> None:
    """KEDB runbook operations."""


@runbook_group.command("index")
@click.option("--dir", "runbooks_dir", default=str(RUNBOOKS_DIR), show_default=True)
@click.option("--corpus", default="runbook", show_default=True, help="docs.source value (use 'skops-test' for tests)")
def runbook_index(runbooks_dir: str, corpus: str) -> None:
    """Index runbooks from ~/clawd/runbooks/ into skmem-pg."""
    from .wiring.kedb_runbook import index_runbooks
    summary = index_runbooks(runbooks_dir=Path(runbooks_dir), corpus=corpus)
    _print_json(summary)


@runbook_group.command("create")
@click.argument("ci")
@click.option("--symptom", default="service down", show_default=True)
@click.option("--dir", "runbooks_dir", default=str(RUNBOOKS_DIR), show_default=True)
def runbook_create(ci: str, symptom: str, runbooks_dir: str) -> None:
    """Scaffold a new runbook template for CI."""
    from .wiring.kedb_runbook import create_example_runbook
    path = create_example_runbook(ci=ci, symptom=symptom, runbooks_dir=Path(runbooks_dir))
    console.print(f"[green]Created:[/green] {path}")


@runbook_group.command("list")
@click.option("--dir", "runbooks_dir", default=str(RUNBOOKS_DIR), show_default=True)
def runbook_list(runbooks_dir: str) -> None:
    """List all runbooks."""
    from .wiring.kedb_runbook import load_runbooks
    rbs = load_runbooks(Path(runbooks_dir))
    if not rbs:
        console.print("[yellow]No runbooks found.[/yellow]")
        return
    t = Table(box=box.SIMPLE)
    t.add_column("ID")
    t.add_column("CI")
    t.add_column("Severity")
    t.add_column("Title")
    for rb in rbs:
        t.add_row(rb.id, rb.ci, rb.severity, rb.title[:55])
    console.print(t)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _print_json(data: dict) -> None:
    console.print_json(json.dumps(data, indent=2, default=str))
