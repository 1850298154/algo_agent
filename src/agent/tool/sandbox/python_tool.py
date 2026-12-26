import os
import pprint
from pydantic import BaseModel, Field, ValidationError
from typing import Dict, Type, Any, Optional, Literal, List
import inspect

from src.agent.tool import tool_base
from src.runtime.sub_thread import subthread_python_executor
from src.runtime.sub_process import subprocess_python_executor
from src.runtime.status_mgr import var_ws

from src.utils.log_decorator import global_logger

#: 命中任意一条就切进程档：这一类代码"可能停不下来"或"可能动到工作区外"
_RISK_PATTERNS = (
    # 停不下来
    "while True",
    "while 1:",
    "input(",
    "time.sleep",
    "threading",
    "multiprocessing",
    "asyncio.run",
    "signal.",
    # 动到工作区之外
    "os.remove",
    "os.rename",
    "os.rmdir",
    "shutil.rmtree",
    "shutil.move",
    "os.system",
    "subprocess",
    "ctypes",
    "os.fork",
    "os._exit",
    "sys.exit",
    # 阻塞在网络或浏览器上
    "requests.",
    "httpx.",
    "aiohttp",
    "urllib",
    "socket.",
    "playwright",
    "selenium",
    # 动态执行
    "eval(",
    "exec(",
    "__import__",
)


def decide_execution_mode(code: str) -> str:
    """返回 ``"thread"`` 或 ``"process"``。

    默认线程档（快、变量按引用共享）；命中风险模式切进程档（能真正 kill）。
    需要强制指定时设环境变量 ``OMNI_REACT_PY_EXEC_MODE=thread|process``。
    """
    override = os.environ.get("OMNI_REACT_PY_EXEC_MODE", "auto").strip().lower()
    if override in ("thread", "process"):
        return override
    return "process" if any(pattern in code for pattern in _RISK_PATTERNS) else "thread"

class ExecutePythonCodeTool(tool_base.ToolBase):
    """
必须调用在每一轮推理中，作为计算工具。
在有状态的环境中执行Python代码片段，类似于在Jupyter Notebook中运行单元格。

**功能：**
- 使用 Python 3.12 执行计算、数据处理和逻辑执行。
- **状态持久化**：在一次调用中定义的变量和函数会为后续调用保留（例如，在第一次调用中定义 `x=1` 后，第二次调用就可以使用 `x`）。
- **错误反馈**：如果代码运行失败，将返回详细的回溯信息，以便进行自我修正。

**关键规则：**
1. **输出可见性**：该工具捕获 `stdout`。你**必须使用 `print(...)`** 才能查看任何结果或变量值。仅计算值而不打印将导致输出为空。并且在print变量前print一下这个变量的含义，例如print("x=",x)。
2. **导入模块**：虽然变量会持续存在，但由于序列化限制，导入的模块（如 `math`、`json`）可能不会在每次调用中持续存在。**在每个代码片段中始终重新导入必要的模块**。
3. **安全性**：无限循环或运行时间极长的代码会被终止。含循环、网络、文件删除、多线程等风险的代码会在**隔离子进程**中执行，超时会被强制 kill；此时模块对象与 lambda 不会保留到下一轮。
4. **依赖管理**：如果代码缺失了依赖于特定的外部库，可以代码片段 `subprocess.check_call(["uv", "add", package_name])` 代码安装。
    """
    python_code_snippet: str = Field(
        ..., 
        description=(
        "要执行的有效 Python 代码片段。不得包含恶意代码（例如，修改工作路径、执行无限循环的代码）。输出只能输出当前工作目录CWD下面（可以创建新的文件夹等等）"
        ),
        examples=["print('Hello, World!')"]
    )
    timeout: int = Field(
        60*10, 
        description="执行代码的最大时间（秒）。如果代码运行时间超过此值，将被终止并返回错误消息。"
    )

    async def run(self) -> str:
        execution_context: Optional[Dict[str, Any]] = var_ws.get_arg_globals()
        mode = decide_execution_mode(self.python_code_snippet)
        global_logger.info(
            f"执行Python代码片段（档位={mode}）：{pprint.pformat(self.python_code_snippet)}"
        )
        if mode == "process":
            exec_result = subprocess_python_executor.run_structured_in_subprocess(
                command=self.python_code_snippet,
                _globals=execution_context,
                timeout=self.timeout,
            )
        else:
            exec_result = subthread_python_executor.run_structured_in_thread(
                command=self.python_code_snippet,
                _globals=execution_context,
                timeout=self.timeout,  # 使用定义的超时时间
            )
        if isinstance(exec_result, subthread_python_executor.ExecutionSuccess):
            var_ws.append_out_globals(exec_result.arg_chg_globals)
        # ret_tool2llm may be a callable that returns a str or already a str; handle both cases.
        ret = exec_result.ret_tool2llm
        if callable(ret):
            global_logger.info(f"未知情况执行结果（callable）：{ret()}")
            return ret()
        return ret

if __name__ == "__main__":
    # --- 测试工具 ---
    test_code = """import math
print("math.pi =", math.pi)
print("math.sqrt(16) =", math.sqrt(16))
"""
    tool = ExecutePythonCodeTool(tool_call_purpose='',python_code_snippet=test_code)
    x = tool.get_tool_schema()
    result = tool.run()
    print(f"工具执行结果:\n{result}")