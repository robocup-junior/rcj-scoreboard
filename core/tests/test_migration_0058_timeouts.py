"""0058: the index build gives up after its timeouts instead of holding startup."""

import importlib
from unittest import mock

from django.db import OperationalError

m = importlib.import_module("core.migrations.0058_logentry_involves_gin")


def _editor(execute_error=None):
    editor = mock.MagicMock()
    editor.connection.vendor = "postgresql"
    cursor = editor.connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = None
    editor.execute.side_effect = execute_error
    return editor, cursor


def _sql(cursor):
    return [call.args[0] for call in cursor.execute.call_args_list]


def test_timeouts_are_set_for_the_build_and_reset_after():
    editor, cursor = _editor()
    m.create_index(None, editor)
    sql = _sql(cursor)
    assert f"SET lock_timeout = '{m.LOCK_TIMEOUT}'" in sql
    assert f"SET statement_timeout = '{m.BUILD_TIMEOUT}'" in sql
    assert sql[-2:] == ["RESET lock_timeout", "RESET statement_timeout"]
    assert "CREATE INDEX CONCURRENTLY" in editor.execute.call_args.args[0]


def test_a_timeout_is_logged_and_does_not_fail_the_migration(caplog):
    editor, cursor = _editor(OperationalError("canceling statement due to lock timeout"))
    m.create_index(None, editor)  # does not raise
    assert "was not built" in caplog.text
    assert _sql(cursor)[-1] == "RESET statement_timeout"


def test_sqlite_is_untouched():
    editor = mock.MagicMock()
    editor.connection.vendor = "sqlite"
    m.create_index(None, editor)
    editor.execute.assert_not_called()
