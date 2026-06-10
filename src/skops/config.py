"""skops — shared config + constants."""

from __future__ import annotations

import os
from pathlib import Path

# ── Paths ──────────────────────────────────────────────────────────────────
SK_HOME = Path(os.environ.get("SKCAPSTONE_HOME", "~/.skcapstone")).expanduser()
ITIL_DIR = SK_HOME / "coordination" / "itil"
RUNBOOKS_DIR = Path(os.environ.get("SKOPS_RUNBOOKS_DIR", "~/clawd/runbooks")).expanduser()
REGISTRY_DIR = SK_HOME / "registry"
SKOPS_STATE_DIR = SK_HOME / "agents" / "lumina" / "logs" / "skops"

# ── Postgres (skmem-pg) ────────────────────────────────────────────────────
PG_DSN = os.environ.get(
    "SKMEM_PG_DSN",
    "host=localhost port=5432 dbname=skmemory user=postgres password=sk2026",
)
PG_AGE_GRAPH = os.environ.get("SKOPS_AGE_GRAPH", "lumina_knowledge")

# ── Embedding ──────────────────────────────────────────────────────────────
EMBED_URL = os.environ.get("SKOPS_EMBED_URL", "http://192.168.0.100:11434/api/embed")
EMBED_MODEL = os.environ.get("SKOPS_EMBED_MODEL", "mxbai-embed-large")
EMBED_MAX_CHARS = 1100  # mxbai ctx=512 tok ≈ 1100 chars

# ── ITIL flow ──────────────────────────────────────────────────────────────
# How many same-CI incidents before promoting to problem
RECURRING_THRESHOLD = int(os.environ.get("SKOPS_RECURRING_THRESHOLD", "2"))
# Stale incident TTL in hours before auto-close
STALE_INCIDENT_TTL_H = int(os.environ.get("SKOPS_STALE_TTL_H", "72"))

# ── Agents / identity ──────────────────────────────────────────────────────
SKOPS_AGENT = os.environ.get("SKOPS_AGENT", os.environ.get("SKAGENT", "lumina"))
