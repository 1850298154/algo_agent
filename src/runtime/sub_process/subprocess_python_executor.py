"""子进程档：真隔离 + 真超时，返回结构与线程档完全一致（同一个 ExecutionResult 联合类型）。

对外只有一个入口 :func:`run_structured_in_subprocess`，签名与
``subthread_python_executor.run_structured_in_thread`` 保持对齐，
这样 ``python_tool`` 换档位不用改上层调用。
"""
from __future__ import annotations

import os
import pickle
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional

from src.runtime.sub_thread.subthread_schemas import (
    ExecutionCrashed,
    ExecutionFailure,
    ExecutionResult,
    ExecutionSuccess,
    ExecutionTimeout,
)
from src.utils.log_decorator import global_logger
from src.utils.path_util import static_path

#: 单次执行最多回传多少字符的 stdout，防止一次 print 把上下文撑爆
DEFAULT_MAX_OUTPUT_CHARS = 64 * 1024
#: kill 之后等进程回收的宽限时间
_KILL_GRACE_SECONDS = 5.0

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _truncate(text: str, limit: int = DEFAULT_MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 2 :]
    dropped = len(text) - limit
    return f"{head}\n...[已截断 {dropped} 字符]...\n{tail}"


def _kill_tree(proc: subprocess.Popen) -> None:
    """先杀进程树，再兜底 kill。

    Windows 上 ``Popen.kill()`` 只结束直接子进程，代码里 fork 出来的
    浏览器/服务会变成孤儿进程继续跑；所以优先 taskkill /T。
    """
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_KILL_GRACE_SECONDS,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""
    except Exception:
        global_logger.warning(f"读取子进程输出失败：{path}", exc_info=True)
        return ""


def run_structured_in_subprocess(
    command: str,
    _globals: Optional[Dict[str, Any]] = None,
    timeout: Optional[float] = None,
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
) -> ExecutionResult:
    """在独立解释器里执行 ``command``，超时会被真正终止。

    :param command: 待执行的 Python 源码
    :param _globals: 上一轮留下来的变量（必须可 pickle；不可 pickle 的值在
        进入子进程前就会被丢掉，这是进程档与线程档的硬差别）
    :param timeout: 秒；None 表示不限
    :param max_output_chars: stdout 回传上限
    """
    work_dir = static_path.Dir.PY_OUTPUT_DIR.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    tmpdir = Path(tempfile.mkdtemp(prefix="omnireact_exec_"))
    globals_path = tmpdir / "globals.pkl"
    result_path = tmpdir / "result.pkl"
    code_path = tmpdir / "code.py"
    log_path = tmpdir / "stdout.log"

    started = time.perf_counter()
    try:
        # 1. 变量与源码落到磁盘：用文件而不是 argv，避免超长源码和编码问题
        workspace = _globals or {}
        with open(globals_path, "wb") as f:
            pickle.dump(workspace, f, protocol=pickle.HIGHEST_PROTOCOL)
        code_path.write_text(command, encoding="utf-8")

        env = os.environ.copy()
        env["PYTHONPATH"] = (
            str(_PROJECT_ROOT)
            if not env.get("PYTHONPATH")
            else str(_PROJECT_ROOT) + os.pathsep + env["PYTHONPATH"]
        )
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"

        cmd = [
            sys.executable,
            "-m",
            "src.runtime.sub_process.worker",
            str(globals_path),
            str(result_path),
            str(code_path),
        ]

        # 2. stdout/stderr 直接落文件：即使被 kill，已经打印的内容也能读回来
        with open(log_path, "w", encoding="utf-8", errors="replace") as log_file:
            proc = subprocess.Popen(
                cmd,
                cwd=str(work_dir),
                stdout=log_file,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            timed_out = False
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                global_logger.info(
                    f"子进程执行超时（{timeout}s），终止 pid={proc.pid}"
                )
                _kill_tree(proc)
                try:
                    proc.wait(timeout=_KILL_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    global_logger.error(f"子进程 {proc.pid} 在 kill 后仍未退出")

        stdout_text = _truncate(_read_text(log_path), max_output_chars)
        elapsed = time.perf_counter() - started

        # 3. 超时优先：即使子进程自杀前写了半截结果，也不用它
        if timed_out:
            return ExecutionTimeout(
                arg_command=command,
                arg_timeout=timeout,
                exec_timeout=elapsed,
                ret_stdout=stdout_text,
            )

        # 4. 正常路径：读结果文件
        payload: Optional[Dict[str, Any]] = None
        if result_path.exists():
            try:
                with open(result_path, "rb") as f:
                    payload = pickle.load(f)
            except Exception:
                global_logger.warning("子进程结果反序列化失败", exc_info=True)

        if payload is None:
            # 没写结果就退出：段错误、os._exit、被外部杀掉
            return ExecutionCrashed(
                arg_command=command,
                arg_timeout=timeout,
                exec_timeout=elapsed,
                ret_stdout=stdout_text,
                exit_code=proc.returncode,
            )

        if payload.get("status") == "success":
            return ExecutionSuccess(
                arg_command=command,
                arg_timeout=timeout,
                exec_timeout=float(payload.get("exec_timeout") or elapsed),
                ret_stdout=stdout_text,
                arg_chg_globals=payload.get("globals") or {},
            )

        return ExecutionFailure(
            arg_command=command,
            arg_timeout=timeout,
            exec_timeout=float(payload.get("exec_timeout") or elapsed),
            ret_stdout=stdout_text,
            exception_repr=payload.get("exception_repr", ""),
            exception_type=payload.get("exception_type", "Exception"),
            exception_value=payload.get("exception_value", ""),
            exception_traceback=payload.get("exception_traceback", ""),
        )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    # 本地冒烟：成功 / 报错 / 超时三态
    ok = run_structured_in_subprocess("print('hello'); x = 1 + 1", {}, timeout=10)
    print(type(ok).__name__, ok.ret_tool2llm)

    bad = run_structured_in_subprocess("print('start'); 1 / 0", {}, timeout=10)
    print(type(bad).__name__, bad.ret_tool2llm)

    slow = run_structured_in_subprocess(
        "import time\nprint('go')\nwhile True:\n    time.sleep(0.1)",
        {},
        timeout=1,
    )
    print(type(slow).__name__, slow.exec_timeout)
    print(slow.ret_tool2llm)