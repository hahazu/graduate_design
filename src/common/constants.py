"""阶段 2 常量定义。"""

from __future__ import annotations

CLI_COMMANDS = ("generate", "repair", "evaluate", "report")

MESSAGE_TYPES = (
    "task_ready",
    "draft_ready",
    "verification_ready",
    "review_required",
    "review_approved",
    "review_rejected",
)

STATE_FILES = (
    "spec.json",
    "agent_trace.jsonl",
    "debug_review.json",
    "repair_history.json",
)

ARTIFACT_FILES = (
    "module.v",
    "tb.v",
    "wave.vcd",
    "compile.log",
    "sim.log",
    "sim.out",
)

REPORT_FILES = (
    "run_report.json",
    "run_report.md",
)

ROLE_NAMES = (
    "coordinator",
    "architect",
    "rtl_engineer",
    "verification_engineer",
    "debug_reviewer",
)
