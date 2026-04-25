"""复合工具：将需要多步协作的工具合并为单次调用，减少 LLM 轮次。"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .syntax_tools import syntax_check
from .file_tools import write_file


def check_and_write(args: dict[str, Any], context: dict[str, Any]) -> str:
    """对 Verilog 代码做语法检查，通过后写入文件。

    成功：返回 write_file 的成功消息（不以 [错误] 开头）→ stop_after_successful_tools 触发。
    失败：返回 [错误] 开头的编译错误 → LLM 修复代码后重试。
    """
    path = str(args.get("path", "") or "").strip()
    code = str(args.get("content", ""))

    syntax_result = syntax_check({"code": code}, context)
    syntax_ok = "语法检查通过" in syntax_result or syntax_result.startswith("[警告]")

    if not syntax_ok:
        return f"[错误] 语法检查失败，文件未写入。修复以下错误后重试：\n{syntax_result}"

    return write_file({"path": path, "content": code}, context)


def check_and_write_tb(args: dict[str, Any], context: dict[str, Any]) -> str:
    """对 testbench 代码做语法检查，通过后写入文件。"""

    path = str(args.get("path", "") or "").strip()
    code = str(args.get("content", ""))
    if not path:
        return "[错误] 缺少 path。"
    if not path.endswith(".v"):
        return f"[错误] testbench 路径必须是 .v 文件，收到：{path}"

    syntax_result = _tb_syntax_check_with_dut(code, context)
    syntax_ok = "语法检查通过" in syntax_result or syntax_result.startswith("[警告]")
    if not syntax_ok:
        return f"[错误] testbench 语法检查失败，文件未写入。修复以下错误后重试：\n{syntax_result}"

    return write_file({"path": path, "content": code}, context)


def _tb_syntax_check_with_dut(code: str, context: dict[str, Any]) -> str:
    """优先结合现有 DUT 做 tb 预检；若不可用则退回单文件语法检查。"""

    run_dir: Path = context["run_dir"]
    module_path = run_dir / "artifacts" / "module.v"
    if not module_path.exists():
        return syntax_check({"code": code}, context)

    with tempfile.NamedTemporaryFile(mode="w", suffix=".v", delete=False, encoding="utf-8") as tb_file:
        tb_file.write(code)
        tb_tmp_path = Path(tb_file.name)

    try:
        proc = subprocess.run(
            ["iverilog", "-g2012", "-t", "null", str(module_path), str(tb_tmp_path)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        output = (proc.stdout + proc.stderr).strip()
        if proc.returncode == 0:
            return "语法检查通过 ✓"
        return f"语法错误：\n{output[:1500]}"
    except FileNotFoundError:
        return syntax_check({"code": code}, context)
    except subprocess.TimeoutExpired:
        return "[错误] 语法检查超时。"
    finally:
        tb_tmp_path.unlink(missing_ok=True)
