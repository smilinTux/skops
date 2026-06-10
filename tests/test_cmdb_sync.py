"""Tests for skops.cmdb_sync — AGE graph CMDB."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from skops.cmdb_sync import _escape, _merge_node, _merge_edge, drift_audit


class TestEscape:
    def test_basic(self):
        assert _escape("hello world") == "hello world"

    def test_single_quote_escaped(self):
        assert "\\'" in _escape("it's working")

    def test_newline_stripped(self):
        assert "\n" not in _escape("line1\nline2")

    def test_truncates_at_500(self):
        long_str = "a" * 600
        assert len(_escape(long_str)) <= 500

    def test_none_returns_empty(self):
        assert _escape(None) == ""


class TestSyncAll:
    def test_returns_summary_keys(self):
        """sync_all returns expected keys even when DB is unavailable."""
        from skops.cmdb_sync import sync_all
        with patch("skops.cmdb_sync._get_conn", side_effect=RuntimeError("no DB")):
            summary = sync_all(agent="test")
        assert "hosts" in summary
        assert "errors" in summary
        assert len(summary["errors"]) > 0

    def test_happy_path_with_mock_conn(self):
        """sync_all with mock DB succeeds."""
        from skops.cmdb_sync import sync_all

        mock_conn = MagicMock()
        mock_conn.__enter__ = lambda s: s
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__ = lambda s: mock_cursor
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)

        with patch("skops.cmdb_sync._get_conn", return_value=mock_conn), \
             patch("skops.cmdb_sync._load_registry", return_value=[]), \
             patch("skops.cmdb_sync._load_stacks", return_value=[]), \
             patch("skops.cmdb_sync._load_heartbeat_peers", return_value=[]):
            summary = sync_all(agent="test")

        assert summary["errors"] == []
        assert summary["hosts"] == len(
            __import__("skops.cmdb_sync", fromlist=["_STATIC_HOSTS"])._STATIC_HOSTS
        )


class TestDriftAudit:
    def test_returns_expected_keys(self):
        with patch("skops.cmdb_sync._get_conn", side_effect=RuntimeError("no DB")), \
             patch("skops.cmdb_sync._load_heartbeat_peers", return_value=[]):
            audit = drift_audit()
        assert "stale_agents" in audit
        assert "unknown_peers" in audit
        assert "total_hosts" in audit
        assert "total_services" in audit


class TestUpdateChangeCi:
    def test_no_affected_services_extracts_from_title(self):
        """update_change_ci extracts service from 'Fix: svcname down' title."""
        from skops.cmdb_sync import update_change_ci
        chg = MagicMock()
        chg.id = "chg-001"
        chg.affected_services = []
        chg.title = "Fix: skchat down"

        mock_conn = MagicMock()
        mock_conn.__enter__ = lambda s: s
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__ = lambda s: mock_cursor
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)

        with patch("skops.cmdb_sync._get_conn", return_value=mock_conn):
            # Should not raise
            update_change_ci(chg)
