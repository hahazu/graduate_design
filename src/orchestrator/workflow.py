"""LLM Agent 驱动的生成、修复、评测与报告编排。"""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from src.agents.base import AgentResult
from src.agents.architect import ArchitectAgent
from src.agents.debug_reviewer import DebugReviewerAgent
from src.agents.rtl_engineer import RTLEngineerAgent
from src.agents.verification_engineer import VerificationEngineerAgent
from src.common.io import read_json, write_json, write_text
from src.common.schemas import normalize_structured_spec_dict
from src.common.runtime import RuntimeLayout, resolve_run_dir
from src.llm.adapter import LLMAdapter
from src.orchestrator.message_bus import MessageBus
from src.orchestrator.progress import CLIProgressReporter
from src.reports.generator import (
    build_run_report,
    render_markdown_report,
    report_from_dict,
    report_to_dict,
)
from src.tools.sim_tools import run_iverilog, run_vvp


class WorkflowOrchestrator:
    """LLM Agent 驱动的完整工作流。"""

    MAX_REPAIR_ROUNDS = 3
    MIN_SPEC_CONFIDENCE = 0.5
    SPEC_INSUFFICIENT_HINTS = ("规格不足", "进一步澄清", "信息不足", "不明确")
    EVALUATE_COMMANDS = {"generate", "repair"}
    EVALUATE_STATUSES = {"verification_passed", "verification_failed", "spec_blocked"}

    def __init__(
        self,
        project_root: Path,
        progress_reporter: CLIProgressReporter | None = None,
    ) -> None:
        self.project_root = project_root
        self.runtime_layout = RuntimeLayout(project_root)
        self.llm = LLMAdapter()
        self.progress_reporter = progress_reporter or CLIProgressReporter()

    def generate(self, module_name: str | None, spec_text: str) -> Path:
        """执行完整生成闭环。LLM 不可用时立即失败。"""
        self.llm.require_available()

        module_name_hint = module_name or "generated_module"
        run_dir = self.runtime_layout.create_run_dir(module_name_hint)
        bus = self._create_bus(run_dir)
        command_started_at = time.time()
        current_stage = "generate"
        spec: dict[str, Any] = {}

        self._emit_progress(
            "workflow.command.started",
            {"action": "generate", "run_id": run_dir.name, "module_name": module_name_hint},
        )
        try:
            write_text(run_dir / "input" / "spec.md", spec_text.strip() + "\n")

            current_stage = "architect"
            architect_started_at = time.time()
            self._emit_progress("workflow.stage.started", {"stage": "architect"})
            architect = ArchitectAgent(self.llm, bus)
            arch_result = architect.run({
                "spec_text": spec_text,
                "module_name_hint": module_name_hint,
                "run_dir": run_dir,
            })
            if not arch_result.success:
                self._emit_progress(
                    "workflow.stage.failed",
                    {"stage": "architect", "error": arch_result.error or "spec 提取失败"},
                )
                raise RuntimeError(f"Architect Agent 失败：{arch_result.error}")
            self._emit_progress(
                "workflow.stage.completed",
                {"stage": "architect", "elapsed": time.time() - architect_started_at},
            )

            spec = self._sanitize_spec_contracts(self._normalize_spec(arch_result.output))
            write_json(run_dir / "state" / "spec.json", spec)

            self._ensure_repair_history(run_dir)

            if self._should_block_spec(spec):
                current_stage = "spec"
                self._emit_progress(
                    "workflow.stage.blocked",
                    {"stage": "spec", "reason": "low_confidence_or_insufficient_constraints"},
                )
                review = self._build_spec_blocked_review(spec)
                self._write_debug_review(run_dir, review)
                self._append_repair_history(
                    run_dir=run_dir,
                    command="generate",
                    review=review,
                    round_id=0,
                )
                self._snapshot_round_artifacts(run_dir, round_id=0)
                self._write_report(
                    run_dir=run_dir,
                    spec=spec,
                    review=review,
                    command="generate",
                    passed=False,
                    repair_rounds=0,
                    status_override="spec_blocked",
                )
                self._emit_progress(
                    "workflow.report.written",
                    {"path": str(run_dir / "reports" / "run_report.md")},
                )
                self._emit_progress(
                    "workflow.command.completed",
                    {
                        "action": "generate",
                        "status": "spec_blocked",
                        "path": str(run_dir),
                        "elapsed": time.time() - command_started_at,
                    },
                )
                return run_dir

            current_stage = "cycle"
            cycle_result = self._execute_cycle(run_dir, bus, spec, repair_mode=False)
            review = cycle_result["review"]
            self._append_repair_history(
                run_dir=run_dir,
                command="generate",
                review=review,
                round_id=0,
            )
            self._snapshot_round_artifacts(run_dir, round_id=0)

            repair_rounds = 0
            if not cycle_result["passed"]:
                current_stage = "auto_repair"
                cycle_result, repair_rounds = self._run_repair_rounds(
                    run_dir=run_dir,
                    bus=bus,
                    spec=spec,
                    initial_review=review,
                    starting_round=0,
                    round_budget=self.MAX_REPAIR_ROUNDS,
                    command_label="generate",
                )
                review = cycle_result["review"]

            self._write_report(
                run_dir=run_dir,
                spec=spec,
                review=review,
                command="generate",
                passed=bool(cycle_result["passed"]),
                repair_rounds=repair_rounds,
                status_override=cycle_result["status"],
            )
            self._emit_progress(
                "workflow.report.written",
                {"path": str(run_dir / "reports" / "run_report.md")},
            )
            self._emit_progress(
                "workflow.command.completed",
                {
                    "action": "generate",
                    "status": cycle_result["status"],
                    "path": str(run_dir),
                    "elapsed": time.time() - command_started_at,
                },
            )
            return run_dir
        except KeyboardInterrupt:
            self._emit_progress(
                "workflow.command.interrupted",
                {"action": "generate", "location": self.describe_progress_location()},
            )
            raise
        except Exception as exc:
            self._write_failure_report_best_effort(
                run_dir=run_dir,
                command="generate",
                stage=current_stage,
                error=str(exc),
                spec=spec or {"target_name": module_name_hint, "module_name": module_name_hint},
                repair_rounds=0,
            )
            self._emit_progress(
                "workflow.command.failed",
                {"action": "generate", "stage": current_stage, "error": str(exc)},
            )
            raise

    def repair(self, run_id: str | None, run_path: str | None, max_rounds: int) -> Path:
        """基于上轮 debug_review 修复 RTL。"""
        self.llm.require_available()

        target_dir = resolve_run_dir(self.project_root, run_id=run_id, run_path=run_path)
        bus = self._create_bus(target_dir)
        command_started_at = time.time()
        current_stage = "repair"
        self._emit_progress(
            "workflow.command.started",
            {"action": "repair", "run_id": target_dir.name, "module_name": target_dir.name.split("-", 2)[-1]},
        )
        spec: dict[str, Any] = {}
        try:
            report_path = target_dir / "reports" / "run_report.json"
            report_payload = self._safe_read_json(report_path)
            current_rounds = int(report_payload.get("repair_rounds", 0))
            requested_rounds = max(1, max_rounds)
            remaining_rounds = max(0, self.MAX_REPAIR_ROUNDS - current_rounds)
            round_budget = min(requested_rounds, remaining_rounds)
            current_status = str(report_payload.get("status", "unknown"))

            if current_status == "verification_passed" or round_budget <= 0:
                self._emit_progress(
                    "workflow.command.completed",
                    {
                        "action": "repair",
                        "status": current_status,
                        "path": str(target_dir),
                        "elapsed": time.time() - command_started_at,
                    },
                )
                return target_dir

            spec = self._sanitize_spec_contracts(
                self._normalize_spec(self._safe_read_json(target_dir / "state" / "spec.json"))
            )
            debug_review = self._safe_read_json(target_dir / "state" / "debug_review.json")
            self._ensure_repair_history(target_dir)

            cycle_result = {
                "passed": current_status == "verification_passed",
                "status": current_status,
                "review": self._normalize_review(debug_review),
            }
            cycle_result, current_rounds = self._run_repair_rounds(
                run_dir=target_dir,
                bus=bus,
                spec=spec,
                initial_review=debug_review,
                starting_round=current_rounds,
                round_budget=round_budget,
                command_label="repair",
            )

            self._emit_progress(
                "workflow.report.written",
                {"path": str(target_dir / "reports" / "run_report.md")},
            )
            self._emit_progress(
                "workflow.command.completed",
                {
                    "action": "repair",
                    "status": cycle_result["status"],
                    "path": str(target_dir),
                    "elapsed": time.time() - command_started_at,
                },
            )
            return target_dir
        except KeyboardInterrupt:
            self._emit_progress(
                "workflow.command.interrupted",
                {"action": "repair", "location": self.describe_progress_location()},
            )
            raise
        except Exception as exc:
            self._write_failure_report_best_effort(
                run_dir=target_dir,
                command="repair",
                stage=current_stage,
                error=str(exc),
                spec=spec or self._safe_read_json(target_dir / "state" / "spec.json") or {
                    "target_name": target_dir.name.split("-", 2)[-1],
                    "module_name": target_dir.name.split("-", 2)[-1],
                },
                repair_rounds=0,
            )
            self._emit_progress(
                "workflow.command.failed",
                {"action": "repair", "stage": current_stage, "error": str(exc)},
            )
            raise

    def evaluate(self, runs_dir: str | None = None) -> Path:
        """聚合运行报告。"""
        base_dir = Path(runs_dir).resolve() if runs_dir else (self.project_root / "runs")
        result_dir = self.project_root / "runs" / "evaluation"
        result_dir.mkdir(parents=True, exist_ok=True)
        command_started_at = time.time()

        self._emit_progress(
            "workflow.command.started",
            {"action": "evaluate", "runs_dir": str(base_dir)},
        )
        try:
            records: list[dict[str, Any]] = []
            skipped_reports: list[str] = []
            for report_path in sorted(base_dir.glob("*/reports/run_report.json")):
                payload = read_json(report_path)
                if self._is_evaluate_record(payload):
                    records.append(payload)
                else:
                    skipped_reports.append(str(report_path.parent.parent.name))
            self._emit_progress(
                "workflow.evaluate.scanned",
                {"valid_reports": len(records), "skipped_reports": len(skipped_reports)},
            )

            pass_count = sum(1 for r in records if r.get("status") == "verification_passed")
            total_rounds = sum(int(r.get("repair_rounds", 0)) for r in records)
            summary = {
                "runs_dir": str(base_dir),
                "run_count": len(records),
                "pass_count": pass_count,
                "pass_rate": round(pass_count / len(records), 4) if records else 0.0,
                "average_repair_rounds": round(total_rounds / len(records), 4) if records else 0.0,
                "skipped_count": len(skipped_reports),
                "skipped_reports": skipped_reports,
                "records": records,
            }
            write_json(result_dir / "summary.json", summary)

            lines = [
                "# 评测聚合摘要",
                "",
                f"- 运行目录：`{base_dir}`",
                f"- 已扫描运行数：`{len(records)}`",
                f"- 通过数：`{pass_count}`",
                f"- 通过率：`{summary['pass_rate']}`",
                f"- 平均修复轮次：`{summary['average_repair_rounds']}`",
                f"- 跳过历史/不完整报告数：`{summary['skipped_count']}`",
                "",
                "## 运行列表",
            ]
            for r in records:
                lines.append(
                    f"- `{r['run_id']}` | 模块：`{r['module_name']}` | "
                    f"状态：`{r['status']}` | 修复轮次：`{r.get('repair_rounds', 0)}`"
                )
            write_text(result_dir / "summary.md", "\n".join(lines) + "\n")
            self._emit_progress(
                "workflow.report.written",
                {"path": str(result_dir / "summary.md")},
            )
            self._emit_progress(
                "workflow.command.completed",
                {
                    "action": "evaluate",
                    "status": "completed",
                    "path": str(result_dir),
                    "elapsed": time.time() - command_started_at,
                },
            )
            return result_dir
        except KeyboardInterrupt:
            self._emit_progress(
                "workflow.command.interrupted",
                {"action": "evaluate", "location": self.describe_progress_location()},
            )
            raise
        except Exception as exc:
            self._emit_progress(
                "workflow.command.failed",
                {"action": "evaluate", "stage": "evaluate", "error": str(exc)},
            )
            raise

    def rebuild_report(self, run_id: str | None, run_path: str | None) -> Path:
        """从已有工件重建报告。"""
        target_dir = resolve_run_dir(self.project_root, run_id=run_id, run_path=run_path)
        command_started_at = time.time()
        self._emit_progress(
            "workflow.command.started",
            {"action": "report", "run_id": target_dir.name, "module_name": target_dir.name.split("-", 2)[-1]},
        )
        try:
            report_payload = self._safe_read_json(target_dir / "reports" / "run_report.json")
            if not report_payload:
                raise FileNotFoundError("run_report.json 不存在，无法仅重建展示层报告。")
            self._write_report_markdown_only(target_dir, report_payload)
            self._emit_progress(
                "workflow.report.written",
                {"path": str(target_dir / "reports" / "run_report.md")},
            )
            self._emit_progress(
                "workflow.command.completed",
                {
                    "action": "report",
                    "status": "report_refreshed",
                    "path": str(target_dir),
                    "elapsed": time.time() - command_started_at,
                },
            )
            return target_dir
        except KeyboardInterrupt:
            self._emit_progress(
                "workflow.command.interrupted",
                {"action": "report", "location": self.describe_progress_location()},
            )
            raise
        except Exception as exc:
            self._emit_progress(
                "workflow.command.failed",
                {"action": "report", "stage": "report", "error": str(exc)},
            )
            raise

    # ─────────────────────────────────────────────
    #  内部执行逻辑
    # ─────────────────────────────────────────────

    # RTL 相关失败类型：修复时应重新生成 RTL，保留现有 testbench 直接重跑
    # 只修 RTL、保留 testbench 的失败类型（接口错误需要 RTL+VE 同时重跑，不在此列）
    _RTL_FAILURE_CLASSES = frozenset({
        "功能错误", "语法错误", "规格理解错误", "RTL 生成失败",
    })
    # RTL 正常但 VE/工具链未产出 tb.v 的失败类型：跳过 RTL，只重跑 VE
    _VE_ONLY_FAILURE_CLASSES = frozenset({
        "工具链缺失", "验证执行失败", "调试分析失败",
    })

    def _execute_cycle(
        self,
        run_dir: Path,
        bus: MessageBus,
        spec: dict[str, Any],
        repair_mode: bool,
        repair_brief: str = "",
    ) -> dict[str, Any]:
        """RTL 生成 → 验证 → 调试评审，返回标准化阶段结果。"""

        spec = self._sanitize_spec_contracts(self._normalize_spec(spec))
        prior_review = self._review_from_repair_brief(repair_brief) if repair_mode else self._normalize_review({})
        rerun_plan = self._resolve_rerun_plan(prior_review, repair_mode=repair_mode)
        primary_owner = str(prior_review.get("primary_owner", "") or "")
        patched_files: list[str] = []

        if repair_mode:
            bus.send(
                "decision.summary",
                sender="workflow",
                payload={
                    "primary_owner": primary_owner or "workflow",
                    "primary_kind": prior_review.get("primary_kind", ""),
                    "rerun_plan": rerun_plan,
                },
            )

        run_rtl = not repair_mode
        run_tb = not repair_mode
        rerun_compile_only = False

        if repair_mode:
            if rerun_plan == "rerun_compile_sim_only":
                rerun_compile_only = True
                run_rtl = False
                run_tb = False
            elif rerun_plan == "regen_both":
                run_rtl = True
                run_tb = True
            elif primary_owner == "ve":
                run_rtl = False
                run_tb = True
            elif primary_owner == "rtl":
                run_rtl = True
                run_tb = False
            elif primary_owner == "shared":
                run_rtl = True
                run_tb = True
            elif rerun_plan in {"patch_tb_only", "regen_tb"}:
                run_rtl = False
                run_tb = True
            elif rerun_plan in {"patch_rtl_only", "regen_rtl"}:
                run_rtl = True
                run_tb = False

        if run_rtl:
            rtl_started_at = time.time()
            self._emit_progress("workflow.stage.started", {"stage": "rtl"})
            rtl_agent = RTLEngineerAgent(self.llm, bus)
            rtl_result = rtl_agent.run(
                {
                    "spec": spec,
                    "run_dir": run_dir,
                    "repair_brief": repair_brief,
                }
            )
            if not rtl_result.success:
                self._emit_progress(
                    "workflow.stage.failed",
                    {"stage": "rtl", "error": rtl_result.error or "RTL Engineer 未生成有效 module.v。"},
                )
                review = self._build_review_from_artifacts(
                    run_dir=run_dir,
                    error=rtl_result.error or "RTL Engineer 未生成有效 module.v。",
                    default_owner="rtl",
                    default_kind="rtl_logic",
                    default_rerun_plan="patch_rtl_only",
                    patched_files=patched_files,
                )
                self._write_debug_review(run_dir, review)
                return {"passed": False, "review": review, "status": "verification_failed"}
            patched_files.append("artifacts/module.v")
            self._emit_progress(
                "workflow.stage.completed",
                {"stage": "rtl", "elapsed": time.time() - rtl_started_at},
            )
        elif repair_mode:
            self._emit_progress(
                "workflow.stage.skipped",
                {"stage": "rtl", "reason": f"{primary_owner or rerun_plan}，本轮不修改 RTL"},
            )

        verification_started_at = time.time()
        self._emit_progress("workflow.stage.started", {"stage": "verification"})
        if rerun_compile_only:
            self._emit_progress(
                "workflow.stage.skipped",
                {"stage": "ve_generation", "reason": "仅重跑编译与仿真，不改 RTL / TB"},
            )
            ve_result = self._rerun_compile_sim(bus, run_dir)
        elif run_tb:
            ve_result = self._run_verification_stage(
                run_dir=run_dir,
                bus=bus,
                spec=spec,
                repair_brief=repair_brief,
            )
            if ve_result.success and (run_dir / "artifacts" / "tb.v").exists():
                patched_files.append("artifacts/tb.v")
        else:
            self._emit_progress(
                "workflow.stage.skipped",
                {"stage": "ve_generation", "reason": f"{primary_owner or rerun_plan}，保留现有 testbench，仅重跑编译仿真"},
            )
            ve_result = self._rerun_compile_sim(bus, run_dir)

        if ve_result.success:
            self._emit_progress(
                "workflow.stage.completed",
                {
                    "stage": "verification",
                    "elapsed": time.time() - verification_started_at,
                    "status": "verification_passed" if ve_result.output.get("passed") else "verification_failed",
                },
            )
        else:
            self._emit_progress(
                "workflow.stage.failed",
                {
                    "stage": "verification",
                    "error": ve_result.error or "Verification Engineer 未完成验证链路。",
                },
            )

        if ve_result.success and ve_result.output.get("passed"):
            review = self._normalize_review(
                {
                    "passed": True,
                    "confidence": 1.0,
                    "patched_files": patched_files,
                }
            )
            self._write_debug_review(run_dir, review)
            return {"passed": True, "review": review, "status": "verification_passed"}

        if not ve_result.success:
            review = self._build_review_from_artifacts(
                run_dir=run_dir,
                error=ve_result.error or "Verification Engineer 未完成 testbench 或编译仿真链路。",
                default_owner="ve",
                default_kind="workflow_state",
                default_rerun_plan="patch_tb_only",
                patched_files=patched_files,
            )
            self._write_debug_review(run_dir, review)
            return {"passed": False, "review": review, "status": "verification_failed"}

        review_started_at = time.time()
        self._emit_progress("workflow.stage.started", {"stage": "debug_reviewer"})
        dr_agent = DebugReviewerAgent(self.llm, bus)
        dr_result = dr_agent.run({"spec": spec, "run_dir": run_dir})
        if not dr_result.success:
            self._emit_progress(
                "workflow.stage.failed",
                {
                    "stage": "debug_reviewer",
                    "error": dr_result.error or "Debug Reviewer 未产出 debug_review.json。",
                },
            )
            review = self._build_review_from_artifacts(
                run_dir=run_dir,
                error=dr_result.error or "Debug Reviewer 未产出 debug_review.json。",
                default_owner="workflow",
                default_kind="workflow_state",
                default_rerun_plan="rerun_compile_sim_only",
                patched_files=patched_files,
            )
        else:
            self._emit_progress(
                "workflow.stage.completed",
                {"stage": "debug_reviewer", "elapsed": time.time() - review_started_at},
            )
            review = self._normalize_review(dr_result.output | {"patched_files": patched_files})

        self._write_debug_review(run_dir, review)
        return {
            "passed": False,
            "review": review,
            "status": "verification_failed",
        }

    def set_progress_output(self, output: Any) -> None:
        self.progress_reporter.set_output(output)

    def describe_progress_location(self) -> str:
        return self.progress_reporter.describe_current()

    def _create_bus(self, run_dir: Path) -> MessageBus:
        bus = MessageBus(trace_path=run_dir / "state" / "agent_trace.jsonl")
        bus.attach_observer(self.progress_reporter.handle_message)
        return bus

    def _emit_progress(self, topic: str, payload: dict[str, Any]) -> None:
        self.progress_reporter.emit(topic=topic, sender="workflow", payload=payload)

    def _rerun_compile_sim(self, bus: MessageBus, run_dir: Path) -> AgentResult:
        """RTL 修复后跳过 VE，直接用现有 tb.v 重跑编译与仿真。"""
        tb_path = run_dir / "artifacts" / "tb.v"
        compile_log_path = run_dir / "artifacts" / "compile.log"
        sim_log_path = run_dir / "artifacts" / "sim.log"

        if not tb_path.exists():
            return AgentResult(
                role="verification_engineer",
                success=False,
                output={"passed": False},
                error="tb.v 不存在，无法重跑编译仿真。",
            )

        # 只删旧编译/仿真产物，保留 tb.v
        for stale in (compile_log_path, sim_log_path, run_dir / "artifacts" / "sim.out"):
            if stale.exists():
                stale.unlink()

        compile_ok = self._run_iverilog_with_bus(bus, run_dir)
        if not compile_ok:
            return AgentResult(
                role="verification_engineer",
                success=True,
                output={
                    "passed": False,
                    "tb_generated": True,
                    "compile_executed": compile_log_path.exists(),
                    "simulation_executed": False,
                },
                error=self._read_optional_text(compile_log_path)[:500] or "编译失败",
            )

        sim_passed = self._run_vvp_with_bus(bus, run_dir)
        sim_log = self._read_optional_text(sim_log_path)
        bus.send("sim.completed", sender="verification_engineer", payload={"passed": sim_passed, "sim_log": sim_log[:500]})
        return AgentResult(
            role="verification_engineer",
            success=True,
            output={
                "passed": sim_passed,
                "tb_generated": True,
                "compile_executed": compile_log_path.exists(),
                "simulation_executed": sim_log_path.exists(),
            },
            reasoning="RTL 修复后直接重跑编译仿真（保留现有 testbench）。",
        )

    def _run_verification_stage(
        self,
        run_dir: Path,
        bus: MessageBus,
        spec: dict[str, Any],
        repair_brief: str,
    ) -> AgentResult:
        """执行 verifyagent -> tb.v -> iverilog/vvp 主链。"""

        tb_path = run_dir / "artifacts" / "tb.v"
        compile_log_path = run_dir / "artifacts" / "compile.log"
        sim_log_path = run_dir / "artifacts" / "sim.log"

        stale_paths: list[Path] = [
            run_dir / "artifacts" / "compile.log",
            run_dir / "artifacts" / "sim.log",
            run_dir / "artifacts" / "sim.out",
        ]
        if not repair_brief:
            stale_paths.insert(0, tb_path)

        for stale_path in stale_paths:
            if stale_path.exists():
                stale_path.unlink()

        verifier = VerificationEngineerAgent(self.llm, bus)
        verify_result = verifier.run({
            "spec": spec,
            "run_dir": run_dir,
            "repair_brief": repair_brief,
        })
        if not verify_result.success:
            return verify_result

        compile_ok = self._run_iverilog_with_bus(bus, run_dir)
        if not compile_ok:
            return AgentResult(
                role="verification_engineer",
                success=True,
                output={
                    "passed": False,
                    "tb_generated": tb_path.exists(),
                    "compile_executed": compile_log_path.exists(),
                    "simulation_executed": False,
                },
                reasoning="iverilog 编译失败。",
                llm_calls=verify_result.llm_calls,
                error=self._read_optional_text(compile_log_path)[:500] or "编译失败",
            )

        sim_passed = self._run_vvp_with_bus(bus, run_dir)
        sim_log = self._read_optional_text(sim_log_path)
        bus.send("sim.completed", sender="verification_engineer", payload={"passed": sim_passed, "sim_log": sim_log[:500]})
        return AgentResult(
            role="verification_engineer",
            success=True,
            output={
                "passed": sim_passed,
                "tb_generated": tb_path.exists(),
                "compile_executed": compile_log_path.exists(),
                "simulation_executed": sim_log_path.exists(),
            },
            reasoning="verification 执行完成。",
            llm_calls=verify_result.llm_calls,
        )

    @staticmethod
    def _run_iverilog_with_bus(bus: MessageBus, run_dir: Path) -> bool:
        context = {"run_dir": run_dir}
        bus.send("agent.tool.requested", sender="verification_engineer", payload={"round": 0, "tool": "run_iverilog", "args_summary": "driver=python"})
        result = run_iverilog({}, context)
        compile_log = WorkflowOrchestrator._read_optional_text(run_dir / "artifacts" / "compile.log")
        success = (
            "编译成功" in str(result)
            and (run_dir / "artifacts" / "sim.out").exists()
            and (run_dir / "artifacts" / "compile.log").exists()
            and WorkflowOrchestrator._compile_log_indicates_success(compile_log)
        )
        bus.send(
            "agent.tool.completed",
            sender="verification_engineer",
            payload={"round": 0, "tool": "run_iverilog", "success": success, "result_summary": f"result_len={len(str(result))}"},
        )
        return success

    @staticmethod
    def _run_vvp_with_bus(bus: MessageBus, run_dir: Path) -> bool:
        context = {"run_dir": run_dir}
        bus.send("agent.tool.requested", sender="verification_engineer", payload={"round": 0, "tool": "run_vvp", "args_summary": "driver=python"})
        result = run_vvp({}, context)
        sim_log = WorkflowOrchestrator._read_optional_text(run_dir / "artifacts" / "sim.log")
        success = (
            "仿真通过" in str(result)
            and (run_dir / "artifacts" / "sim.log").exists()
            and WorkflowOrchestrator._simulation_log_indicates_pass(sim_log)
        )
        bus.send(
            "agent.tool.completed",
            sender="verification_engineer",
            payload={"round": 0, "tool": "run_vvp", "success": success, "result_summary": f"result_len={len(str(result))}"},
        )
        return success

    def _write_report(
        self,
        run_dir: Path,
        spec: dict[str, Any],
        review: dict[str, Any],
        command: str,
        passed: bool,
        repair_rounds: int,
        status_override: str | None = None,
    ) -> None:
        review = self._normalize_review(review)
        module_name = spec.get("target_name", spec.get("module_name", "unknown"))
        run_id = run_dir.name
        history = self._safe_read_json(run_dir / "state" / "repair_history.json")

        compile_result = "未执行"
        sim_result = "未执行"
        compile_path = run_dir / "artifacts" / "compile.log"
        sim_path = run_dir / "artifacts" / "sim.log"
        tb_path = run_dir / "artifacts" / "tb.v"
        if compile_path.exists():
            log = compile_path.read_text(encoding="utf-8")
            compile_result = "编译通过" if self._compile_log_indicates_success(log) else "编译失败"
        if sim_path.exists():
            sim_log = sim_path.read_text(encoding="utf-8")
            sim_result = "仿真通过" if self._simulation_log_indicates_pass(sim_log) else "仿真失败"

        # 读取真实 LLM 调用记录
        trace_path = run_dir / "state" / "agent_trace.jsonl"
        trace_entries: list[str] = []
        if trace_path.exists():
            for line in trace_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        msg = json.loads(line)
                        trace_entries.append(
                            f"{msg.get('sender','?')} → {msg.get('topic','?')}"
                        )
                    except Exception:
                        pass

        report = build_run_report(
            run_id=run_id,
            module_name=module_name,
            command=command,
            status=status_override or ("verification_passed" if passed else "verification_failed"),
            summary=self._build_summary(
                status=status_override or ("verification_passed" if passed else "verification_failed"),
                command=command,
                repair_rounds=repair_rounds,
            ),
            repair_rounds=repair_rounds,
            run_path=run_dir,
            state_files=self._list_files(run_dir / "state"),
            artifact_files=self._list_files(run_dir / "artifacts"),
            report_files=["reports/run_report.json", "reports/run_report.md"],
            notes=[
                "规格来源：LLM 主线（无运行时规则 fallback）",
                (
                    "验证方式：LLM 直接生成 tb.v，必要时先调用 calculator"
                    if tb_path.exists()
                    else "验证方式：未产出 testbench，未形成完整验证闭环"
                ),
                (
                    f"失败分析：{review.get('failure_class', '未分类')}"
                    if (run_dir / "state" / "debug_review.json").exists()
                    else "失败分析：未执行"
                ),
            ],
            input_spec_summary=(
                f"模块：{module_name}，类型：{spec.get('target_kind','?')}，"
                f"规格置信度：{spec.get('confidence', '未知')}"
            ),
            role_collaboration_summary=trace_entries or ["无 Agent 消息记录"],
            compile_result=compile_result,
            simulation_result=sim_result,
            failure_classification="" if passed else review.get("failure_class", "未分类"),
            termination_condition=review.get("termination_condition", review.get("root_cause", "")),
            last_failure_round=self._last_failure_round(history),
            primary_owner="" if passed else str(review.get("primary_owner", "") or ""),
            primary_kind="" if passed else str(review.get("primary_kind", "") or ""),
            rerun_plan="" if passed else str(review.get("rerun_plan", "") or ""),
        )
        write_json(run_dir / "reports" / "run_report.json", report_to_dict(report))
        write_text(run_dir / "reports" / "run_report.md", render_markdown_report(report))

    def _write_report_markdown_only(self, run_dir: Path, report_payload: dict[str, Any]) -> None:
        """仅依据既有 JSON 事实重渲染 Markdown 报告。"""

        report = report_from_dict(report_payload)
        write_text(run_dir / "reports" / "run_report.md", render_markdown_report(report))

    def _write_failure_report_best_effort(
        self,
        run_dir: Path,
        command: str,
        stage: str,
        error: str,
        spec: dict[str, Any] | None,
        repair_rounds: int,
    ) -> None:
        """在异常提前退出时尽量补写最小报告，避免 run 目录没有最终报告。"""

        try:
            normalized_spec = self._normalize_spec(spec or {})
            review = self._build_stage_failure_review(
                failure_class="工作流异常",
                root_cause=f"{stage} 阶段异常：{error}",
                repair_hints=["检查阶段输入、日志和已生成工件后重试。"],
            )
            self._write_debug_review(run_dir, review)
            self._write_report(
                run_dir=run_dir,
                spec=normalized_spec,
                review=review,
                command=command,
                passed=False,
                repair_rounds=repair_rounds,
                status_override="verification_failed",
            )
        except Exception:
            return

    def _rename_run_dir_if_needed(self, run_dir: Path, actual_name: str) -> Path:
        del actual_name
        return run_dir

    @staticmethod
    def _safe_read_json(path: Path) -> dict[str, Any]:
        if not path.exists():
            return {}
        return read_json(path)

    @staticmethod
    def _normalize_spec(spec: dict[str, Any]) -> dict[str, Any]:
        """在 workflow 边界统一规格字段，减少下游 agent 兼容分支。"""

        return normalize_structured_spec_dict(spec)

    def _sanitize_spec_contracts(self, spec: dict[str, Any]) -> dict[str, Any]:
        """清理与当前 DUT 不匹配的契约字段，避免历史模块残留污染。"""

        normalized = dict(spec)
        ports = [
            dict(port)
            for port in normalized.get("ports", [])
            if isinstance(port, dict) and port.get("name")
        ]
        input_names = {
            str(port.get("name", "")).strip()
            for port in ports
            if str(port.get("direction", "")).strip() in {"input", "inout"}
        }
        output_names = {
            str(port.get("name", "")).strip()
            for port in ports
            if str(port.get("direction", "")).strip() == "output"
        }

        canonical_tests: list[dict[str, Any]] = []
        for item in normalized.get("canonical_tests", []) or []:
            if not isinstance(item, dict):
                continue
            inputs = item.get("inputs") or {}
            expected = item.get("expected") or {}
            if not isinstance(inputs, dict) or not isinstance(expected, dict):
                continue
            if set(inputs).issubset(input_names) and set(expected).issubset(output_names):
                canonical_tests.append(item)
        normalized["canonical_tests"] = canonical_tests

        encoding = normalized.get("encoding") or {}
        if isinstance(encoding, dict):
            key_set = {str(key).upper() for key in encoding}
            looks_like_alu = bool(
                key_set
                and key_set <= {"ADD", "SUB", "AND", "OR", "XOR", "SLL", "SRL", "SRA", "SLT", "SLTU"}
            )
            if looks_like_alu and not (input_names & {"op", "alu_op", "opcode"}):
                normalized["encoding"] = {}

        return normalized

    @staticmethod
    def _list_files(directory: Path) -> list[str]:
        if not directory.exists():
            return []
        return [
            str(p.relative_to(directory.parent))
            for p in sorted(directory.iterdir())
            if p.is_file()
        ]

    @staticmethod
    def _read_optional_text(path: Path) -> str:
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    @staticmethod
    def _compile_log_indicates_success(log_text: str) -> bool:
        normalized = str(log_text or "").lower()
        if not normalized.strip():
            return False
        return "error" not in normalized and "syntax error" not in normalized and "编译失败" not in normalized

    @staticmethod
    def _simulation_log_indicates_pass(log_text: str) -> bool:
        return "SIM_PASS" in str(log_text or "")

    def _review_from_repair_brief(self, repair_brief: str) -> dict[str, Any]:
        if not repair_brief.strip():
            return self._normalize_review({})
        try:
            payload = json.loads(repair_brief)
        except json.JSONDecodeError:
            payload = {
                "passed": False,
                "failure_class": "未分类",
                "root_cause": repair_brief,
            }
        return self._normalize_review(payload)

    def _should_block_spec(self, spec: dict[str, Any]) -> bool:
        confidence = float(spec.get("confidence", 0.0) or 0.0)
        constraints = " ".join(str(item) for item in spec.get("constraints", []))
        return confidence < self.MIN_SPEC_CONFIDENCE or any(
            hint in constraints for hint in self.SPEC_INSUFFICIENT_HINTS
        )

    def _build_spec_blocked_review(self, spec: dict[str, Any]) -> dict[str, Any]:
        return self._normalize_review(
            {
                "passed": False,
                "failure_class": "规格阻断",
                "root_cause": (
                    "结构化规格置信度过低，或约束中明确指出规格信息不足，"
                    "系统未进入 RTL 生成阶段。"
                ),
                "specific_errors": [
                    f"spec.confidence={spec.get('confidence', 0.0)}",
                    "constraints 指示当前规格仍需澄清。",
                ],
                "repair_hints": [
                    "补充端口、时序、异常路径与功能点后重新执行 generate。",
                    "优先把自然语言规格收敛到单一模块与清晰接口。",
                ],
                "repair_strategy": "补充规格",
                "termination_condition": "规格阻断，等待补充更明确的模块约束。",
                "confidence": 1.0,
                "primary_owner": "workflow",
                "primary_kind": "workflow_state",
                "rerun_plan": "regen_both",
            }
        )

    def _build_stage_failure_review(
        self,
        failure_class: str,
        root_cause: str,
        repair_hints: list[str],
        primary_owner: str = "workflow",
        primary_kind: str = "workflow_state",
        rerun_plan: str = "rerun_compile_sim_only",
        patched_files: list[str] | None = None,
    ) -> dict[str, Any]:
        return self._normalize_review(
            {
                "passed": False,
                "failure_class": failure_class,
                "root_cause": root_cause,
                "specific_errors": [root_cause],
                "repair_hints": repair_hints,
                "repair_strategy": repair_hints[0] if repair_hints else "人工检查阶段输出",
                "termination_condition": root_cause,
                "confidence": 0.8,
                "primary_owner": primary_owner,
                "primary_kind": primary_kind,
                "rerun_plan": rerun_plan,
                "patched_files": list(patched_files or []),
            }
        )

    def _normalize_review(self, review: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(review or {})
        passed = bool(normalized.get("passed", False))
        failure_class = str(normalized.get("failure_class", "") or "")
        if "|" in failure_class and "语法错误" in failure_class:
            failure_class = ""

        root_cause = str(normalized.get("root_cause", "") or "").strip()
        specific_errors = [str(item) for item in normalized.get("specific_errors", []) or [] if str(item).strip()]
        repair_hints = [str(item) for item in normalized.get("repair_hints", []) or [] if str(item).strip()]
        patched_files = [str(item) for item in normalized.get("patched_files", []) or [] if str(item).strip()]

        findings: list[dict[str, Any]] = []
        for item in normalized.get("findings", []) or []:
            if not isinstance(item, dict):
                continue
            findings.append(
                {
                    "owner": str(item.get("owner", "") or ""),
                    "kind": str(item.get("kind", "") or ""),
                    "file": str(item.get("file", "") or ""),
                    "line_hint": str(item.get("line_hint", "") or ""),
                    "evidence": str(item.get("evidence", "") or ""),
                    "recommended_fix": str(item.get("recommended_fix", "") or ""),
                    "suggested_tool": str(item.get("suggested_tool", "") or ""),
                }
            )

        primary_owner = str(normalized.get("primary_owner", "") or "")
        primary_kind = str(normalized.get("primary_kind", "") or "")
        rerun_plan = str(normalized.get("rerun_plan", "") or "")

        if not primary_owner or not primary_kind:
            primary_owner, primary_kind, inferred_plan = self._infer_owner_kind(
                failure_class=failure_class,
                root_cause=root_cause,
                specific_errors=specific_errors,
                repair_hints=repair_hints,
                findings=findings,
            )
            rerun_plan = rerun_plan or inferred_plan

        if passed:
            return {
                "passed": True,
                "failure_class": "",
                "root_cause": "",
                "specific_errors": [],
                "repair_hints": [],
                "repair_strategy": "无需修复",
                "termination_condition": str(normalized.get("termination_condition", "") or "功能验证通过"),
                "confidence": float(normalized.get("confidence", 1.0) or 1.0),
                "primary_owner": "",
                "primary_kind": "",
                "findings": [],
                "rerun_plan": "",
                "patched_files": patched_files,
            }

        failure_class = failure_class or self._failure_class_for_issue(primary_owner, primary_kind)
        rerun_plan = rerun_plan or self._default_rerun_plan(primary_owner, primary_kind)
        if not findings:
            evidence = root_cause or (specific_errors[0] if specific_errors else "")
            recommended_fix = repair_hints[0] if repair_hints else self._default_fix_instruction(primary_owner, primary_kind)
            findings = [
                {
                    "owner": primary_owner,
                    "kind": primary_kind,
                    "file": self._default_file_for_issue(primary_owner, primary_kind),
                    "line_hint": "",
                    "evidence": evidence,
                    "recommended_fix": recommended_fix,
                    "suggested_tool": self._default_tool_for_issue(primary_owner, primary_kind),
                }
            ]

        root_cause = root_cause or findings[0]["evidence"]
        if not specific_errors:
            specific_errors = [finding["evidence"] for finding in findings if finding["evidence"]][:3]
        if not repair_hints:
            repair_hints = [finding["recommended_fix"] for finding in findings if finding["recommended_fix"]][:3]

        normalized = {
            "passed": False,
            "failure_class": failure_class or "未分类",
            "root_cause": root_cause,
            "specific_errors": specific_errors,
            "repair_hints": repair_hints,
            "repair_strategy": str(normalized.get("repair_strategy", "") or (repair_hints[0] if repair_hints else rerun_plan)),
            "termination_condition": str(normalized.get("termination_condition", "") or root_cause or "未提供终止条件"),
            "confidence": float(normalized.get("confidence", 0.0) or 0.0),
            "primary_owner": primary_owner or "workflow",
            "primary_kind": primary_kind or "unknown",
            "findings": findings,
            "rerun_plan": rerun_plan,
            "patched_files": patched_files,
        }
        return normalized

    def _write_debug_review(self, run_dir: Path, review: dict[str, Any]) -> None:
        write_json(run_dir / "state" / "debug_review.json", self._normalize_review(review))

    @staticmethod
    def _build_compact_repair_brief(review: dict[str, Any]) -> str:
        """把结构化 findings 压缩为 repair agent 的上下文输入。"""

        def _clip(text: Any, limit: int = 240) -> str:
            normalized = " ".join(str(text or "").split())
            if len(normalized) <= limit:
                return normalized
            return normalized[: limit - 3] + "..."

        def _clip_items(value: Any, *, limit: int, item_limit: int = 160) -> list[str]:
            if not isinstance(value, list):
                return []
            return [_clip(item, item_limit) for item in value[:limit] if str(item or "").strip()]

        payload = {
            "failure_class": _clip(review.get("failure_class", ""), 64),
            "root_cause": _clip(review.get("root_cause", ""), 320),
            "primary_owner": _clip(review.get("primary_owner", ""), 32),
            "primary_kind": _clip(review.get("primary_kind", ""), 48),
            "rerun_plan": _clip(review.get("rerun_plan", ""), 48),
            "specific_errors": _clip_items(review.get("specific_errors", []), limit=3),
            "repair_hints": _clip_items(review.get("repair_hints", []), limit=3),
            "suspect_lines": _clip_items(review.get("suspect_lines", []), limit=4),
            "findings": [
                {
                    "owner": _clip(item.get("owner", ""), 24),
                    "kind": _clip(item.get("kind", ""), 32),
                    "file": _clip(item.get("file", ""), 64),
                    "line_hint": _clip(item.get("line_hint", ""), 32),
                    "evidence": _clip(item.get("evidence", ""), 200),
                    "recommended_fix": _clip(item.get("recommended_fix", ""), 200),
                    "suggested_tool": _clip(item.get("suggested_tool", ""), 24),
                }
                for item in (review.get("findings", []) or [])[:4]
                if isinstance(item, dict)
            ],
            "patched_files": [str(item) for item in review.get("patched_files", []) or []][:4],
        }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    def _run_repair_rounds(
        self,
        run_dir: Path,
        bus: MessageBus,
        spec: dict[str, Any],
        initial_review: dict[str, Any],
        starting_round: int,
        round_budget: int,
        command_label: str,
    ) -> tuple[dict[str, Any], int]:
        """执行自动修复轮次，返回最终 cycle_result 与当前轮次。"""

        current_round = starting_round
        debug_review = self._normalize_review(initial_review)
        cycle_result = {
            "passed": bool(debug_review.get("passed", False)),
            "status": "verification_passed" if debug_review.get("passed", False) else "verification_failed",
            "review": debug_review,
        }
        consecutive_same_failure = 0
        last_failure_class = str(debug_review.get("failure_class", ""))
        recent_kinds: list[str] = [str(debug_review.get("primary_kind", "") or "")]
        oscillation_regen_remaining = 0

        for _ in range(round_budget):
            next_round = current_round + 1
            stage_name = f"repair_round_{next_round}"
            self._emit_progress("workflow.stage.started", {"stage": stage_name})

            # 振荡保护：命中后连续 2 轮强制 regen_both，防止下轮 DebugReviewer 覆盖注入
            if oscillation_regen_remaining > 0:
                debug_review = self._normalize_review({
                    **debug_review,
                    "primary_owner": "shared",
                    "rerun_plan": "regen_both",
                })
                oscillation_regen_remaining -= 1

            before_snapshot = self._collect_repair_snapshot(run_dir, debug_review)
            repair_brief = self._build_compact_repair_brief(debug_review)

            cycle_result = self._execute_cycle(
                run_dir,
                bus,
                spec,
                repair_mode=True,
                repair_brief=repair_brief,
            )
            debug_review = self._normalize_review(cycle_result["review"])
            current_round = next_round

            self._append_repair_history(
                run_dir=run_dir,
                command=command_label,
                review=debug_review,
                round_id=next_round,
            )
            self._snapshot_round_artifacts(run_dir, round_id=next_round)
            self._write_report(
                run_dir=run_dir,
                spec=spec,
                review=debug_review,
                command=command_label,
                passed=bool(cycle_result["passed"]),
                repair_rounds=current_round,
                status_override=cycle_result["status"],
            )
            self._emit_progress(
                "workflow.stage.completed",
                {"stage": stage_name, "status": cycle_result["status"]},
            )

            if cycle_result["passed"]:
                return cycle_result, current_round

            current_failure_class = str(debug_review.get("failure_class", ""))
            if current_failure_class and current_failure_class == last_failure_class:
                consecutive_same_failure += 1
            else:
                consecutive_same_failure = 0
            last_failure_class = current_failure_class
            if consecutive_same_failure >= 2:
                break

            recent_kinds.append(str(debug_review.get("primary_kind", "") or ""))
            if self._is_failure_oscillation(recent_kinds):
                oscillation_regen_remaining = 2
                debug_review = self._normalize_review(
                    {
                        **debug_review,
                        "primary_owner": "shared",
                        "rerun_plan": "regen_both",
                        "root_cause": f"{debug_review.get('root_cause', '')} 检测到失败振荡，下一轮强制同时重建 RTL 与 TB。".strip(),
                        "repair_hints": [
                            "本轮检测到 tb_expected / tb_interface / rtl_interface 振荡，下一轮同时重建 RTL 与 testbench。"
                        ],
                    }
                )

            after_snapshot = self._collect_repair_snapshot(run_dir, debug_review)
            if not self._repair_has_progress(before_snapshot, after_snapshot):
                break

        cycle_result["review"] = debug_review
        cycle_result["status"] = "verification_passed" if cycle_result["passed"] else "verification_failed"
        return cycle_result, current_round

    def _collect_repair_snapshot(self, run_dir: Path, review: dict[str, Any]) -> dict[str, Any]:
        """收集用于判断修复是否取得进展的关键快照。"""

        normalized = self._normalize_review(review)
        return {
            "module_v": self._read_optional_text(run_dir / "artifacts" / "module.v"),
            "tb_v": self._read_optional_text(run_dir / "artifacts" / "tb.v"),
            "compile_log": self._read_optional_text(run_dir / "artifacts" / "compile.log"),
            "sim_log": self._read_optional_text(run_dir / "artifacts" / "sim.log"),
            "passed": bool(normalized.get("passed", False)),
            "failure_class": str(normalized.get("failure_class", "")),
            "primary_kind": str(normalized.get("primary_kind", "")),
        }

    @staticmethod
    def _repair_has_progress(before: dict[str, Any], after: dict[str, Any]) -> bool:
        """只要关键产物或失败状态发生变化，就视为仍有进展。"""

        return before != after

    def _ensure_repair_history(self, run_dir: Path) -> None:
        history_path = run_dir / "state" / "repair_history.json"
        if history_path.exists():
            return
        write_json(history_path, {"rounds": []})

    def _append_repair_history(
        self,
        run_dir: Path,
        command: str,
        review: dict[str, Any],
        round_id: int,
    ) -> None:
        review = self._normalize_review(review)
        history_path = run_dir / "state" / "repair_history.json"
        history = self._safe_read_json(history_path)
        rounds = list(history.get("rounds", []))
        rounds.append(
            {
                "round": round_id,
                "command": command,
                "passed": review.get("passed", False),
                "failure_class": review.get("failure_class", "未分类"),
                "primary_owner": review.get("primary_owner", ""),
                "primary_kind": review.get("primary_kind", ""),
                "rerun_plan": review.get("rerun_plan", ""),
                "patched_files": review.get("patched_files", []),
                "repair_strategy": review.get("repair_strategy", ""),
                "termination_condition": review.get("termination_condition", ""),
            }
        )
        write_json(history_path, {"rounds": rounds})

    def _build_review_from_artifacts(
        self,
        run_dir: Path,
        error: str,
        default_owner: str,
        default_kind: str,
        default_rerun_plan: str,
        patched_files: list[str] | None = None,
    ) -> dict[str, Any]:
        compile_log = self._read_optional_text(run_dir / "artifacts" / "compile.log")
        sim_log = self._read_optional_text(run_dir / "artifacts" / "sim.log")
        module_text = self._read_optional_text(run_dir / "artifacts" / "module.v")
        tb_text = self._read_optional_text(run_dir / "artifacts" / "tb.v")
        owner, kind, rerun_plan = self._infer_owner_kind(
            failure_class="",
            root_cause=error,
            specific_errors=[compile_log[:500], sim_log[:500]],
            repair_hints=[],
            findings=[],
            default_owner=default_owner,
            default_kind=default_kind,
            default_rerun_plan=default_rerun_plan,
        )
        evidence = next(
            (
                item
                for item in [error, compile_log.strip(), sim_log.strip()]
                if str(item or "").strip()
            ),
            "缺少可判定证据。",
        )
        file_path, line_hint = self._extract_file_and_line_hint("\n".join([error, compile_log, sim_log]))
        if not file_path:
            file_path = self._default_file_for_issue(owner, kind)
        return self._normalize_review(
            {
                "passed": False,
                "failure_class": self._failure_class_for_issue(owner, kind),
                "root_cause": evidence,
                "specific_errors": [
                    item
                    for item in [error, compile_log[:300], sim_log[:300]]
                    if str(item or "").strip()
                ][:3],
                "repair_hints": [self._default_fix_instruction(owner, kind)],
                "termination_condition": evidence,
                "confidence": 0.75,
                "primary_owner": owner,
                "primary_kind": kind,
                "rerun_plan": rerun_plan,
                "findings": [
                    {
                        "owner": owner,
                        "kind": kind,
                        "file": file_path,
                        "line_hint": line_hint,
                        "evidence": evidence,
                        "recommended_fix": self._default_fix_instruction(owner, kind),
                        "suggested_tool": self._default_tool_for_issue(owner, kind),
                    }
                ],
                "patched_files": list(patched_files or []),
                "module_excerpt": module_text[:200],
                "tb_excerpt": tb_text[:200],
            }
        )

    def _resolve_rerun_plan(self, review: dict[str, Any], repair_mode: bool) -> str:
        if not repair_mode:
            return ""
        rerun_plan = str(review.get("rerun_plan", "") or "")
        if rerun_plan:
            return rerun_plan
        owner = str(review.get("primary_owner", "") or "")
        kind = str(review.get("primary_kind", "") or "")
        return self._default_rerun_plan(owner, kind)

    @classmethod
    def _infer_owner_kind(
        cls,
        failure_class: str,
        root_cause: str,
        specific_errors: list[str],
        repair_hints: list[str],
        findings: list[dict[str, Any]],
        default_owner: str = "workflow",
        default_kind: str = "workflow_state",
        default_rerun_plan: str = "rerun_compile_sim_only",
    ) -> tuple[str, str, str]:
        if findings:
            owner = str(findings[0].get("owner", "") or default_owner)
            kind = str(findings[0].get("kind", "") or default_kind)
            return owner, kind, cls._default_rerun_plan(owner, kind)

        text = "\n".join([failure_class, root_cause, *specific_errors, *repair_hints]).lower()
        if "tb.v" in text and ("syntax error" in text or "语法" in text or "编译失败" in text):
            return "ve", "tb_syntax", "patch_tb_only"
        if "module.v" in text and ("syntax error" in text or "语法" in text or "编译失败" in text):
            return "rtl", "rtl_syntax", "patch_rtl_only"
        if any(token in text for token in ["has no port named", "port", "接口", "端口", "unable to bind"]):
            if "tb.v" in text or failure_class == "接口错误":
                return "ve", "tb_interface", "patch_tb_only"
            return "rtl", "rtl_interface", "patch_rtl_only"
        if any(token in text for token in ["timeout", "超时", "等待", "stall", "采样点", "posedge"]):
            return "ve", "tb_timing", "patch_tb_only"
        if any(token in text for token in ["expected", "expect", "mismatch", "sim_fail", "got", "断言"]):
            if "tb" in text or failure_class == "testbench_缺陷":
                return "ve", "tb_expected", "patch_tb_only"
            return "rtl", "rtl_logic", "patch_rtl_only"
        if failure_class == "testbench_缺陷":
            return "ve", "tb_expected", "patch_tb_only"
        if failure_class == "接口错误":
            return "ve", "tb_interface", "patch_tb_only"
        if failure_class in {"功能错误", "RTL 生成失败"}:
            return "rtl", "rtl_logic", "patch_rtl_only"
        if failure_class == "规格阻断":
            return "workflow", "workflow_state", "regen_both"
        return default_owner, default_kind, default_rerun_plan

    @staticmethod
    def _default_rerun_plan(owner: str, kind: str) -> str:
        if owner == "shared":
            return "regen_both"
        if owner == "rtl":
            return "patch_rtl_only" if kind.startswith("rtl_") else "regen_rtl"
        if owner == "ve":
            return "patch_tb_only" if kind.startswith("tb_") else "regen_tb"
        return "rerun_compile_sim_only"

    @staticmethod
    def _failure_class_for_issue(owner: str, kind: str) -> str:
        if kind in {"tb_syntax", "rtl_syntax"}:
            return "语法错误"
        if kind in {"tb_interface", "rtl_interface"}:
            return "接口错误"
        if kind in {"tb_expected", "tb_timing"}:
            return "testbench_缺陷"
        if kind == "rtl_logic":
            return "功能错误"
        if kind == "workflow_state":
            return "验证执行失败"
        if owner == "workflow":
            return "验证执行失败"
        return "未分类"

    @staticmethod
    def _default_file_for_issue(owner: str, kind: str) -> str:
        if kind.startswith("tb_") or owner == "ve":
            return "artifacts/tb.v"
        if kind.startswith("rtl_") or owner == "rtl":
            return "artifacts/module.v"
        return "state/debug_review.json"

    @staticmethod
    def _default_tool_for_issue(owner: str, kind: str) -> str:
        if kind == "tb_syntax":
            return "check_and_write_tb"
        if kind == "rtl_syntax":
            return "check_and_write"
        if owner == "ve":
            return "replace_text"
        if owner == "rtl":
            return "replace_text"
        return "read_file"

    @staticmethod
    def _default_fix_instruction(owner: str, kind: str) -> str:
        if kind == "tb_interface":
            return "按 module.v 的实际端口列表修正 DUT 实例端口名与连线。"
        if kind == "tb_expected":
            return "仅替换错误 expected 向量或断言，不要重写整个 testbench。"
        if kind == "tb_timing":
            return "按模板修正等待周期、复位释放和采样点，不要自由发挥时序。"
        if kind == "tb_syntax":
            return "修复 tb.v 语法后再写回，并保持 Verilog-2001 兼容。"
        if kind == "rtl_interface":
            return "对齐规格端口与当前 RTL 接口，必要时局部替换端口定义。"
        if kind == "rtl_logic":
            return "仅修复出错逻辑分支，保留已正确的 RTL 结构。"
        if kind == "rtl_syntax":
            return "修复 module.v 的语法错误后重新预检写回。"
        if owner == "workflow":
            return "补齐缺失工件并重新执行编译与仿真。"
        return "按 findings 做最小必要修复。"

    @staticmethod
    def _extract_file_and_line_hint(text: str) -> tuple[str, str]:
        matches = re.findall(r"((?:module|tb)\.v):(\d+)", text or "")
        if not matches:
            return "", ""
        file_name, line = matches[0]
        return f"artifacts/{file_name}", line

    @staticmethod
    def _is_failure_oscillation(kinds: list[str]) -> bool:
        window = [kind for kind in kinds[-3:] if kind]
        oscillation_kinds = {"tb_expected", "tb_interface", "rtl_interface"}
        return len(window) == 3 and set(window).issubset(oscillation_kinds) and len(set(window)) >= 2

    def _snapshot_round_artifacts(self, run_dir: Path, round_id: int) -> None:
        snapshot_dir = run_dir / "state" / "round_snapshots" / f"round_{round_id:03d}"
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        for relative in [
            "artifacts/module.v",
            "artifacts/tb.v",
            "artifacts/compile.log",
            "artifacts/sim.log",
            "state/debug_review.json",
        ]:
            source = run_dir / relative
            if not source.exists() or source.is_dir():
                continue
            target = snapshot_dir / Path(relative).name
            shutil.copyfile(source, target)

    @staticmethod
    def _last_failure_round(history: dict[str, Any]) -> int:
        rounds = history.get("rounds", []) or []
        for item in reversed(rounds):
            if not bool(item.get("passed", False)):
                return int(item.get("round", 0) or 0)
        return 0

    @classmethod
    def _is_evaluate_record(cls, payload: dict[str, Any]) -> bool:
        return (
            payload.get("command") in cls.EVALUATE_COMMANDS
            and payload.get("status") in cls.EVALUATE_STATUSES
            and all(key in payload for key in ("run_id", "module_name", "repair_rounds"))
        )

    @staticmethod
    def _build_summary(status: str, command: str, repair_rounds: int) -> str:
        if status == "spec_blocked":
            return "规格阻断；未进入 RTL 生成与验证阶段。"
        if status == "report_refreshed":
            return "已根据现有工件重建报告。"
        prefix = "修复" if command == "repair" else "初始"
        return f"{'通过' if status == 'verification_passed' else '未通过'}；{prefix}轮次 {repair_rounds}。"


def describe_workflow_contract() -> dict[str, Any]:
    return {"entrypoints": ["generate", "repair", "evaluate", "rebuild_report"]}
