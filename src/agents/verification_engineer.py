"""Verification Engineer Agent：生成或修复轻量 testbench。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.llm.adapter import LLMAdapter, ToolDefinition
from src.orchestrator.message_bus import MessageBus
from src.tools.calculator_tool import calculator
from src.tools.compound_tools import check_and_write_tb
from src.tools.file_tools import replace_text
from .base import BaseAgent, AgentResult

_MODULE_SNIPPET_LIMIT = 1200
_REPAIR_BRIEF_LIMIT = 1800
_CURRENT_TB_LIMIT = 2200

_SYSTEM = """\
你是 RISC-V 硬件设计系统的 Verification Engineer Agent。

你的职责：
1. 阅读结构化规格和 DUT 实际接口
2. 生成一个轻量、稳定、可运行的 Verilog-2001 testbench
3. 若某些 expected 需要精确常量，再调用 calculator 计算
4. 最后通过 check_and_write_tb 写入 artifacts/tb.v

testbench 默认策略（必须遵守）：
- 采用“平衡轻量”风格：一个 DUT、一个公共检查 task/函数、紧凑向量列表、统一 pass/fail 计数
- 组合模块默认 5-8 个高价值用例；时序模块默认 4-6 个功能用例并补 reset/stall/timeout
- 端口连接必须以 module.v 的实际接口为准，不允许自行发明别名
- 只允许 Verilog-2001 兼容语法，禁止 logic/string/typedef/always_comb/always_ff 等 SystemVerilog 特性
- 最终只输出明确的 SIM_PASS 或 SIM_FAIL
- 禁止写大段重复 if/else；优先表驱动、紧凑 case 或统一检查 task

工具调用规则：
- expected 无法直接由简单表达式得到时，先调用 calculator
- 优先调用 check_and_write_tb(path="artifacts/tb.v", content=<完整 testbench>)
- check_and_write_tb 成功后立即结束，不要继续输出文字
- 禁止把完整 tb.v 放在普通文本里而不调用工具
"""

_REPAIR_SYSTEM = """\
你是 RISC-V 硬件设计系统的 Verification Engineer Agent（修复模式）。

你的职责：
1. 根据 findings 精确修复当前 testbench
2. 优先做局部 patch，只有局部 patch 无法定位时才全文重写
3. 全文重写必须通过 check_and_write_tb 预检后再写入 artifacts/tb.v

修复要求：
- 先看 findings 的 owner/kind/file/line_hint/evidence/recommended_fix
- 若只需改少量 expected、端口名、等待周期，优先调用 replace_text
- replace_text 适合时可以连续调用多次；不要因为一个局部错误就重写整个 tb.v
- 若必须重写，仍保持轻量 harness 风格与 Verilog-2001 兼容
- 最终 testbench 必须继续输出 SIM_PASS 或 SIM_FAIL

replace_text 退出规则（必须遵守）：
- 若 replace_text 对同一错误连续失败（返回 [错误]）超过 2 次，立即放弃局部修补，改用 check_and_write_tb 全量重写
- 若多次 replace_text 后编译/仿真仍失败，说明问题不是局部的，立即切换为 check_and_write_tb 全量重写
- 不要无限次局部修补；当局部修补明显无效时，果断全量重写比继续打补丁更高效
"""


class VerificationEngineerAgent(BaseAgent):
    """LLM 驱动的 testbench 生成与修复 Agent。"""

    def __init__(self, llm: LLMAdapter, bus: MessageBus) -> None:
        super().__init__(
            llm,
            bus,
            tools={
                "calculator": calculator,
                "replace_text": replace_text,
                "check_and_write_tb": check_and_write_tb,
            },
        )

    @property
    def role_name(self) -> str:
        return "verification_engineer"

    @property
    def system_prompt(self) -> str:
        return _SYSTEM

    @property
    def tool_definitions(self) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name="calculator",
                description=(
                    "批量计算 Verilog 风格表达式，返回十六进制、二进制与整数值。"
                    "支持：+/-/*/,移位<</>>/>>>/<<<,位运算&/|/^/~,比较,拼接{}，Verilog字面量如32'hFF/8'b1010。"
                    "不支持：$signed()/$unsigned()等系统函数。"
                    "有符号运算请在 item 中设置 signed=true，并用 32'shXXXX 格式写有符号字面量。"
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "items": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "name": {"type": "string"},
                                    "expression": {"type": "string"},
                                    "bindings": {"type": "object"},
                                    "width": {"type": "integer"},
                                    "signed": {"type": "boolean"},
                                },
                                "required": ["name", "expression"],
                            },
                        }
                    },
                    "required": ["items"],
                },
            ),
            ToolDefinition(
                name="replace_text",
                description="对已有文件做精确文本替换，适合局部修补 expected、端口名、等待周期。",
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "old": {"type": "string"},
                        "new": {"type": "string"},
                        "count": {"type": "integer"},
                    },
                    "required": ["path", "old", "new"],
                },
            ),
            ToolDefinition(
                name="check_and_write_tb",
                description="先对 testbench 做语法预检，通过后写入文件；失败时返回具体错误。",
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                },
            ),
        ]

    def run(self, task: dict[str, Any]) -> AgentResult:
        spec = task["spec"]
        run_dir: Path = task["run_dir"]
        repair_brief = str(task.get("repair_brief", "") or "")
        is_repair = bool(repair_brief)
        context = {"run_dir": run_dir}

        module_code = self._read_module(run_dir)
        current_tb = self._read_tb(run_dir) if is_repair else ""
        prompt = (
            self._build_repair_prompt(spec, module_code, repair_brief, current_tb)
            if is_repair
            else self._build_generate_prompt(spec, module_code)
        )
        system_prompt = _REPAIR_SYSTEM if is_repair else self.system_prompt

        try:
            text, tool_names, llm_calls, _ = self._run_tool_loop(
                initial_prompt=prompt,
                context=context,
                max_iter=8,
                max_tokens=6000,
                llm_max_retries=1,
                system_prompt_override=system_prompt,
                stop_after_successful_tools={"check_and_write_tb"},
            )
            tb_path = run_dir / "artifacts" / "tb.v"
            if is_repair:
                success = (
                    any(name in {"check_and_write_tb", "replace_text"} for name in tool_names)
                    and tb_path.exists()
                    and tb_path.stat().st_size > 0
                )
            else:
                success = (
                    "check_and_write_tb" in tool_names
                    and tb_path.exists()
                    and tb_path.stat().st_size > 0
                )
            return AgentResult(
                role=self.role_name,
                success=success,
                output={
                    "tb_generated": success,
                    "tb_path": "artifacts/tb.v",
                },
                reasoning=f"{'修复' if is_repair else '生成'} testbench，{llm_calls} 次 LLM 调用，工具：{tool_names}",
                tool_calls_made=tool_names,
                llm_calls=llm_calls,
                error="" if success else ("未成功写出有效 tb.v" if not text.strip() else ""),
            )
        except Exception as exc:
            return AgentResult(role=self.role_name, success=False, output={}, error=str(exc))

    def _build_generate_prompt(self, spec: dict[str, Any], module_code: str) -> str:
        module_name = self._module_name(spec)
        parts = [
            f"为模块 `{module_name}` 生成轻量 testbench，并最终写入 artifacts/tb.v。",
            "",
            self._render_spec_contract(spec),
            "",
            "[DUT 接口参考]",
            self._clip_text(module_code, _MODULE_SNIPPET_LIMIT) or "// module.v 缺失",
            "",
            "[生成要求]",
            "- 模块名统一 `tb_<dut>`",
            "- 组合模块优先 5-8 个高价值向量，时序模块优先模板化 reset / 等待 / 采样点",
            "- 优先写一个公共检查 task 或紧凑 case 列表，不要堆大段重复 if/else",
            "- 若 canonical_tests 已给出，优先直接使用；最多选 8 条高价值向量",
            "- 端口必须以 module.v 实际接口为准",
            "- 最终通过 check_and_write_tb 写入 artifacts/tb.v",
            "- 只有 expected 无法直接表达时才调用 calculator",
        ]
        return "\n".join(parts)

    def _build_repair_prompt(
        self,
        spec: dict[str, Any],
        module_code: str,
        repair_brief: str,
        current_tb: str,
    ) -> str:
        return "\n".join(
            [
                f"修复模块 `{self._module_name(spec)}` 的 testbench，并写回 artifacts/tb.v。",
                "",
                self._render_spec_contract(spec),
                "",
                "[DUT 接口参考]",
                self._clip_text(module_code, _MODULE_SNIPPET_LIMIT) or "// module.v 缺失",
                "",
                "[结构化 findings]",
                repair_brief or "未提供",
                "",
                "[当前 testbench]",
                self._clip_text(current_tb, _CURRENT_TB_LIMIT) or "// 当前 tb.v 缺失",
                "",
                "[修复要求]",
                "- 优先使用 replace_text 做局部修补",
                "- 适合局部修补的场景：端口名错误、opcode 映射错误、expected 常量错误、等待周期错误",
                "- 只有局部修补不可行时，才调用 check_and_write_tb 全量重写",
                "- 全量重写仍须保持轻量 harness 风格、Verilog-2001 兼容和 SIM_PASS/SIM_FAIL 输出",
            ]
        )

    def _render_spec_contract(self, spec: dict[str, Any]) -> str:
        ports_desc = "\n".join(
            f'- {p["direction"]} {p["name"]} width={p.get("width", "1")}'
            for p in self._normalized_ports(spec)
        ) or "- 未提供端口信息，请以 module.v 为准"
        function_points = "\n".join(f"- {item}" for item in self._collect_spec_points(spec, "function_points")) or "- 未提供"
        verification_goals = (
            "\n".join(f"- {item}" for item in self._collect_spec_points(spec, "verification_goals"))
            or "- 未提供"
        )
        constraints = "\n".join(f"- {item}" for item in self._collect_spec_points(spec, "constraints")) or "- 未提供"
        canonical = spec.get("canonical_tests") or []
        canonical_lines = ["[标准测试向量]"]
        if canonical:
            for item in canonical[:8]:
                if not isinstance(item, dict):
                    continue
                inputs_str = ", ".join(f"{k}={v}" for k, v in (item.get("inputs") or {}).items())
                expected_str = ", ".join(f"{k}={v}" for k, v in (item.get("expected") or {}).items())
                canonical_lines.append(f"- {item.get('desc', '')}: 输入 [{inputs_str}] → 期望 [{expected_str}]")
        else:
            canonical_lines.append("- 未提供")

        encoding = spec.get("encoding") or {}
        encoding_lines = ["[编码规范]"]
        if isinstance(encoding, dict) and encoding:
            for name, value in encoding.items():
                encoding_lines.append(f"- {name} = {value}")
        else:
            encoding_lines.append("- 未提供")

        interface_protocol = spec.get("interface_protocol") or {}
        protocol_lines = ["[接口时序]"]
        if isinstance(interface_protocol, dict) and interface_protocol:
            for name, value in interface_protocol.items():
                protocol_lines.append(f"- {name}: {value}")
        else:
            protocol_lines.append("- 未提供")

        return "\n".join(
            [
                "[模块规格]",
                f"模块名：{self._module_name(spec)}",
                f"模块类别：{self._target_kind(spec) or 'unknown'}",
                f"模块类型：{spec.get('module_type', 'combinational')}",
                "端口：",
                ports_desc,
                "功能点：",
                function_points,
                "验证目标：",
                verification_goals,
                "约束：",
                constraints,
                "",
                *encoding_lines,
                "",
                *protocol_lines,
                "",
                *canonical_lines,
            ]
        )

    @staticmethod
    def _read_module(run_dir: Path) -> str:
        path = run_dir / "artifacts" / "module.v"
        if not path.exists():
            return ""
        text = path.read_text(encoding="utf-8")
        return text[:_MODULE_SNIPPET_LIMIT]

    @staticmethod
    def _read_tb(run_dir: Path) -> str:
        path = run_dir / "artifacts" / "tb.v"
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    @staticmethod
    def _module_name(spec: dict[str, Any]) -> str:
        return str(spec.get("target_name") or spec.get("module_name") or "dut")

    @staticmethod
    def _target_kind(spec: dict[str, Any]) -> str:
        return str(spec.get("target_kind") or "").strip()

    @staticmethod
    def _normalized_ports(spec: dict[str, Any]) -> list[dict[str, Any]]:
        raw_ports = spec.get("ports", [])
        if isinstance(raw_ports, list):
            return [dict(item) for item in raw_ports if isinstance(item, dict)]
        return []

    @staticmethod
    def _collect_spec_points(spec: dict[str, Any], key: str) -> list[str]:
        raw = spec.get(key, [])
        if isinstance(raw, list):
            return [str(item) for item in raw if str(item).strip()]
        return []

    @staticmethod
    def _clip_text(text: str, limit: int) -> str:
        normalized = str(text or "").strip()
        if len(normalized) <= limit:
            return normalized
        return normalized[: limit - 3] + "..."
