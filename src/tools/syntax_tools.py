"""Verilog 语法检查工具：用 iverilog 干跑（不链接 testbench）。"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Any


def syntax_check(args: dict[str, Any], context: dict[str, Any]) -> str:
    """对给定的 Verilog 代码做语法检查，返回错误信息或 OK。"""
    code = args.get("code", "")
    if not code.strip():
        return "[错误] 代码为空。"

    with tempfile.NamedTemporaryFile(mode="w", suffix=".v", delete=False, encoding="utf-8") as f:
        f.write(code)
        tmp_path = f.name

    try:
        proc = subprocess.run(
            ["iverilog", "-g2012", "-t", "null", tmp_path],
            capture_output=True, text=True, timeout=15,
        )
        output = (proc.stdout + proc.stderr).strip()
        if proc.returncode == 0:
            return "语法检查通过 ✓"
        return f"语法错误：\n{output[:1500]}"
    except FileNotFoundError:
        return "[警告] iverilog 不可用，跳过语法检查。"
    except subprocess.TimeoutExpired:
        return "[错误] 语法检查超时。"
    finally:
        Path(tmp_path).unlink(missing_ok=True)
