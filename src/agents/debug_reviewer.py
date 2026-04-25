"""Debug Reviewer Agent：读取失败证据并输出结构化 findings。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.llm.adapter import LLMAdapter, ToolDefinition
from src.orchestrator.message_bus import MessageBus
from src.tools.file_tools import read_file
from .base import BaseAgent, AgentResult

_SYSTEM = """\
你是 RISC-V 硬件设计系统的 Debug Reviewer Agent。

你的职责：
1. 读取编译日志、仿真日志、RTL 代码和 testbench
2. 判断主责任方是 rtl / ve / workflow / shared
3. 产出可执行的 findings，而不是长篇散文

工具调用策略：
- 第一轮必须并行读取四个文件：
  - artifacts/compile.log
  - artifacts/sim.log
  - artifacts/module.v
  - artifacts/tb.v
- 第二轮直接输出最终 JSON，不再调用工具

最终 JSON 契约（必须是纯 JSON）：
{
  "passed": false,
  "failure_class": "语法错误 | 接口错误 | 功能错误 | testbench_缺陷 | 验证执行失败 | 规格阻断 | 未分类",
  "root_cause": "一句到两句根因描述",
  "specific_errors": ["..."],
  "repair_hints": ["..."],
  "primary_owner": "rtl | ve | workflow | shared",
  "primary_kind": "tb_syntax | tb_interface | tb_timing | tb_expected | rtl_syntax | rtl_interface | rtl_logic | workflow_state | unknown",
  "findings": [
    {
      "owner": "ve",
      "kind": "tb_interface",
      "file": "artifacts/tb.v",
      "line_hint": "23",
      "evidence": "compile.log 指出 tb.v 中实例端口名不存在",
      "recommended_fix": "把 .alu_op(alu_op) 改成 .op(op)",
      "suggested_tool": "replace_text"
    }
  ],
  "rerun_plan": "patch_tb_only | patch_rtl_only | regen_tb | regen_rtl | rerun_compile_sim_only | regen_both",
  "confidence": 0.9
}

分析原则：
- compile.log 指向 tb.v 的语法错误，直接判 ve / tb_syntax
- compile.log 指向 module.v 的语法错误，直接判 rtl / rtl_syntax
- 端口名不匹配优先判 tb_interface
- 等待周期、采样点、reset 时序不对判 tb_timing
- expected 常量、signed 结果、opcode 映射错判 tb_expected
- RTL 算法或逻辑分支本身错误判 rtl_logic
- 若在 tb_expected / tb_interface / rtl_interface 间来回打转，可判 shared
- findings.recommended_fix 必须是 patch 级指令，不要写空泛建议
- passed=true 的唯一标准是 sim.log 明确出现 SIM_PASS
"""


class DebugReviewerAgent(BaseAgent):
    """LLM 驱动的失败分析器。"""

    def __init__(self, llm: LLMAdapter, bus: MessageBus) -> None:
        super().__init__(
            llm,
            bus,
            tools={
                "read_file": read_file,
            },
        )

    @property
    def role_name(self) -> str:
        return "debug_reviewer"

    @property
    def system_prompt(self) -> str:
        return _SYSTEM

    @property
    def tool_definitions(self) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name="read_file",
                description="读取 run_dir 内文件，可读取编译/仿真日志、RTL 和 testbench。",
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "start_line": {"type": "integer"},
                        "end_line": {"type": "integer"},
                        "around_line": {"type": "integer"},
                        "max_lines": {"type": "integer"},
                        "contains": {"type": "string"},
                    },
                    "required": ["path"],
                },
            )
        ]

    def run(self, task: dict[str, Any]) -> AgentResult:
        run_dir: Path = task["run_dir"]
        spec = task.get("spec", {})
        context = {"run_dir": run_dir}

        prompt = f"""分析 RISC-V 模块的编译和仿真结果。

模块：{spec.get("target_name", "unknown")}
目标类型：{spec.get("target_kind", "unknown")}

请严格按以下流程执行：
1. 本轮并行读取 compile.log / sim.log / module.v / tb.v
2. 下一轮直接输出 findings JSON
3. 不要输出代码块外散文，也不要再调用其他工具"""

        try:
            text, tool_names, llm_calls, _ = self._run_tool_loop(
                initial_prompt=prompt,
                context=context,
                max_iter=3,
                max_tokens=3500,
                llm_max_retries=1,
            )
            review = self.llm.extract_json_object(text)
            review_path = run_dir / "state" / "debug_review.json"
            review_path.parent.mkdir(parents=True, exist_ok=True)
            review_path.write_text(
                json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            passed = bool(review.get("passed", False))
            self._emit(
                "review.completed",
                {
                    "passed": passed,
                    "failure_class": "" if passed else str(review.get("failure_class", "") or "待修复"),
                    "primary_owner": str(review.get("primary_owner", "") or ""),
                    "primary_kind": str(review.get("primary_kind", "") or ""),
                },
            )
            return AgentResult(
                role=self.role_name,
                success=review_path.exists(),
                output=review,
                reasoning=f"分析完成，{llm_calls} 次 LLM 调用，passed={passed}",
                tool_calls_made=tool_names,
                llm_calls=llm_calls,
            )
        except Exception as exc:
            return AgentResult(role=self.role_name, success=False, output={}, error=str(exc))
