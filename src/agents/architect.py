"""Architect Agent：从自然语言规格中提取结构化 DSL。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.llm.adapter import LLMAdapter, ToolDefinition
from src.orchestrator.message_bus import MessageBus
from .base import BaseAgent, AgentResult

_SYSTEM = """\
你是 RISC-V 硬件设计系统的 Architect Agent。

你的职责：
1. 阅读用户提供的自然语言模块规格
2. 基于已有硬件设计常识整理接口与行为约束
3. 调用 submit_spec 工具提交结构化规格

关键约定：
- ports 中必须包含所有 RISC-V 规范要求的端口（width 用字符串如 "32" 或 "5"）
- target_kind 必须从枚举值中选择：alu / register_file / instruction_decoder /
  immediate_generator / controller_fsm / load_store_unit / counter /
  rv32i_core_single_cycle / custom
- 若为复合模块，在 submodules 中列出子模块名称
- 若规格不足，confidence 填低值并在 constraints 中说明缺失信息
- 提取完成后立即调用 submit_spec，不要输出额外文字

关于契约字段（encoding / interface_protocol / canonical_tests）：

encoding（凡是有控制信号的模块都必须填）：
  - 把每个控制信号的所有取值映射到 Verilog 字面量，例如：
    ALU op → {"ADD": "4'b0000", "SUB": "4'b1000", "SLT": "4'b0010", ...}
    imm_type → {"I": "3'd0", "S": "3'd1", "B": "3'd2", "U": "3'd3", "J": "3'd4"}
  - 若模块无控制信号（纯寄存器、计数器等），encoding 可为空对象 {}

interface_protocol（时序模块必须填）：
  - memory_read：内存/寄存器读取是 "async"（组合输出，无延迟）还是 "sync"（寄存器输出，延迟一拍）
  - handshake：无握手 "none"，req/ack 握手 "req_ack"，valid/ready 握手 "valid_ready"
  - reset：复位描述，如 "active_low_async"（低电平异步）或 "active_high_sync"
  - clock_edge：触发边沿，通常 "posedge"

canonical_tests（至少 3 条，所有模块都应填）：
  - 覆盖边界值：溢出、符号扩展、非法操作码、边界地址等
  - inputs 和 expected 中的数值用十六进制字符串（如 "0xFFFFFFFF"）或整数
  - RTL Engineer 和 VE 都会看到这份测试向量，确保双方对预期行为的理解一致
"""


def _submit_spec(args: dict[str, Any], context: dict[str, Any]) -> str:
    """将规格直接写入 state/spec.json。"""
    run_dir: Path = context["run_dir"]
    spec_path = run_dir / "state" / "spec.json"
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    spec_path.write_text(json.dumps(args, ensure_ascii=False, indent=2), encoding="utf-8")
    return "规格已提交"


class ArchitectAgent(BaseAgent):
    """提取结构化规格，通过工具调用直接写入文件，避免 JSON 文本解析。"""

    def __init__(self, llm: LLMAdapter, bus: MessageBus) -> None:
        super().__init__(llm, bus, tools={"submit_spec": _submit_spec})

    @property
    def role_name(self) -> str:
        return "architect"

    @property
    def system_prompt(self) -> str:
        return _SYSTEM

    @property
    def tool_definitions(self) -> list[ToolDefinition]:
        port_schema = {
            "type": "object",
            "properties": {
                "name":      {"type": "string"},
                "direction": {"type": "string", "enum": ["input", "output", "inout"]},
                "width":     {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["name", "direction", "width"],
        }
        test_schema = {
            "type": "object",
            "properties": {
                "desc":     {"type": "string"},
                "inputs":   {"type": "object"},
                "expected": {"type": "object"},
            },
            "required": ["desc", "inputs", "expected"],
        }
        return [
            ToolDefinition(
                name="submit_spec",
                description="提交提取完成的结构化模块规格（含编码契约与测试向量）",
                input_schema={
                    "type": "object",
                    "properties": {
                        "target_name":        {"type": "string", "description": "模块名（小写_下划线）"},
                        "target_kind":        {"type": "string", "description": "alu|register_file|instruction_decoder|immediate_generator|controller_fsm|load_store_unit|counter|rv32i_core_single_cycle|custom"},
                        "module_type":        {"type": "string", "enum": ["combinational", "sequential"]},
                        "abstraction_level":  {"type": "string"},
                        "ports":              {"type": "array", "items": port_schema},
                        "state_elements":     {"type": "array", "items": {"type": "string"}},
                        "function_points":    {"type": "array", "items": {"type": "string"}},
                        "constraints":        {"type": "array", "items": {"type": "string"}},
                        "timing_reset":       {"type": "array", "items": {"type": "string"}},
                        "verification_goals": {"type": "array", "items": {"type": "string"}},
                        "negative_cases":     {"type": "array", "items": {"type": "string"}},
                        "coverage_points":    {"type": "array", "items": {"type": "string"}},
                        "illegal_cases":      {"type": "array", "items": {"type": "string"}},
                        "feature_description":{"type": "string"},
                        "confidence":         {"type": "number"},
                        "submodules":         {"type": "array", "items": {"type": "string"}},
                        # 契约字段
                        "encoding": {
                            "type": "object",
                            "description": "控制信号名到 Verilog 字面量的映射，RTL 与 testbench 共用",
                            "additionalProperties": {"type": "string"},
                        },
                        "interface_protocol": {
                            "type": "object",
                            "description": "时序与握手约定",
                            "properties": {
                                "memory_read": {"type": "string", "enum": ["async", "sync"]},
                                "handshake":   {"type": "string", "enum": ["none", "req_ack", "valid_ready"]},
                                "reset":       {"type": "string"},
                                "clock_edge":  {"type": "string"},
                            },
                        },
                        "canonical_tests": {
                            "type": "array",
                            "description": "3-5 条含精确期望值的测试向量",
                            "items": test_schema,
                        },
                    },
                    "required": [
                        "target_name", "target_kind", "module_type",
                        "ports", "function_points", "confidence",
                    ],
                },
            )
        ]

    def run(self, task: dict[str, Any]) -> AgentResult:
        spec_text = task.get("spec_text", "")
        module_name_hint = task.get("module_name_hint", "")
        run_dir: Path = task["run_dir"]

        context = {"run_dir": run_dir}

        prompt = f"""用户提供的自然语言规格：
---
{spec_text}
---
模块名称提示（可能为空）：{module_name_hint}

请分析规格，提取所有字段，然后调用 submit_spec 提交。
重要：encoding、interface_protocol、canonical_tests 三个契约字段是本次新增的必填内容，
RTL Engineer 和 VE 都依赖这些字段保持实现一致，请认真填写。若规格不足请降低 confidence。"""

        try:
            _text, tool_names, llm_calls, _ = self._run_tool_loop(
                initial_prompt=prompt,
                context=context,
                max_iter=2,
                max_tokens=4096,
                llm_max_retries=1,
                stop_after_successful_tools={"submit_spec"},
            )

            spec_path = run_dir / "state" / "spec.json"
            if "submit_spec" not in tool_names or not spec_path.exists():
                return AgentResult(
                    role=self.role_name,
                    success=False,
                    output={},
                    error="submit_spec 未被调用或文件未写入",
                )

            spec_dict = json.loads(spec_path.read_text(encoding="utf-8"))
            self._emit("spec.extracted", {"spec": spec_dict, "source": "llm"})
            return AgentResult(
                role=self.role_name,
                success=bool(spec_dict),
                output=spec_dict,
                reasoning=f"通过 {llm_calls} 次 LLM 调用完成规格提取",
                tool_calls_made=tool_names,
                llm_calls=llm_calls,
            )
        except Exception as exc:
            return AgentResult(
                role=self.role_name,
                success=False,
                output={},
                error=str(exc),
            )
