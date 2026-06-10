"""schedule.py — register manager governance passes with skscheduler.

Writes a jobs.yaml fragment that can be merged into
~/.skcapstone/config/jobs.yaml.

Usage:
    from skops.managers.schedule import register_governance_jobs
    register_governance_jobs()          # merges into ~/.skcapstone/config/jobs.yaml
    register_governance_jobs(dry_run=True)  # prints YAML, does not write
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from .personas import ALL_MANAGERS, ManagerPersona

logger = logging.getLogger("skops.managers.schedule")

JOBS_YAML_PATH = Path(os.environ.get(
    "SKOPS_JOBS_YAML",
    os.path.expanduser("~/.skcapstone/config/jobs.yaml"),
))


def _manager_to_job_yaml(manager: ManagerPersona, host: str = "noroc2027") -> str:
    """Convert a ManagerPersona to a skscheduler JobSpec YAML fragment."""
    name_safe = manager.name.replace("-", "_")
    return f"""\
  - id: skops_{name_safe}_governance
    name: "skops: {manager.name} governance pass"
    command: >-
      skops status --manager {manager.name}
    cron: "{manager.governance_interval}"
    hosts: [{host}]
    enabled: true
    tags:
      - skops
      - manager
      - {manager.level.lower()}
    description: "{manager.governance_description[:120].replace(chr(34), chr(39))}"
"""


def build_jobs_yaml(managers: Optional[list[ManagerPersona]] = None, host: str = "noroc2027") -> str:
    """Build YAML for all manager governance jobs.

    Args:
        managers: List of managers to schedule. Defaults to ALL_MANAGERS.
        host: Host to schedule jobs on (default noroc2027).

    Returns:
        YAML string with a 'jobs:' block.
    """
    if managers is None:
        managers = ALL_MANAGERS

    lines = ["# skops manager governance jobs — auto-generated", "# Merge into ~/.skcapstone/config/jobs.yaml", "jobs:"]
    for m in managers:
        lines.append(_manager_to_job_yaml(m, host=host))
    return "\n".join(lines) + "\n"


def register_governance_jobs(
    managers: Optional[list[ManagerPersona]] = None,
    host: str = "noroc2027",
    jobs_yaml_path: Path = JOBS_YAML_PATH,
    dry_run: bool = False,
) -> str:
    """Register manager governance passes with skscheduler.

    Appends skops job entries to jobs.yaml. Idempotent: existing skops_* entries
    are replaced by writing a separate skops-jobs.yaml companion file.

    Args:
        managers: Managers to register. Defaults to ALL_MANAGERS.
        host: Host for node affinity.
        jobs_yaml_path: Path to write companion YAML.
        dry_run: If True, return YAML without writing.

    Returns:
        Generated YAML string.
    """
    if managers is None:
        managers = ALL_MANAGERS

    yaml_content = build_jobs_yaml(managers, host=host)

    if dry_run:
        logger.info("dry_run: would write to %s", jobs_yaml_path)
        return yaml_content

    # Write to a companion file (skops-jobs.yaml) next to jobs.yaml
    companion = jobs_yaml_path.parent / "skops-jobs.yaml"
    companion.parent.mkdir(parents=True, exist_ok=True)
    companion.write_text(yaml_content)
    logger.info("Wrote %d governance jobs to %s", len(managers), companion)

    return yaml_content


def show_schedule(managers: Optional[list[ManagerPersona]] = None) -> None:
    """Print a human-readable schedule table."""
    if managers is None:
        managers = ALL_MANAGERS
    print(f"{'Manager':<25} {'Level':<5} {'Interval':<25} {'Description':.60}")
    print("-" * 100)
    for m in managers:
        print(f"{m.name:<25} {m.level:<5} {m.governance_interval:<25} {m.governance_description[:55]}")
