"""子进程档的执行体，由父进程用 ``python -m src.runtime.sub_process.worker`` 拉起。

刻意只依赖标准库：
- 不导入 ``static_path``（那会在子进程 cwd 下再建一套 workspace 目录）；
- 不导入 pydantic（结果用普通 dict 回传，由父进程构造 ExecutionResult）。

调用协议：
    python -m src.runtime.sub_process.worker <globals.pkl> <result.pkl> <code.py>

退出码约定（父进程只在拿不到 result.pkl 时才看它）：
    0   正常跑完（无论代码本身成功还是抛异常，结果都在 result.pkl 里）
    2   子进程自身异常（反序列化失败、读文件失败等）
    其他 解释器级崩溃（段错误、os._exit 等），由父进程判定为 ExecutionCrashed
"""
from __future__ import annotations

import os
import pickle
import sys
import time
import traceback
from typing import Any, Dict

# stdout 在父进程侧已重定向到文件，这里只保证中文不因 Windows 默认编码报错
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
except Exception:
    pass


def _filter_picklable(raw: Dict[str, Any]) -> Dict[str, Any]:
    """丢掉模块对象与不可序列化的值，避免整份结果 pickle 失败。

    与父进程 ``var_ws.filter_and_deepcopy_globals`` 的口径保持一致：
    模块、`__builtins__`、以及 pickle.dumps 会抛异常的对象都不带回去。
    """
    out: Dict[str, Any] = {}
    for key, value in raw.items():
        if key == "__builtins__":
            continue
        if isinstance(value, type(sys)):
            continue
        try:
            pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception:
            continue
        out[key] = value
    return out


def _filter_exec_traceback() -> str:
    """只保留 exec 内部（<string> 帧）的栈，去掉 runner 自身的噪声帧。"""
    lines = traceback.format_exc().splitlines()
    kept = []
    for line in lines:
        if "Traceback" in line:
            kept.append(line)
        elif "<string>" in line:
            kept.append(line)
        elif kept and "<string>" in kept[-1]:
            if line.startswith("File ") and "<string>" not in line:
                continue
            kept.append(line)
    return "\n".join(kept)


def _maybe_setup_matplotlib(code: str) -> None:
    """代码里出现 matplotlib 才初始化中文字体，避免每次执行都付 import 成本。"""
    if "matplotlib" not in code and "plt." not in code:
        return
    try:
        from src.runtime.before_thread import plt_back_chinese  # noqa: F401
    except Exception:
        try:
            import matplotlib

            matplotlib.use("Agg")
        except Exception:
            pass


def _write_result(path: str, payload: Dict[str, Any]) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "wb") as f:
        pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, path)


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("usage: worker <globals.pkl> <result.pkl> <code.py>", file=sys.stderr)
        return 2

    globals_path, result_path, code_path = argv[1], argv[2], argv[3]

    try:
        with open(globals_path, "rb") as f:
            workspace: Dict[str, Any] = pickle.load(f)
        with open(code_path, "r", encoding="utf-8") as f:
            code = f.read()
    except Exception:
        print(traceback.format_exc(), file=sys.stderr)
        return 2

    _maybe_setup_matplotlib(code)

    started = time.perf_counter()
    try:
        exec(compile(code, "<string>", "exec"), workspace)
    except BaseException as exc:  # 连 SystemExit/KeyboardInterrupt 一起拦住，交给模型看
        elapsed = time.perf_counter() - started
        payload = {
            "status": "failure",
            "exec_timeout": elapsed,
            "exception_repr": repr(exc),
            "exception_type": type(exc).__name__,
            "exception_value": str(exc),
            "exception_traceback": _filter_exec_traceback(),
        }
    else:
        elapsed = time.perf_counter() - started
        payload = {
            "status": "success",
            "exec_timeout": elapsed,
            "globals": _filter_picklable(workspace),
        }

    try:
        _write_result(result_path, payload)
    except Exception:
        print(traceback.format_exc(), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))