"""工作流主线测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.agents.base import AgentResult
from src.orchestrator.progress import CLIProgressReporter
from src.orchestrator.workflow import WorkflowOrchestrator


class _NoopLLM:
    """避免测试依赖真实模型配置。"""

    @staticmethod
    def require_available() -> None:
        return None


class _BlockedArchitectAgent:
    def __init__(self, llm, bus) -> None:
        del llm, bus

    def run(self, task):
        del task
        return AgentResult(
            role="architect",
            success=True,
            output={
                "target_name": "blocked_module",
                "target_kind": "custom",
                "module_type": "combinational",
                "ports": [],
                "function_points": ["unknown"],
                "verification_goals": ["unknown"],
                "constraints": ["规格不足，需要进一步澄清"],
                "confidence": 0.3,
            },
        )


class _HealthyArchitectAgent:
    def __init__(self, llm, bus) -> None:
        del llm, bus

    def run(self, task):
        del task
        return AgentResult(
            role="architect",
            success=True,
            output={
                "target_name": "alu_unit",
                "target_kind": "alu",
                "module_type": "combinational",
                "ports": [],
                "function_points": ["ADD"],
                "verification_goals": ["验证加法"],
                "constraints": [],
                "confidence": 0.95,
            },
        )


class _RawArchitectAgent:
    def __init__(self, llm, bus) -> None:
        del llm, bus

    def run(self, task):
        del task
        return AgentResult(
            role="architect",
            success=True,
            output={
                "target_name": "register_file",
                "target_kind": "register_file",
                "module_type": "sequential",
                "ports": [
                    {"name": "clk", "direction": "input", "width": "1"},
                    {"name": "rst_n", "direction": "input", "width": "1"},
                    {"name": "rd_data", "direction": "output", "width": "32"},
                ],
                "function_points": ["同步写回", "x0 恒为 0"],
                "timing_reset": ["posedge clk", "低有效复位清零"],
                "negative_cases": ["写地址越界时忽略"],
                "illegal_cases": ["非法写使能组合不得写寄存器"],
                "verification_goals": ["验证复位与写后读"],
                "confidence": 0.9,
            },
        )


class _ExplodingArchitectAgent:
    def __init__(self, llm, bus) -> None:
        del llm, bus

    def run(self, task):
        del task
        raise RuntimeError("architect boom")


class _RTLEngineerAgent:
    calls = 0

    def __init__(self, llm, bus) -> None:
        del llm, bus

    def run(self, task):
        type(self).calls += 1
        module_path = task["run_dir"] / "artifacts" / "module.v"
        module_path.parent.mkdir(parents=True, exist_ok=True)
        module_path.write_text(
            "module alu_unit(input [7:0] a, input [7:0] b, input [3:0] op, output [7:0] result, output zero); "
            "assign result = a + b; assign zero = (result == 0); endmodule\n",
            encoding="utf-8",
        )
        return AgentResult(role="rtl_engineer", success=True, output={"module_path": str(module_path)})


class _BrokenRTLEngineerSyntaxAgent:
    def __init__(self, llm, bus) -> None:
        del llm, bus

    def run(self, task):
        module_path = task["run_dir"] / "artifacts" / "module.v"
        module_path.parent.mkdir(parents=True, exist_ok=True)
        module_path.write_text("module alu_unit(input a, output y\nassign y = a;\n", encoding="utf-8")
        return AgentResult(role="rtl_engineer", success=True, output={"module_path": str(module_path)})


class _BrokenVerificationAgent:
    def __init__(self, llm, bus) -> None:
        del llm, bus

    def run(self, task):
        del task
        return AgentResult(
            role="verification_engineer",
            success=False,
            output={"tb_generated": False},
            error="tb.v 未生成，验证未执行。",
        )


class _BrokenDebugReviewerAgent:
    def __init__(self, llm, bus) -> None:
        del llm, bus

    def run(self, task):
        del task
        return AgentResult(role="debug_reviewer", success=False, output={}, error="缺少可分析日志。")


class _TbVerificationAgent:
    last_task: dict[str, object] | None = None

    def __init__(self, llm, bus) -> None:
        del llm, bus

    def run(self, task):
        type(self).last_task = dict(task)
        tb_path = task["run_dir"] / "artifacts" / "tb.v"
        tb_path.parent.mkdir(parents=True, exist_ok=True)
        tb_path.write_text(
            """`timescale 1ns/1ps
module tb_alu_unit;
    reg [7:0] a;
    reg [7:0] b;
    reg [3:0] op;
    wire [7:0] result;
    wire zero;
    alu_unit dut(.a(a), .b(b), .op(op), .result(result), .zero(zero));
    initial begin
        a = 8'h01;
        b = 8'h02;
        op = 4'h0;
        #1;
        if (result !== 8'h03 || zero !== 1'b0) $display("SIM_FAIL(1)");
        else $display("SIM_PASS");
    end
endmodule
""",
            encoding="utf-8",
        )
        return AgentResult(
            role="verification_engineer",
            success=True,
            output={"tb_generated": True, "tb_path": "artifacts/tb.v"},
            llm_calls=1,
        )


def _fake_iverilog_success(_args, context):
    run_dir = context["run_dir"]
    (run_dir / "artifacts" / "sim.out").write_text("compiled", encoding="utf-8")
    (run_dir / "artifacts" / "compile.log").write_text("[iverilog rc=0] no output", encoding="utf-8")
    return "编译成功\n[iverilog rc=0] no output"


def _fake_vvp_success(_args, context):
    run_dir = context["run_dir"]
    (run_dir / "artifacts" / "sim.log").write_text("SIM_PASS", encoding="utf-8")
    return "仿真通过 ✓\nSIM_PASS"


def _fake_iverilog_tb_syntax_fail(_args, context):
    run_dir = context["run_dir"]
    log = "tb.v:12: syntax error\nI give up."
    (run_dir / "artifacts" / "compile.log").write_text(log, encoding="utf-8")
    return f"编译失败（返回码 2）\n{log}"


def _fake_iverilog_module_syntax_fail(_args, context):
    run_dir = context["run_dir"]
    log = "module.v:3: syntax error\nI give up."
    (run_dir / "artifacts" / "compile.log").write_text(log, encoding="utf-8")
    return f"编译失败（返回码 2）\n{log}"


class WorkflowTestCase(unittest.TestCase):
    """验证工作流关键状态收敛。"""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.project_root = Path(self.temp_dir.name) / "project"
        (self.project_root / "runs").mkdir(parents=True, exist_ok=True)
        self.progress_lines: list[str] = []
        self.orchestrator = WorkflowOrchestrator(
            self.project_root,
            progress_reporter=CLIProgressReporter(output=self.progress_lines.append),
        )
        self.orchestrator.llm = _NoopLLM()
        _RTLEngineerAgent.calls = 0
        _TbVerificationAgent.last_task = None

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_generate_blocks_low_confidence_spec(self) -> None:
        with patch("src.orchestrator.workflow.ArchitectAgent", _BlockedArchitectAgent):
            run_dir = self.orchestrator.generate(module_name="blocked", spec_text="实现一个模块。")

        report = json.loads((run_dir / "reports" / "run_report.json").read_text(encoding="utf-8"))
        review = json.loads((run_dir / "state" / "debug_review.json").read_text(encoding="utf-8"))
        history = json.loads((run_dir / "state" / "repair_history.json").read_text(encoding="utf-8"))

        self.assertEqual(report["status"], "spec_blocked")
        self.assertEqual(review["failure_class"], "规格阻断")
        self.assertEqual(review["primary_owner"], "workflow")
        self.assertFalse((run_dir / "artifacts" / "module.v").exists())
        self.assertEqual(history["rounds"][0]["failure_class"], "规格阻断")

    def test_generate_fails_when_verification_stage_does_not_finish(self) -> None:
        with patch("src.orchestrator.workflow.ArchitectAgent", _HealthyArchitectAgent), patch(
            "src.orchestrator.workflow.RTLEngineerAgent", _RTLEngineerAgent
        ), patch(
            "src.orchestrator.workflow.VerificationEngineerAgent", _BrokenVerificationAgent
        ), patch("src.orchestrator.workflow.DebugReviewerAgent", _BrokenDebugReviewerAgent):
            run_dir = self.orchestrator.generate(module_name="alu", spec_text="实现一个 ALU。")

        report = json.loads((run_dir / "reports" / "run_report.json").read_text(encoding="utf-8"))
        review = json.loads((run_dir / "state" / "debug_review.json").read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "verification_failed")
        self.assertEqual(report["compile_result"], "未执行")
        self.assertEqual(report["simulation_result"], "未执行")
        self.assertEqual(review["failure_class"], "验证执行失败")
        self.assertEqual(review["primary_owner"], "ve")
        self.assertEqual(review["primary_kind"], "workflow_state")
        self.assertEqual(report["rerun_plan"], "patch_tb_only")
        self.assertTrue(run_dir.name.endswith("-alu"))
        self.assertFalse((run_dir / "artifacts" / "tb.v").exists())

    def test_generate_normalizes_spec_before_passing_to_cycle(self) -> None:
        captured: dict[str, object] = {}

        def _capture_execute_cycle(run_dir, bus, spec, repair_mode, repair_brief=""):
            del run_dir, bus, repair_mode, repair_brief
            captured["spec"] = spec
            return {
                "passed": True,
                "status": "verification_passed",
                "review": {"passed": True, "failure_class": "", "termination_condition": "功能验证通过"},
            }

        with patch("src.orchestrator.workflow.ArchitectAgent", _RawArchitectAgent), patch.object(
            self.orchestrator,
            "_execute_cycle",
            side_effect=_capture_execute_cycle,
        ):
            run_dir = self.orchestrator.generate(module_name="regfile", spec_text="实现一个寄存器堆。")

        spec = captured["spec"]
        self.assertEqual(spec["module_name"], "register_file")
        self.assertEqual(spec["input_ports"][0]["name"], "clk")
        self.assertEqual(spec["output_ports"][0]["name"], "rd_data")
        written_spec = json.loads((run_dir / "state" / "spec.json").read_text(encoding="utf-8"))
        self.assertEqual(written_spec["verification_focus"], ["验证复位与写后读"])

    def test_run_verification_stage_passes_repair_brief_to_verifyagent(self) -> None:
        run_dir = self.project_root / "runs" / "20260420-120001-alu"
        for subdir in ("state", "reports", "artifacts"):
            (run_dir / subdir).mkdir(parents=True, exist_ok=True)
        (run_dir / "artifacts" / "module.v").write_text(
            "module alu_unit(input [7:0] a, input [7:0] b, input [3:0] op, output [7:0] result, output zero); endmodule\n",
            encoding="utf-8",
        )

        spec = {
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
        }
        repair_brief = json.dumps({"failure_class": "testbench_缺陷", "root_cause": "expected 算错"}, ensure_ascii=False)

        with patch("src.orchestrator.workflow.VerificationEngineerAgent", _TbVerificationAgent), patch(
            "src.orchestrator.workflow.run_iverilog", _fake_iverilog_success
        ), patch("src.orchestrator.workflow.run_vvp", _fake_vvp_success):
            result = self.orchestrator._run_verification_stage(
                run_dir=run_dir,
                bus=self.orchestrator._create_bus(run_dir),
                spec=spec,
                repair_brief=repair_brief,
            )

        self.assertTrue(result.success)
        self.assertTrue(result.output["passed"])
        self.assertEqual(_TbVerificationAgent.last_task["repair_brief"], repair_brief)
        self.assertTrue((run_dir / "artifacts" / "tb.v").exists())
        self.assertFalse((run_dir / "state" / "tb_plan.json").exists())

    def test_execute_cycle_skips_rtl_for_testbench_failure(self) -> None:
        run_dir = self.project_root / "runs" / "20260420-120101-alu"
        for subdir in ("state", "reports", "artifacts"):
            (run_dir / subdir).mkdir(parents=True, exist_ok=True)
        (run_dir / "artifacts" / "module.v").write_text(
            "module alu_unit(input [7:0] a, input [7:0] b, input [3:0] op, output [7:0] result, output zero); endmodule\n",
            encoding="utf-8",
        )
        spec = {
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
        }
        repair_brief = json.dumps({"failure_class": "testbench_缺陷"}, ensure_ascii=False)

        with patch("src.orchestrator.workflow.RTLEngineerAgent", _RTLEngineerAgent), patch(
            "src.orchestrator.workflow.VerificationEngineerAgent", _TbVerificationAgent
        ), patch("src.orchestrator.workflow.run_iverilog", _fake_iverilog_success), patch(
            "src.orchestrator.workflow.run_vvp", _fake_vvp_success
        ):
            result = self.orchestrator._execute_cycle(
                run_dir=run_dir,
                bus=self.orchestrator._create_bus(run_dir),
                spec=spec,
                repair_mode=True,
                repair_brief=repair_brief,
            )

        self.assertTrue(result["passed"])
        self.assertEqual(_RTLEngineerAgent.calls, 0)
        self.assertIn("跳过", "\n".join(self.progress_lines))

    def test_generate_auto_repairs_until_passed(self) -> None:
        with patch("src.orchestrator.workflow.ArchitectAgent", _HealthyArchitectAgent):
            side_effect = [
                {
                    "passed": False,
                    "status": "verification_failed",
                    "review": {
                        "passed": False,
                        "failure_class": "testbench_缺陷",
                        "repair_strategy": "先修 testbench",
                        "termination_condition": "初次验证失败",
                    },
                },
                {
                    "passed": True,
                    "status": "verification_passed",
                    "review": {
                        "passed": True,
                        "failure_class": "",
                        "repair_strategy": "无需修复",
                        "termination_condition": "功能验证通过",
                    },
                },
            ]
            with patch.object(self.orchestrator, "_execute_cycle", side_effect=side_effect) as execute_cycle:
                run_dir = self.orchestrator.generate(module_name="alu", spec_text="实现一个 ALU。")

        report = json.loads((run_dir / "reports" / "run_report.json").read_text(encoding="utf-8"))
        history = json.loads((run_dir / "state" / "repair_history.json").read_text(encoding="utf-8"))
        self.assertEqual(execute_cycle.call_count, 2)
        self.assertEqual(report["status"], "verification_passed")
        self.assertEqual(report["repair_rounds"], 1)
        self.assertEqual(report["failure_classification"], "")
        self.assertEqual(len(history["rounds"]), 2)

    def test_generate_writes_failure_report_even_when_architect_raises(self) -> None:
        with patch("src.orchestrator.workflow.ArchitectAgent", _ExplodingArchitectAgent):
            with self.assertRaisesRegex(RuntimeError, "architect boom"):
                self.orchestrator.generate(module_name="alu", spec_text="实现一个 ALU。")

        run_dirs = [path for path in (self.project_root / "runs").iterdir() if path.is_dir()]
        self.assertEqual(len(run_dirs), 1)
        report_path = run_dirs[0] / "reports" / "run_report.json"
        self.assertTrue(report_path.exists())
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["status"], "verification_failed")
        self.assertIn("architect", payload["termination_condition"])

    def test_execute_cycle_classifies_tb_compile_error_as_ve_owner(self) -> None:
        run_dir = self.project_root / "runs" / "20260420-120401-alu"
        for subdir in ("state", "reports", "artifacts"):
            (run_dir / subdir).mkdir(parents=True, exist_ok=True)
        (run_dir / "artifacts" / "module.v").write_text("module alu_unit; endmodule\n", encoding="utf-8")
        spec = {
            "target_name": "alu_unit",
            "target_kind": "alu",
            "module_type": "combinational",
            "ports": [],
        }

        with patch("src.orchestrator.workflow.RTLEngineerAgent", _RTLEngineerAgent), patch(
            "src.orchestrator.workflow.VerificationEngineerAgent", _TbVerificationAgent
        ), patch(
            "src.orchestrator.workflow.run_iverilog", _fake_iverilog_tb_syntax_fail
        ), patch("src.orchestrator.workflow.DebugReviewerAgent", _BrokenDebugReviewerAgent):
            result = self.orchestrator._execute_cycle(
                run_dir=run_dir,
                bus=self.orchestrator._create_bus(run_dir),
                spec=spec,
                repair_mode=False,
            )

        self.assertFalse(result["passed"])
        self.assertEqual(result["review"]["primary_owner"], "ve")
        self.assertEqual(result["review"]["primary_kind"], "tb_syntax")
        self.assertEqual(result["review"]["rerun_plan"], "patch_tb_only")

    def test_execute_cycle_classifies_module_compile_error_as_rtl_owner(self) -> None:
        run_dir = self.project_root / "runs" / "20260420-120501-alu"
        for subdir in ("state", "reports", "artifacts"):
            (run_dir / subdir).mkdir(parents=True, exist_ok=True)
        spec = {
            "target_name": "alu_unit",
            "target_kind": "alu",
            "module_type": "combinational",
            "ports": [],
        }

        with patch("src.orchestrator.workflow.RTLEngineerAgent", _BrokenRTLEngineerSyntaxAgent), patch(
            "src.orchestrator.workflow.VerificationEngineerAgent", _TbVerificationAgent
        ), patch("src.orchestrator.workflow.run_iverilog", _fake_iverilog_module_syntax_fail), patch(
            "src.orchestrator.workflow.DebugReviewerAgent", _BrokenDebugReviewerAgent
        ):
            result = self.orchestrator._execute_cycle(
                run_dir=run_dir,
                bus=self.orchestrator._create_bus(run_dir),
                spec=spec,
                repair_mode=False,
            )

        self.assertFalse(result["passed"])
        self.assertEqual(result["review"]["primary_owner"], "rtl")
        self.assertEqual(result["review"]["primary_kind"], "rtl_syntax")
        self.assertEqual(result["review"]["rerun_plan"], "patch_rtl_only")

    def test_rebuild_report_preserves_existing_report_facts(self) -> None:
        run_dir = self.project_root / "runs" / "20260420-120301-alu"
        for subdir in ("state", "reports", "artifacts"):
            (run_dir / subdir).mkdir(parents=True, exist_ok=True)
        payload = {
            "run_id": run_dir.name,
            "module_name": "alu",
            "command": "repair",
            "status": "verification_passed",
            "summary": "通过；修复轮次 2。",
            "repair_rounds": 2,
            "generated_at": "2026-04-20T12:03:01",
            "run_path": str(run_dir),
            "state_files": ["state/spec.json", "state/debug_review.json"],
            "artifact_files": ["artifacts/module.v", "artifacts/tb.v"],
            "report_files": ["reports/run_report.json", "reports/run_report.md"],
            "notes": ["测试备注"],
            "input_spec_summary": "模块：alu",
            "role_collaboration_summary": ["architect → spec.extracted"],
            "compile_result": "编译通过",
            "simulation_result": "仿真通过",
            "failure_classification": "",
            "termination_condition": "功能验证通过",
        }
        report_json_path = run_dir / "reports" / "run_report.json"
        report_json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        (run_dir / "reports" / "run_report.md").write_text("旧报告\n", encoding="utf-8")

        self.orchestrator.rebuild_report(run_id=run_dir.name, run_path=None)

        refreshed_payload = json.loads(report_json_path.read_text(encoding="utf-8"))
        markdown = (run_dir / "reports" / "run_report.md").read_text(encoding="utf-8")
        self.assertEqual(refreshed_payload, payload)
        self.assertIn("state/debug_review.json", markdown)
        self.assertIn("修复轮次：`2`", markdown)

    def test_evaluate_skips_legacy_or_incomplete_reports(self) -> None:
        current_dir = self.project_root / "runs" / "20260420-120001-alu" / "reports"
        current_dir.mkdir(parents=True, exist_ok=True)
        (current_dir / "run_report.json").write_text(
            json.dumps(
                {
                    "run_id": "20260420-120001-alu",
                    "module_name": "alu",
                    "command": "generate",
                    "status": "verification_passed",
                    "repair_rounds": 0,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        legacy_dir = self.project_root / "runs" / "20260419-000000-legacy" / "reports"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / "run_report.json").write_text(
            json.dumps(
                {
                    "run_id": "20260419-000000-legacy",
                    "module_name": "legacy",
                    "command": "report",
                    "status": "skeleton_ready",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        result_dir = self.orchestrator.evaluate()
        summary = json.loads((result_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["run_count"], 1)
        self.assertEqual(summary["pass_count"], 1)
        self.assertEqual(summary["skipped_count"], 1)


if __name__ == "__main__":
    unittest.main()
