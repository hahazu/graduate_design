"""Verification Engineer Agent 的 testbench 生成测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.agents.verification_engineer import VerificationEngineerAgent
from src.llm.adapter import ToolUseBlock
from src.orchestrator.message_bus import MessageBus


def _alu_spec() -> dict[str, object]:
    return {
        "target_name": "alu_unit",
        "target_kind": "alu",
        "module_type": "combinational",
        "ports": [
            {"name": "a", "direction": "input", "width": "8"},
            {"name": "b", "direction": "input", "width": "8"},
            {"name": "op", "direction": "input", "width": "4"},
            {"name": "result", "direction": "output", "width": "8"},
            {"name": "zero", "direction": "output", "width": "1"},
        ],
        "function_points": ["加法", "异或", "默认清零"],
        "verification_goals": ["验证最小组合逻辑路径"],
        "constraints": ["组合逻辑模块"],
    }


def _tb_text() -> str:
    return """`timescale 1ns/1ps
module tb_alu_unit;
    reg [7:0] a;
    reg [7:0] b;
    reg [3:0] op;
    wire [7:0] result;
    wire zero;
    integer fail_count;

    alu_unit dut (
        .a(a),
        .b(b),
        .op(op),
        .result(result),
        .zero(zero)
    );

    initial begin
        fail_count = 0;
        a = 8'h01;
        b = 8'h02;
        op = 4'h0;
        #1;
        if (result !== 8'h03 || zero !== 1'b0) begin
            fail_count = fail_count + 1;
            $display("SIM_FAIL(%0d)", fail_count);
        end else begin
            $display("SIM_PASS");
        end
    end
endmodule
"""


class _ToolLLM:
    """按轮次返回固定工具调用。"""

    def __init__(self, rounds: list[list[ToolUseBlock]]) -> None:
        self.rounds = rounds
        self.calls = 0
        self.messages: list[list[dict[str, object]]] = []
        self.system_prompts: list[str] = []

    def generate_with_tools(self, system_prompt, messages, tools, max_tokens, **kwargs):  # noqa: ANN001
        del tools, max_tokens, kwargs
        self.system_prompts.append(system_prompt)
        self.messages.append(messages)
        tool_calls = self.rounds[self.calls] if self.calls < len(self.rounds) else []
        self.calls += 1
        return type("Response", (), {"text": "", "tool_calls": tool_calls})()


class VerificationEngineerTestCase(unittest.TestCase):
    """验证 testbench 生成与修复路径。"""

    @staticmethod
    def _module_text() -> str:
        return (
            "module alu_unit(input [7:0] a, input [7:0] b, input [3:0] op, "
            "output [7:0] result, output zero);"
            " assign result = a + b; assign zero = (result == 0); endmodule\n"
        )

    def test_run_writes_tb_v_via_check_and_write_tb(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            (run_dir / "state").mkdir(parents=True, exist_ok=True)
            (run_dir / "artifacts").mkdir(parents=True, exist_ok=True)
            (run_dir / "artifacts" / "module.v").write_text(self._module_text(), encoding="utf-8")

            llm = _ToolLLM(
                [
                    [
                        ToolUseBlock(
                            tool_use_id="tool-1",
                            name="calculator",
                            input={
                                "items": [
                                    {
                                        "name": "add_result",
                                        "expression": "8'h01 + 8'h02",
                                        "width": 8,
                                        "signed": False,
                                    }
                                ]
                            },
                        ),
                        ToolUseBlock(
                            tool_use_id="tool-2",
                            name="check_and_write_tb",
                            input={"path": "artifacts/tb.v", "content": _tb_text()},
                        ),
                    ]
                ]
            )
            agent = VerificationEngineerAgent(llm, MessageBus())

            result = agent.run({"spec": _alu_spec(), "run_dir": run_dir})

            self.assertTrue(result.success)
            self.assertTrue(result.output["tb_generated"])
            self.assertEqual(result.output["tb_path"], "artifacts/tb.v")
            self.assertIn("calculator", result.tool_calls_made)
            self.assertIn("check_and_write_tb", result.tool_calls_made)
            self.assertTrue((run_dir / "artifacts" / "tb.v").exists())

    def test_run_fails_when_tb_file_is_not_written(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            (run_dir / "state").mkdir(parents=True, exist_ok=True)
            (run_dir / "artifacts").mkdir(parents=True, exist_ok=True)
            (run_dir / "artifacts" / "module.v").write_text(self._module_text(), encoding="utf-8")

            llm = _ToolLLM(
                [
                    [
                        ToolUseBlock(
                            tool_use_id="tool-1",
                            name="calculator",
                            input={
                                "items": [
                                    {
                                        "name": "add_result",
                                        "expression": "8'h01 + 8'h02",
                                        "width": 8,
                                        "signed": False,
                                    }
                                ]
                            },
                        )
                    ],
                    [],
                ]
            )
            agent = VerificationEngineerAgent(llm, MessageBus())

            result = agent.run({"spec": _alu_spec(), "run_dir": run_dir})

            self.assertFalse(result.success)
            self.assertFalse((run_dir / "artifacts" / "tb.v").exists())

    def test_repair_mode_passes_repair_brief_into_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            (run_dir / "state").mkdir(parents=True, exist_ok=True)
            (run_dir / "artifacts").mkdir(parents=True, exist_ok=True)
            (run_dir / "artifacts" / "module.v").write_text(self._module_text(), encoding="utf-8")
            (run_dir / "artifacts" / "tb.v").write_text(_tb_text(), encoding="utf-8")

            llm = _ToolLLM(
                [
                    [
                        ToolUseBlock(
                            tool_use_id="tool-1",
                            name="check_and_write_tb",
                            input={"path": "artifacts/tb.v", "content": _tb_text()},
                        )
                    ]
                ]
            )
            agent = VerificationEngineerAgent(llm, MessageBus())
            repair_brief = (
                '{"failure_class":"testbench_缺陷","root_cause":"expected 算错",'
                '"primary_owner":"ve","primary_kind":"tb_expected","rerun_plan":"patch_tb_only",'
                '"findings":[{"owner":"ve","kind":"tb_expected","file":"artifacts/tb.v",'
                '"line_hint":"18","evidence":"expected 写错","recommended_fix":"只改 expected 常量","suggested_tool":"replace_text"}]}'
            )

            result = agent.run({"spec": _alu_spec(), "run_dir": run_dir, "repair_brief": repair_brief})

            self.assertTrue(result.success)
            self.assertIn("expected 算错", str(llm.messages[0][0]["content"]))
            self.assertIn("replace_text", str(llm.messages[0][0]["content"]))
            self.assertIn("修复模式", llm.system_prompts[0])


if __name__ == "__main__":
    unittest.main()
