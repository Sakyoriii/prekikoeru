"""Web 外壳关窗清理：任务列表 -> 引擎 -> Runtime.close 的顺序/兜底。"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

pytest.importorskip("webview", reason="Web 外壳只在装有 pywebview 的环境测试")

from prekikoeru.ui_web.app import Shell  # noqa: E402


def test_shutdown_clears_tasks_stops_server_and_closes_runtime():
    shell = Shell()
    server = Mock()
    server.service.clear_tasks.return_value = 2
    runtime = Mock()
    shell.server = server
    shell.runtime = runtime

    shell._shutdown()

    server.service.clear_tasks.assert_called_once_with(
        all_tasks=True, preserve_actionable=True
    )
    server.stop.assert_called_once()
    runtime.close.assert_called_once()
    assert shell.server is None
    assert shell.runtime is None


def test_shutdown_still_closes_runtime_when_clear_fails():
    shell = Shell()
    server = Mock()
    server.service.clear_tasks.side_effect = RuntimeError("db locked")
    runtime = Mock()
    shell.server = server
    shell.runtime = runtime

    shell._shutdown()

    server.stop.assert_called_once()
    runtime.close.assert_called_once()
    assert shell.runtime is None
