"""子进程执行档的回归测试。

直接跑：``uv run --no-project --with pydantic --with inflection python tests/unit/runtime/test_subprocess_executor.py``
也兼容 pytest。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.agent.tool.sandbox.python_tool import decide_execution_mode  # noqa: E402
from src.runtime.sub_process.subprocess_python_executor import (  # noqa: E402
    run_structured_in_subprocess,
)
from src.runtime.sub_thread.subthread_schemas import (  # noqa: E402
    ExecutionCrashed,
    ExecutionFailure,
    ExecutionSuccess,
    ExecutionTimeout,
)


def test_success_captures_stdout_and_globals():
    res = run_structured_in_subprocess("print('hello'); x = 1 + 1", {}, timeout=15)
    assert isinstance(res, ExecutionSuccess), type(res).__name__
    assert "hello" in res.ret_stdout
    assert res.arg_chg_globals["x"] == 2


def test_failure_keeps_only_exec_frames():
    res = run_structured_in_subprocess("print('start'); 1 / 0", {}, timeout=15)
    assert isinstance(res, ExecutionFailure)
    assert res.exception_type == "ZeroDivisionError"
    assert "start" in res.ret_stdout
    # 只保留 <string> 帧，runner 自身的帧被过滤掉
    assert "subprocess_python_executor" not in res.exception_traceback


def test_timeout_is_actually_killed():
    started = time.perf_counter()
    res = run_structured_in_subprocess(
        "import time\nprint('go')\nwhile True:\n    time.sleep(0.05)",
        {},
        timeout=1,
    )
    elapsed = time.perf_counter() - started
    assert isinstance(res, ExecutionTimeout), type(res).__name__
    # 真的被终止了：总耗时远小于死循环应有的时长
    assert elapsed < 8, elapsed
    # 被 kill 前的输出仍然拿得回来
    assert "go" in res.ret_stdout


def test_state_roundtrip_across_calls():
    first = run_structured_in_subprocess("x = 41\nitems = [1, 2]", {}, timeout=15)
    assert isinstance(first, ExecutionSuccess)
    second = run_structured_in_subprocess(
        "print(x + 1, len(items))", first.arg_chg_globals, timeout=15
    )
    assert isinstance(second, ExecutionSuccess), type(second).__name__
    assert "42 2" in second.ret_stdout


def test_hard_exit_becomes_crashed():
    res = run_structured_in_subprocess("import os\nos._exit(3)", {}, timeout=15)
    assert isinstance(res, ExecutionCrashed), type(res).__name__
    assert res.exit_code == 3


def test_router_picks_tier_by_risk():
    assert decide_execution_mode("print(1 + 1)") == "thread"
    assert decide_execution_mode("while True:\n    pass") == "process"
    assert decide_execution_mode("import requests\nrequests.get('http://x')") == "process"
    assert decide_execution_mode("import os\nos.remove('a.txt')") == "process"


if __name__ == "__main__":
    passed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"[PASS] {name}")
            passed += 1
    print(f"\n{passed} passed")