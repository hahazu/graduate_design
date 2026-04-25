"""RTL Engineer Agent：基于 LLM 生成和修复 Verilog RTL。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.llm.adapter import LLMAdapter, ToolDefinition
from src.orchestrator.message_bus import MessageBus
from src.tools.compound_tools import check_and_write
from src.tools.file_tools import replace_text
from .base import BaseAgent, AgentResult

_SYSTEM = """\
你是 RISC-V 硬件设计系统的 RTL Engineer Agent。

你的职责：
1. 阅读结构化规格（StructuredSpec JSON）
2. 生成完整、可综合的 RTL 代码
3. 调用 check_and_write 写入 artifacts/module.v；工具会自动做语法检查

设计约束（必须遵守）：
- 端口必须与规格完全对应（名称、宽度、方向）
- 必须有 default 分支，避免组合逻辑遗漏
- 时序逻辑使用 always_ff @(posedge clk)
- 组合逻辑使用 always_comb
- 不允许使用不可综合结构
- 代码完整，不得有占位符注释

工具调用规则：
- 直接调用 check_and_write(path="artifacts/module.v", content=<完整代码>)
- 语法失败时根据错误修复后重试
- check_and_write 成功后立即结束，不要继续输出文字
"""

_REPAIR_SYSTEM = """\
你是 RISC-V 硬件设计系统的 RTL Engineer Agent（修复模式）。

修复要求：
- 先看 findings 与当前 RTL，优先局部修补
- 若只需改少量端口、分支或表达式，优先调用 replace_text
- 只有局部 patch 不可行时，才调用 check_and_write 全量重写
- 全量重写后必须通过语法预检再写回 artifacts/module.v
"""


class RTLEngineerAgent(BaseAgent):
    """LLM 驱动的 RTL 生成与修复。"""

    _REPAIR_BRIEF_LIMIT = 1600
    _CURRENT_RTL_LIMIT = 4000

    def __init__(self, llm: LLMAdapter, bus: MessageBus) -> None:
        super().__init__(
            llm,
            bus,
            tools={
                "replace_text": replace_text,
                "check_and_write": check_and_write,
            },
        )

    @property
    def role_name(self) -> str:
        return "rtl_engineer"

    @property
    def system_prompt(self) -> str:
        return _SYSTEM

    @property
    def tool_definitions(self) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name="replace_text",
                description="对现有 RTL 做精确文本替换，适合局部修补接口或逻辑分支。",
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
                name="check_and_write",
                description="对 Verilog 代码做语法检查；通过则写入文件，失败则返回编译错误。",
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "相对于 run_dir 的路径，例如 artifacts/module.v",
                        },
                        "content": {"type": "string", "description": "完整的 Verilog 代码"},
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

        if is_repair:
            current_rtl = self._read_current_rtl(run_dir)
            prompt = self._build_repair_prompt(spec, repair_brief, current_rtl)
            system_prompt = _REPAIR_SYSTEM
        else:
            prompt = self._build_generate_prompt(spec)
            system_prompt = self.system_prompt

        try:
            text, tool_names, llm_calls, _ = self._run_tool_loop(
                initial_prompt=prompt,
                context=context,
                max_iter=6,
                max_tokens=6000,
                llm_max_retries=1,
                system_prompt_override=system_prompt,
                stop_after_successful_tools={"check_and_write"},
            )

            module_path = run_dir / "artifacts" / "module.v"
            success = (
                any(name in {"check_and_write", "replace_text"} for name in tool_names)
                and module_path.exists()
                and module_path.stat().st_size > 0
            )
            self._emit(
                "rtl.drafted",
                {
                    "success": success,
                    "path": "artifacts/module.v",
                    "is_repair": is_repair,
                },
            )
            return AgentResult(
                role=self.role_name,
                success=success,
                output={"module_path": "artifacts/module.v"},
                reasoning=f"{'修复' if is_repair else '生成'} RTL，{llm_calls} 次 LLM 调用，工具：{tool_names}",
                tool_calls_made=tool_names,
                llm_calls=llm_calls,
                error="" if success else ("未成功写出有效 module.v" if not text.strip() else ""),
            )
        except Exception as exc:
            return AgentResult(role=self.role_name, success=False, output={}, error=str(exc))

    @staticmethod
    def _format_encoding_hint(spec: dict[str, Any]) -> str:
        encoding = spec.get("encoding") or {}
        if not encoding:
            return ""
        lines = ["【重要】控制信号编码规范（RTL 与 testbench 必须保持一致）："]
        for name, value in encoding.items():
            lines.append(f"  {name} = {value}")
        return "\n".join(lines)

    def _build_generate_prompt(self, spec: dict[str, Any]) -> str:
        ports_desc = "\n".join(
            f"  - {p['name']} ({p['direction']}, {p.get('width', '1')} bit): {p.get('description', '')}"
            for p in spec.get("ports", [])
        )
        target_kind = spec.get("target_kind", "unknown")
        encoding_hint = self._format_encoding_hint(spec)
        extra = f"\n{encoding_hint}\n" if encoding_hint else ""
        return f"""根据以下结构化规格生成完整 RTL：
{extra}
模块名：{spec.get("target_name", spec.get("module_name", "unknown"))}
类型：{target_kind} ({spec.get("module_type", "combinational")})
功能点：{", ".join(spec.get("function_points", []))}
端口列表：
{ports_desc}
约束：{", ".join(spec.get("constraints", []))}
验证目标：{", ".join(spec.get("verification_goals", []))}

步骤：
1. 生成完整 RTL
2. 调用 check_and_write(path="artifacts/module.v", content=<代码>)
3. check_and_write 成功后立即结束"""

    def _build_repair_prompt(self, spec: dict[str, Any], repair_brief: str, current_rtl: str) -> str:
        encoding_hint = self._format_encoding_hint(spec)
        encoding_section = f"\n【编码规范】\n{encoding_hint}\n" if encoding_hint else ""
        return f"""修复以下 RTL 代码：
{encoding_section}
【结构化 findings】
{self._clip_prompt_block(repair_brief, self._REPAIR_BRIEF_LIMIT)}

【当前 RTL 代码】
```verilog
{self._clip_prompt_block(current_rtl, self._CURRENT_RTL_LIMIT)}
```

【目标规格摘要】
模块：{spec.get("target_name", "unknown")}，类型：{spec.get("target_kind", "unknown")}
功能点：{", ".join(spec.get("function_points", []))}

【修复策略】
1. 优先使用 replace_text 做局部修补
2. 若局部 patch 不可行，才调用 check_and_write(path="artifacts/module.v", content=<完整代码>)
3. 成功后立即结束"""

    @staticmethod
    def _read_current_rtl(run_dir: Path) -> str:
        module_path = run_dir / "artifacts" / "module.v"
        if not module_path.exists():
            return ""
        return module_path.read_text(encoding="utf-8")

    @staticmethod
    def _clip_prompt_block(text: str, limit: int) -> str:
        normalized = (text or "").strip()
        if len(normalized) <= limit:
            return normalized
        return normalized[:limit] + "\n...<已截断>"
