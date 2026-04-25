"""仿真工具：供 Agent 调用 iverilog/vvp。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any


def run_iverilog(args: dict[str, Any], context: dict[str, Any]) -> str:
    """编译 module.v + tb.v。"""
    run_dir: Path = context["run_dir"]
    module_path = run_dir / "artifacts" / "module.v"
    tb_path = run_dir / "artifacts" / "tb.v"
    out_path = run_dir / "artifacts" / "sim.out"
    log_path = run_dir / "artifacts" / "compile.log"

    if not module_path.exists():
        message = "[错误] module.v 不存在。"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(message, encoding="utf-8")
        return message
    if not tb_path.exists():
        message = "[错误] tb.v 不存在。"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(message, encoding="utf-8")
        return message

    try:
        proc = subprocess.run(
            ["iverilog", "-g2012", "-o", str(out_path), str(module_path), str(tb_path)],
            capture_output=True, text=True, timeout=30,
        )
        log = (proc.stdout + proc.stderr).strip() or f"[iverilog rc={proc.returncode}] no output"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(log, encoding="utf-8")
        status = "编译成功" if proc.returncode == 0 else f"编译失败（返回码 {proc.returncode}）"
        return f"{status}\n{log[:2000]}"
    except FileNotFoundError:
        message = "[错误] iverilog 未安装或不在 PATH 中。"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(message, encoding="utf-8")
        return message
    except subprocess.TimeoutExpired:
        message = "[错误] 编译超时。"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(message, encoding="utf-8")
        return message


def run_vvp(args: dict[str, Any], context: dict[str, Any]) -> str:
    """运行已编译的仿真二进制。"""
    run_dir: Path = context["run_dir"]
    out_path = run_dir / "artifacts" / "sim.out"
    sim_log_path = run_dir / "artifacts" / "sim.log"

    if not out_path.exists():
        message = "[错误] sim.out 不存在，请先编译。"
        sim_log_path.parent.mkdir(parents=True, exist_ok=True)
        sim_log_path.write_text(message, encoding="utf-8")
        return message

    try:
        proc = subprocess.run(
            ["vvp", str(out_path)],
            capture_output=True, text=True, timeout=60,
        )
        log = (proc.stdout + proc.stderr).strip() or f"[vvp rc={proc.returncode}] no output"
        sim_log_path.parent.mkdir(parents=True, exist_ok=True)
        sim_log_path.write_text(log, encoding="utf-8")
        passed = "SIM_PASS" in log
        status = "仿真通过 ✓" if passed else "仿真失败 ✗"
        return f"{status}\n{log[:3000]}"
    except FileNotFoundError:
        message = "[错误] vvp 未安装或不在 PATH 中。"
        sim_log_path.parent.mkdir(parents=True, exist_ok=True)
        sim_log_path.write_text(message, encoding="utf-8")
        return message
    except subprocess.TimeoutExpired:
        timeout_msg = "SIM_FAIL\n[仿真超时] vvp 执行超过 60 秒被终止，testbench 可能存在无限阻塞（如等待永不触发的信号）。"
        sim_log_path.parent.mkdir(parents=True, exist_ok=True)
        sim_log_path.write_text(timeout_msg, encoding="utf-8")
        return f"[错误] 仿真超时。\n{timeout_msg}"
