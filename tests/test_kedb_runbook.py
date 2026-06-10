"""Tests for skops.wiring.kedb_runbook — KEDB runbook schema + indexer.

IMPORTANT: Test rows use corpus='skops-test' and are deleted after.
We mock the DB calls so no real rows are ever written.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from skops.wiring.kedb_runbook import (
    Runbook,
    create_example_runbook,
    load_runbooks,
    parse_runbook_markdown,
    RUNBOOK_SCHEMA_VERSION,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

SAMPLE_RUNBOOK_MD = """\
---
id: rb-test-001
title: skchat daemon keeps crashing
symptoms:
  - skchat daemon down
  - Connection refused 8765
ci: skchat
severity: sev3
tags: [daemon, restart]
---

## Diagnosis

Check `journalctl --user -u skchat.service -n 50` for errors.

## Remediation

```bash
systemctl --user restart skchat.service
```

## Verification

```bash
curl http://localhost:8765/health
```
"""


@pytest.fixture
def sample_runbook_file(tmp_path):
    f = tmp_path / "test-runbook.md"
    f.write_text(SAMPLE_RUNBOOK_MD)
    return f


# ---------------------------------------------------------------------------
# Unit: parse_runbook_markdown
# ---------------------------------------------------------------------------

class TestParseRunbookMarkdown:
    def test_parses_frontmatter(self, sample_runbook_file):
        rb = parse_runbook_markdown(sample_runbook_file)
        assert rb is not None
        assert rb.id == "rb-test-001"
        assert rb.title == "skchat daemon keeps crashing"
        assert "skchat daemon down" in rb.symptoms
        assert rb.ci == "skchat"
        assert rb.severity == "sev3"

    def test_extracts_sections(self, sample_runbook_file):
        rb = parse_runbook_markdown(sample_runbook_file)
        assert rb is not None
        assert "journalctl" in rb.diagnosis
        assert "restart skchat" in rb.remediation
        assert "localhost:8765" in rb.verification

    def test_full_text_contains_key_fields(self, sample_runbook_file):
        rb = parse_runbook_markdown(sample_runbook_file)
        assert rb is not None
        ft = rb.full_text
        assert "skchat" in ft
        assert len(ft) <= 1100 + 20  # within embed limit with some tolerance

    def test_missing_file_returns_none(self, tmp_path):
        rb = parse_runbook_markdown(tmp_path / "nonexistent.md")
        assert rb is None

    def test_empty_file_returns_runbook(self, tmp_path):
        f = tmp_path / "empty.md"
        f.write_text("")
        rb = parse_runbook_markdown(f)
        # Should return a Runbook even if empty (using stem as title)
        assert rb is not None


# ---------------------------------------------------------------------------
# Unit: load_runbooks
# ---------------------------------------------------------------------------

class TestLoadRunbooks:
    def test_loads_from_dir(self, tmp_path):
        (tmp_path / "rb1.md").write_text(SAMPLE_RUNBOOK_MD)
        (tmp_path / "rb2.md").write_text(SAMPLE_RUNBOOK_MD.replace("rb-test-001", "rb-test-002"))
        rbs = load_runbooks(tmp_path)
        assert len(rbs) == 2

    def test_creates_dir_if_missing(self, tmp_path):
        nonexistent = tmp_path / "runbooks"
        rbs = load_runbooks(nonexistent)
        assert rbs == []
        assert nonexistent.exists()

    def test_ignores_non_md_files(self, tmp_path):
        (tmp_path / "notes.txt").write_text("not a runbook")
        (tmp_path / "rb.md").write_text(SAMPLE_RUNBOOK_MD)
        rbs = load_runbooks(tmp_path)
        assert len(rbs) == 1


# ---------------------------------------------------------------------------
# Unit: create_example_runbook
# ---------------------------------------------------------------------------

class TestCreateExampleRunbook:
    def test_creates_file(self, tmp_path):
        path = create_example_runbook("skchat", "daemon down", runbooks_dir=tmp_path)
        assert path.exists()
        assert path.suffix == ".md"

    def test_contains_ci(self, tmp_path):
        path = create_example_runbook("skwhisper", runbooks_dir=tmp_path)
        content = path.read_text()
        assert "skwhisper" in content


# ---------------------------------------------------------------------------
# Integration: index_runbooks (mocked DB + embed)
# ---------------------------------------------------------------------------

class TestIndexRunbooks:
    def test_no_runbooks_returns_zero_indexed(self, tmp_path):
        """Empty runbooks dir → 0 indexed, no errors."""
        from skops.wiring.kedb_runbook import index_runbooks
        summary = index_runbooks(runbooks=[], corpus="skops-test")
        assert summary["indexed"] == 0

    def test_db_failure_returns_error(self, tmp_path):
        """DB connection failure → error in summary."""
        from skops.wiring.kedb_runbook import index_runbooks, Runbook
        rb = Runbook(
            id="rb-t1", title="test", symptoms=["test down"], ci="test",
            severity="sev3", tags=[], diagnosis="d", remediation="r",
            verification="v", source_file=str(tmp_path / "t.md"),
        )
        with patch("skops.wiring.kedb_runbook._embed", return_value=None), \
             patch("psycopg2.connect", side_effect=Exception("no DB")):
            summary = index_runbooks(runbooks=[rb], corpus="skops-test")
        assert len(summary["errors"]) > 0

    def test_successful_index_uses_skops_test_corpus(self, tmp_path):
        """Successful index: verifies corpus='skops-test' used in SQL."""
        from skops.wiring.kedb_runbook import index_runbooks, Runbook

        rb = Runbook(
            id="rb-test-idx", title="test runbook", symptoms=["svc down"], ci="svc",
            severity="sev3", tags=[], diagnosis="check logs", remediation="restart",
            verification="curl health", source_file=str(tmp_path / "t.md"),
        )

        mock_conn = MagicMock()
        mock_conn.__enter__ = lambda s: s
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__ = lambda s: mock_cursor
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)

        with patch("skops.wiring.kedb_runbook._embed", return_value=[0.1] * 1024), \
             patch("psycopg2.connect", return_value=mock_conn):
            summary = index_runbooks(runbooks=[rb], corpus="skops-test")

        assert summary["indexed"] == 1
        # Verify corpus='skops-test' was passed in the SQL call
        call_args = mock_cursor.execute.call_args
        assert "skops-test" in str(call_args)
