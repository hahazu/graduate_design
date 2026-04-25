"""Agent 工具调用相关测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.agents.architect import ArchitectAgent
from src.llm.adapter import ToolUseBlock
from src.orchestrator.message_bus import MessageBus


class _PlainLLM:
    """提供单轮 submit_spec tool_use 的假 LLM。"""

    def generate_with_tools(self, **_kwargs):
        return type(
            "Response",
            (),
            {
                "text": "",
                "tool_calls": [
                    ToolUseBlock(
                        tool_use_id="tool-1",
                        name="submit_spec",
                        input={
                            "target_name": "alu",
                            "target_kind": "alu",
                            "module_type": "combinational",
                            "ports": [],
                            "function_points": ["ADD"],
                            "verification_goals": ["验证加法"],
                            "confidence": 0.9,
                        },
                    )
                ],
            },
        )()


class AgentToolingTestCase(unittest.TestCase):
    """验证 Agent 在无 RAG 工具模式下仍可正常工作。"""

    def test_architect_agent_extracts_spec_without_bound_tools(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir) / "run"
            run_dir.mkdir(parents=True, exist_ok=True)
            agent = ArchitectAgent(_PlainLLM(), MessageBus())
            result = agent.run(
                {
                    "spec_text": "实现一个 RV32I ALU，支持加法。",
                    "module_name_hint": "alu",
                    "run_dir": run_dir,
                }
            )

            self.assertTrue(result.success)
            self.assertEqual(result.tool_calls_made, ["submit_spec"])
            self.assertEqual(result.output["target_kind"], "alu")


if __name__ == "__main__":
    unittest.main()
