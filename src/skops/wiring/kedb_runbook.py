"""kedb_runbook.py — KEDB-as-runbook: schema, indexing, retrieval.

Runbooks are Markdown files in ~/clawd/runbooks/ with YAML frontmatter:
  ---
  id: runbook-001
  title: skchat daemon keeps crashing
  symptoms:
    - skchat daemon down
    - Connection refused 8765
  ci: skchat
  severity: sev3
  tags: [daemon, restart]
  ---

  ## Diagnosis
  ...

  ## Remediation
  systemctl --user restart skchat.service
  ...

  ## Verification
  curl http://localhost:8765/health
  ...

This module:
  1. Parses runbook Markdown files
  2. Indexes them into skmem-pg docs (source='runbook') with mxbai embeddings
  3. Provides helper to retrieve runbooks via hybrid_search_docs
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..config import (
    EMBED_MAX_CHARS,
    EMBED_MODEL,
    EMBED_URL,
    PG_DSN,
    RUNBOOKS_DIR,
)

logger = logging.getLogger("skops.wiring.kedb_runbook")

RUNBOOK_SCHEMA_VERSION = "1.0"


# ---------------------------------------------------------------------------
# Runbook dataclass
# ---------------------------------------------------------------------------

@dataclass
class Runbook:
    """A parsed KEDB runbook."""
    id: str
    title: str
    symptoms: list[str]
    ci: str
    severity: str
    tags: list[str]
    diagnosis: str
    remediation: str
    verification: str
    source_file: str
    schema_version: str = RUNBOOK_SCHEMA_VERSION

    @property
    def full_text(self) -> str:
        """Full text for embedding."""
        return (
            f"Title: {self.title}\n"
            f"CI: {self.ci}\n"
            f"Symptoms: {'; '.join(self.symptoms)}\n"
            f"Diagnosis: {self.diagnosis}\n"
            f"Remediation: {self.remediation}\n"
            f"Verification: {self.verification}"
        )[:EMBED_MAX_CHARS]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "symptoms": self.symptoms,
            "ci": self.ci,
            "severity": self.severity,
            "tags": self.tags,
            "diagnosis": self.diagnosis,
            "remediation": self.remediation,
            "verification": self.verification,
            "source_file": self.source_file,
            "schema_version": self.schema_version,
        }


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def parse_runbook_markdown(path: Path) -> Optional[Runbook]:
    """Parse a runbook Markdown file with YAML frontmatter.

    Args:
        path: Path to the .md file.

    Returns:
        Runbook dataclass or None if parsing fails.
    """
    try:
        content = path.read_text(encoding="utf-8")
    except Exception as exc:
        logger.warning("Cannot read runbook %s: %s", path, exc)
        return None

    # Extract YAML frontmatter
    fm_match = re.match(r"^---\n(.*?)\n---\n", content, re.DOTALL)
    meta: dict = {}
    body = content
    if fm_match:
        fm_text = fm_match.group(1)
        body = content[fm_match.end():]
        try:
            import yaml
            meta = yaml.safe_load(fm_text) or {}
        except ImportError:
            # Manual parse fallback for simple keys
            for line in fm_text.splitlines():
                if ":" in line:
                    k, _, v = line.partition(":")
                    meta[k.strip()] = v.strip().strip('"').strip("'")
        except Exception as exc:
            logger.warning("Frontmatter parse error in %s: %s", path, exc)

    # Extract sections
    def _section(name: str, text: str) -> str:
        m = re.search(rf"##\s+{name}\s*\n(.*?)(?=\n##|\Z)", text, re.DOTALL | re.IGNORECASE)
        return m.group(1).strip() if m else ""

    diagnosis = _section("Diagnosis", body)
    remediation = _section("Remediation", body)
    verification = _section("Verification", body)

    rb_id = str(meta.get("id", f"rb-{path.stem}"))
    symptoms = meta.get("symptoms", [])
    if isinstance(symptoms, str):
        symptoms = [s.strip() for s in symptoms.split(";")]

    return Runbook(
        id=rb_id,
        title=str(meta.get("title", path.stem)),
        symptoms=symptoms,
        ci=str(meta.get("ci", "")),
        severity=str(meta.get("severity", "sev3")),
        tags=list(meta.get("tags", [])),
        diagnosis=diagnosis,
        remediation=remediation,
        verification=verification,
        source_file=str(path),
    )


def load_runbooks(runbooks_dir: Path = RUNBOOKS_DIR) -> list[Runbook]:
    """Load all runbook Markdown files from a directory."""
    Path(runbooks_dir).mkdir(parents=True, exist_ok=True)
    runbooks = []
    for f in sorted(Path(runbooks_dir).rglob("*.md")):
        rb = parse_runbook_markdown(f)
        if rb:
            runbooks.append(rb)
    logger.info("Loaded %d runbooks from %s", len(runbooks), runbooks_dir)
    return runbooks


# ---------------------------------------------------------------------------
# Embedding
# ---------------------------------------------------------------------------

def _embed(text: str) -> Optional[list[float]]:
    """Embed text with mxbai-embed-large."""
    try:
        import urllib.request
        payload = json.dumps({"model": EMBED_MODEL, "input": text[:EMBED_MAX_CHARS]}).encode()
        req = urllib.request.Request(
            EMBED_URL, data=payload,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        return data.get("embeddings", [None])[0]
    except Exception as exc:
        logger.warning("embed failed: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Indexer
# ---------------------------------------------------------------------------

def index_runbooks(
    runbooks: Optional[list[Runbook]] = None,
    runbooks_dir: Path = RUNBOOKS_DIR,
    dsn: str = PG_DSN,
    corpus: str = "runbook",
) -> dict:
    """Index runbook files into skmem-pg docs table.

    IMPORTANT: Never uses corpus='skops-test' in production.
    Test calls should pass corpus='skops-test' and delete after.

    Args:
        runbooks: Pre-loaded runbooks; loads from runbooks_dir if None.
        runbooks_dir: Directory to scan for .md runbooks.
        dsn: Postgres DSN.
        corpus: docs.source value (default 'runbook').

    Returns:
        Summary dict: indexed, skipped, errors.
    """
    if runbooks is None:
        runbooks = load_runbooks(runbooks_dir)

    summary = {"indexed": 0, "skipped": 0, "errors": []}

    if not runbooks:
        logger.info("No runbooks to index.")
        return summary

    try:
        import psycopg2
        conn = psycopg2.connect(dsn)
    except Exception as exc:
        logger.error("DB connection failed: %s", exc)
        return {**summary, "errors": [str(exc)]}

    try:
        with conn.cursor() as cur:
            for rb in runbooks:
                try:
                    vec = _embed(rb.full_text)
                    metadata = json.dumps({
                        "ci": rb.ci,
                        "severity": rb.severity,
                        "symptoms": rb.symptoms,
                        "tags": rb.tags,
                        "schema_version": rb.schema_version,
                    })
                    if vec:
                        cur.execute(
                            """
                            INSERT INTO docs (id, title, content, source, corpus, embedding)
                            VALUES (%s, %s, %s, %s, %s, %s::vector(1024))
                            ON CONFLICT (id) DO UPDATE
                              SET title    = EXCLUDED.title,
                                  content  = EXCLUDED.content,
                                  source   = EXCLUDED.source,
                                  corpus   = EXCLUDED.corpus,
                                  embedding = EXCLUDED.embedding
                            """,
                            (rb.id, rb.title, rb.full_text, corpus, corpus, vec),
                        )
                    else:
                        # Insert without vector (BM25 only)
                        cur.execute(
                            """
                            INSERT INTO docs (id, title, content, source, corpus)
                            VALUES (%s, %s, %s, %s, %s)
                            ON CONFLICT (id) DO UPDATE
                              SET title   = EXCLUDED.title,
                                  content = EXCLUDED.content,
                                  source  = EXCLUDED.source,
                                  corpus  = EXCLUDED.corpus
                            """,
                            (rb.id, rb.title, rb.full_text, corpus, corpus),
                        )
                    summary["indexed"] += 1
                except Exception as exc:
                    logger.warning("Failed to index runbook %s: %s", rb.id, exc)
                    summary["errors"].append(f"{rb.id}: {exc}")
                    summary["skipped"] += 1

        conn.commit()
    except Exception as exc:
        logger.error("index_runbooks failed: %s", exc)
        summary["errors"].append(str(exc))
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        conn.close()

    logger.info("Runbook indexing: %s", summary)
    return summary


def delete_test_runbooks(dsn: str = PG_DSN) -> int:
    """Delete runbooks indexed with corpus='skops-test'. Safe cleanup for tests."""
    try:
        import psycopg2
        conn = psycopg2.connect(dsn)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM docs WHERE corpus = 'skops-test' OR source = 'skops-test'")
            count = cur.rowcount
        conn.commit()
        conn.close()
        logger.info("Deleted %d skops-test runbook rows", count)
        return count
    except Exception as exc:
        logger.warning("delete_test_runbooks failed: %s", exc)
        return 0


# ---------------------------------------------------------------------------
# Example runbook template
# ---------------------------------------------------------------------------

EXAMPLE_RUNBOOK_TEMPLATE = """\
---
id: runbook-{id}
title: {title}
symptoms:
  - {symptom}
ci: {ci}
severity: sev3
tags: [daemon, restart]
---

## Diagnosis

Describe how to diagnose this issue. What logs to check?
What health endpoints to probe?

## Remediation

```bash
systemctl --user restart {ci}.service
```

Or the specific fix steps.

## Verification

```bash
systemctl --user is-active {ci}.service
# Should return 'active'
```
"""


def create_example_runbook(
    ci: str,
    symptom: str = "service down",
    runbooks_dir: Path = RUNBOOKS_DIR,
) -> Path:
    """Write an example runbook template to runbooks_dir.

    Args:
        ci: CI/service name.
        symptom: Primary symptom.
        runbooks_dir: Directory to write to.

    Returns:
        Path to written file.
    """
    Path(runbooks_dir).mkdir(parents=True, exist_ok=True)
    rb_id = uuid.uuid4().hex[:6]
    fname = Path(runbooks_dir) / f"runbook-{ci}-{rb_id}.md"
    content = EXAMPLE_RUNBOOK_TEMPLATE.format(
        id=rb_id, title=f"{ci} — {symptom}", symptom=symptom, ci=ci,
    )
    fname.write_text(content)
    logger.info("Created example runbook: %s", fname)
    return fname
