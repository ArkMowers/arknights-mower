"""request_with_retry 重签名（headers_factory）与重试日志回归。

修复背景：签名头（含时间戳）在进入重试循环之前只算一次，第一次请求超时后
重试携带过期 timestamp，被服务端判「请勿修改设备本地时间」；且重试全程无日志。
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from arknights_mower.utils import skland

URL = "https://zonai.skland.com/api/v1/game/player/binding"


def _fake_time(monotonic_values):
    """替身 time 模块：monotonic 按序取值，sleep 不真等待。"""

    def monotonic():
        if len(monotonic_values) > 1:
            return monotonic_values.pop(0)
        return monotonic_values[0]

    return patch.object(
        skland, "time", SimpleNamespace(sleep=lambda _s: None, monotonic=monotonic)
    )


# 只 patch requests.get/post（不整模块替换，保住 except 里的真实异常类）
GET = "requests.get"
POST = "requests.post"


def test_headers_factory_recomputed_per_attempt():
    # 第一次尝试超时 → 重试时 headers_factory 再次现算请求头（签名时间戳新鲜）
    factory = MagicMock(return_value={"sign": "fresh"})
    with (
        patch(GET, side_effect=[requests.exceptions.Timeout(), MagicMock()]) as get,
        _fake_time([0.0, 30.0]),
    ):
        skland.request_with_retry(
            "get", URL, headers={"stale": True}, headers_factory=factory
        )
    assert get.call_count == 2
    assert factory.call_count == 2, "每次尝试（含第一次）都应重新取请求头"
    assert get.call_args.kwargs["headers"] == {"sign": "fresh"}


def test_static_headers_kept_without_factory():
    # 不传 headers_factory → 沿用静态 headers（登录类请求无时间戳，行为不变）
    with patch(POST, return_value=MagicMock()) as post:
        resp = skland.request_with_retry(
            "post", URL, json={"a": 1}, headers=skland.header_login
        )
    assert resp is post.return_value
    assert post.call_args.kwargs["headers"] is skland.header_login


def test_factory_only_call_without_headers():
    # 生产签名请求的调用形态：只传 headers_factory、不传 headers——headers 现为
    # 可选缺省，调用不得抛 TypeError，每次尝试取到 factory 现算的请求头
    factory = MagicMock(return_value={"sign": "fresh"})
    with patch(GET, return_value=MagicMock()) as get:
        resp = skland.request_with_retry("get", URL, headers_factory=factory)
    assert resp is get.return_value
    assert get.call_args.kwargs["headers"] == {"sign": "fresh"}


def test_missing_both_headers_and_factory_rejected():
    # headers 与 headers_factory 都缺省是调用方错误：快速失败，不发无请求头的请求
    with pytest.raises(ValueError):
        skland.request_with_retry("get", URL)


def test_retry_emits_warning_before_retrying():
    # 重试前打 WARNING：含异常类型名（面向用户可读），成功后不再追加
    with (
        patch(GET, side_effect=[requests.exceptions.Timeout(), MagicMock()]),
        patch.object(skland.logger, "warning") as warning,
        _fake_time([0.0, 30.0]),
    ):
        skland.request_with_retry("get", URL, headers={}, headers_factory=dict)
    warning.assert_called_once()
    message = " ".join(str(arg) for arg in warning.call_args.args)
    assert "重试" in message
    assert "Timeout" in message


def test_gives_up_with_warning_before_final_raise():
    # 三次全部失败：重试 WARNING ×2 + 最终放弃 WARNING ×1，然后原样抛出
    with (
        patch(GET, side_effect=requests.exceptions.ConnectionError()),
        patch.object(skland.logger, "warning") as warning,
        _fake_time([0.0, 1.0, 2.0, 3.0]),
    ):
        with pytest.raises(requests.exceptions.ConnectionError):
            skland.request_with_retry("get", URL, headers={})
    assert warning.call_count == 3
    final_message = " ".join(str(arg) for arg in warning.call_args_list[-1].args)
    assert "放弃" in final_message
    assert "ConnectionError" in final_message


def test_immediate_success_logs_no_warning():
    # 一次成功 → 无 WARNING（WARNING 只覆盖可恢复异常情况）
    with (
        patch(GET, return_value=MagicMock()),
        patch.object(skland.logger, "warning") as warning,
    ):
        skland.request_with_retry("get", URL, headers={})
    warning.assert_not_called()


_SCHEDULER = (
    "base_scheduler_tests.py::TestSklandLogPrivacy"
    "::test_scheduled_sign_failure_does_not_log_raw_exception"
)
_RETRY = "skland_request_retry_tests.py::test_headers_factory_recomputed_per_attempt"
_DORM = "long_task_dorm_tests.py::test_current_scheduler_pointer_cannot_exclude_an_ordinary_task"
_CLOCK = "skland_tests.py::TestSyncServerTime::test_sync_from_date_header"
_SYNC = "cultivate_depot_tests.py::test_sync_endpoint_retries_with_fresh_headers"


@pytest.mark.parametrize(
    "nodes",
    [
        pytest.param((_SCHEDULER, _RETRY, _SYNC), id="scheduler-first"),
        pytest.param((_RETRY, _DORM, _SYNC), id="retry-first"),
        pytest.param((_CLOCK, _SYNC), id="after-clock-teardown"),
    ],
)
def test_skland_collection_order_in_fresh_process(tmp_path, nodes):
    # 每组从空的导入缓存开始，覆盖收集期绑定及前一个模块的清理。
    script = """
import sys
from unittest.mock import patch
import pytest

nodes = sys.argv[2:]
passed = []

def pytest_runtest_logreport(report):
    if report.when == "call" and report.passed:
        passed.append(report.nodeid)

with patch("requests.sessions.Session.send", side_effect=AssertionError("unexpected HTTP")) as send:
    status = pytest.main(
        ["-q", "-p", "no:cacheprovider", "--tb=short", "--basetemp", sys.argv[1], *nodes],
        plugins=[sys.modules[__name__]],
    )
    send.assert_not_called()
    if status:
        sys.exit(status)
    assert passed == nodes, (passed, nodes)
"""
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            script,
            str(tmp_path / "pytest"),
            *(f"arknights_mower/tests/{node}" for node in nodes),
        ],
        cwd=Path(__file__).resolve().parents[2],
        env=dict(
            os.environ,
            MOWER_DATA_DIR=str(tmp_path / "data"),
            MOWER_MANAGED="0",
            # 外层 -k 等选项可能只选中前置用例，让同步请求被跳过。
            PYTEST_ADDOPTS="",
            PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        ),
        capture_output=True,
        timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, (result.stdout + result.stderr).decode(
        errors="replace"
    )
