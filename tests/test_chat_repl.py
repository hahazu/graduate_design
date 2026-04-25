"""问答式 REPL 与自然语言路由测试。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.chat.repl import ChatSessionState, parse_chat_intent, run_chat_once, run_chat_repl
from src.cli import main as cli_main
from src.orchestrator.workflow import WorkflowOrchestrator


class _FakeLLM:
    @staticmethod
    def is_available() -> bool:
        return False


class _FakeOrchestrator:
    """用于 chat 层测试的轻量编排器。"""

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self.llm = _FakeLLM()
        self._counter = 0
        self._output = None

    def set_progress_output(self, output_func) -> None:
        self._output = output_func

    def describe_progress_location(self) -> str:
        return "verification_engineer / llm request"

    def _emit(self, line: str) -> None:
        if self._output is not None:
            self._output(line)

    def _make_run_dir(self, module_name: str) -> Path:
        self._counter += 1
        run_id = f"20260420-12000{self._counter}-{module_name}"
        run_dir = self.project_root / "runs" / run_id
        for subdir in ("input", "state", "artifacts", "reports"):
            (run_dir / subdir).mkdir(parents=True, exist_ok=True)
        return run_dir

    @staticmethod
    def _write_report(
        run_dir: Path,
        command: str,
        status: str,
        module_name: str,
        repair_rounds: int = 0,
    ) -> None:
        payload = {
            "run_id": run_dir.name,
            "module_name": module_name,
            "command": command,
            "status": status,
            "summary": "测试报告",
            "repair_rounds": repair_rounds,
            "generated_at": "2026-04-20T12:00:00",
            "run_path": str(run_dir),
            "state_files": [],
            "artifact_files": [],
            "report_files": ["reports/run_report.json", "reports/run_report.md"],
            "notes": [],
            "input_spec_summary": "",
            "role_collaboration_summary": [],
            "compile_result": "编译通过" if status == "verification_passed" else "未执行",
            "simulation_result": "仿真通过" if status == "verification_passed" else "未执行",
            "failure_classification": "无失败" if status == "verification_passed" else "规格阻断",
            "termination_condition": "功能验证通过" if status == "verification_passed" else "规格阻断",
        }
        (run_dir / "reports" / "run_report.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (run_dir / "reports" / "run_report.md").write_text("# report\n", encoding="utf-8")

    def generate(self, module_name: str | None, spec_text: str) -> Path:
        del spec_text
        module = module_name or "generated_module"
        self._emit("[progress] generate started")
        self._emit("[progress] architect started")
        self._emit("[progress] architect completed")
        self._emit("[progress] rtl started")
        self._emit("[progress] rtl completed")
        self._emit("[progress] verification started")
        self._emit("[progress] verification completed")
        self._emit("[progress] debug_reviewer started")
        self._emit("[progress] debug_reviewer completed")
        run_dir = self._make_run_dir(module)
        self._write_report(run_dir, "generate", "verification_passed", module)
        self._emit(f"[progress] report written path={run_dir / 'reports' / 'run_report.md'}")
        self._emit(f"[progress] generate completed status=verification_passed path={run_dir}")
        return run_dir

    def repair(self, run_id: str | None, run_path: str | None, max_rounds: int) -> Path:
        self._emit("[progress] repair started")
        if run_path:
            run_dir = Path(run_path)
        elif run_id:
            run_dir = self.project_root / "runs" / run_id
        else:
            runs = sorted((self.project_root / "runs").glob("*"))
            run_dir = runs[-1]
        module_name = run_dir.name.split("-", maxsplit=2)[-1]
        self._write_report(run_dir, "repair", "verification_passed", module_name, repair_rounds=max_rounds)
        self._emit(f"[progress] repair completed status=verification_passed path={run_dir}")
        return run_dir

    def rebuild_report(self, run_id: str | None, run_path: str | None) -> Path:
        self._emit("[progress] report started")
        if run_path:
            run_dir = Path(run_path)
            self._emit(f"[progress] report completed status=report_refreshed path={run_dir}")
            return run_dir
        if not run_id:
            raise ValueError("缺少 run_id")
        run_dir = self.project_root / "runs" / run_id
        self._emit(f"[progress] report completed status=report_refreshed path={run_dir}")
        return run_dir

    def evaluate(self, runs_dir: str | None = None) -> Path:
        del runs_dir
        self._emit("[progress] evaluate started")
        result_dir = self.project_root / "runs" / "evaluation"
        result_dir.mkdir(parents=True, exist_ok=True)
        summary = {
            "run_count": len([p for p in (self.project_root / "runs").iterdir() if p.is_dir() and p.name != "evaluation"]),
            "pass_count": 1,
            "pass_rate": 1.0,
            "average_repair_rounds": 0.0,
        }
        (result_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (result_dir / "summary.md").write_text("# summary\n", encoding="utf-8")
        self._emit("[progress] evaluate scanned valid_reports=1 skipped=0")
        self._emit(f"[progress] report written path={result_dir / 'summary.md'}")
        self._emit(f"[progress] evaluate completed status=completed path={result_dir}")
        return result_dir


class ChatReplTestCase(unittest.TestCase):
    """验证常驻 REPL、查询模式和最近一次 run 状态。"""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.project_root = Path(self.temp_dir.name) / "project"
        (self.project_root / "runs").mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_parse_chat_intent_uses_recent_run_when_requested(self) -> None:
        """会话内使用“上一次”时应命中最近 run。"""

        state = ChatSessionState(
            last_run_id="20260419-221046-rv32i_register_file",
            last_run_path="/tmp/project/runs/20260419-221046-rv32i_register_file",
        )
        intent = parse_chat_intent("修复上一次，最多 2 轮。", state)
        self.assertEqual(intent.action, "repair")
        self.assertEqual(intent.run_id, "20260419-221046-rv32i_register_file")
        self.assertEqual(intent.max_rounds, 2)

    def test_parse_chat_intent_requires_run_for_report(self) -> None:
        """report 在没有 run-id、run-path 或最近一次时应报错。"""

        with self.assertRaises(ValueError):
            parse_chat_intent("查看报告", ChatSessionState())

    def test_run_chat_once_supports_last_and_runs_commands(self) -> None:
        """基础斜杠命令应能工作。"""

        orchestrator = _FakeOrchestrator(self.project_root)
        generate_result = run_chat_once(
            query="实现一个 RV32I ALU，支持加减、与或异或和非法操作码默认清零。",
            orchestrator=orchestrator,
            project_root=self.project_root,
            session_state=ChatSessionState(),
        )
        self.assertTrue(generate_result.ok)

        state = ChatSessionState(
            last_run_id=Path(generate_result.run_dir or "").name,
            last_run_path=generate_result.run_dir,
            last_action="generate",
        )
        last_result = run_chat_once("/last", orchestrator, self.project_root, state)
        runs_result = run_chat_once("/runs", orchestrator, self.project_root, state)
        self.assertIn("运行 ID", last_result.stdout_summary)
        self.assertIn(Path(generate_result.run_dir or "").name, runs_result.stdout_summary)

    def test_chat_query_mode_generates_summary(self) -> None:
        """chat --query 应输出单轮摘要。"""

        orchestrator = _FakeOrchestrator(self.project_root)
        stdout = io.StringIO()
        with patch("src.cli.main.WorkflowOrchestrator", return_value=orchestrator):
            with patch.object(
                sys,
                "argv",
                ["main.py", "chat", "--query", "实现一个 RV32I ALU，支持加减、与或异或和非法操作码默认清零。"],
            ):
                with patch("sys.stdout", stdout):
                    exit_code = cli_main.main()
        output = stdout.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertIn("[progress] generate started", output)
        self.assertIn("[progress] verification completed", output)
        self.assertIn("生成", output)
        self.assertIn("报告", output)

    def test_chat_query_mode_evaluate_outputs_summary(self) -> None:
        """chat --query 对评测动作应输出评测摘要。"""

        orchestrator = _FakeOrchestrator(self.project_root)
        orchestrator.generate(module_name="alu", spec_text="实现一个 RV32I ALU。")
        stdout = io.StringIO()
        with patch("src.cli.main.WorkflowOrchestrator", return_value=orchestrator):
            with patch.object(sys, "argv", ["main.py", "chat", "--query", "统计当前所有运行。"]):
                with patch("sys.stdout", stdout):
                    exit_code = cli_main.main()
        output = stdout.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertIn("[progress] evaluate started", output)
        self.assertIn("[progress] evaluate scanned", output)
        self.assertIn("评测汇总", output)
        self.assertIn("通过率", output)
        self.assertTrue((self.project_root / "runs" / "evaluation" / "summary.json").exists())

    def test_repl_keeps_last_run_across_turns(self) -> None:
        """常驻 REPL 应能跨轮次记住最近一次 run。"""

        orchestrator = _FakeOrchestrator(self.project_root)
        outputs: list[str] = []
        prompts = [
            "实现一个 RV32I ALU，支持加减、与或异或和非法操作码默认清零。",
            "修复上一次，最多 2 轮。",
            "/last",
            "/exit",
        ]

        def fake_input(_prompt: str) -> str:
            return prompts.pop(0)

        exit_code = run_chat_repl(
            orchestrator=orchestrator,
            project_root=self.project_root,
            input_func=fake_input,
            output_func=outputs.append,
        )
        merged = "\n".join(outputs)
        self.assertEqual(exit_code, 0)
        self.assertIn("[progress] generate started", merged)
        self.assertIn("[progress] repair started", merged)
        self.assertIn("生成", merged)
        self.assertIn("修复", merged)
        self.assertIn("运行 ID", merged)

    def test_run_chat_once_returns_friendly_interrupt_message(self) -> None:
        class _InterruptingOrchestrator(_FakeOrchestrator):
            def generate(self, module_name: str | None, spec_text: str) -> Path:
                del module_name, spec_text
                self._emit("[progress] generate started")
                self._emit("[architect] round 1 requesting model tools=yes max_tokens=4096")
                raise KeyboardInterrupt()

        orchestrator = _InterruptingOrchestrator(self.project_root)
        outputs: list[str] = []
        result = run_chat_once(
            query="实现一个 RV32I ALU，支持加减。",
            orchestrator=orchestrator,
            project_root=self.project_root,
            session_state=ChatSessionState(),
            output_func=outputs.append,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.action, "interrupted")
        self.assertIn("执行被打断", result.stdout_summary)
        self.assertIn("verification_engineer / llm request", result.stdout_summary)
        self.assertIn("[progress] generate started", "\n".join(outputs))

    def test_run_chat_once_reports_missing_llm_config(self) -> None:
        """真实工作流在无模型配置时应返回明确错误。"""

        orchestrator = WorkflowOrchestrator(self.project_root)
        result = run_chat_once(
            query="实现一个 RV32I ALU，支持加减。",
            orchestrator=orchestrator,
            project_root=self.project_root,
            session_state=ChatSessionState(),
        )
        self.assertFalse(result.ok)
        self.assertIn("运行失败", result.stdout_summary)
        self.assertIn("LLM 不可用", result.stdout_summary)


if __name__ == "__main__":
    unittest.main()
