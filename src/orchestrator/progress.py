"""命令行进度日志格式化与输出。"""

from __future__ import annotations

from typing import Any, Callable

from src.common.terminal_ui import badge, status_tone, value
from src.orchestrator.message_bus import Message


_ACTION_LABELS = {
    "generate": "生成",
    "repair": "修复",
    "evaluate": "评测",
    "report": "报告",
}

_STAGE_LABELS = {
    "architect": "架构理解",
    "rtl": "RTL 生成",
    "verification": "验证",
    "debug_reviewer": "失败分析",
    "spec": "规格检查",
    "report": "报告",
    "evaluate": "评测",
}

_ROLE_LABELS = {
    "architect": "架构",
    "rtl_engineer": "RTL",
    "verification_engineer": "验证",
    "debug_reviewer": "分析",
}

_TOOL_LABELS = {
    "syntax_check": "语法检查",
    "check_and_write": "RTL 预检写入",
    "check_and_write_tb": "TB 预检写入",
    "write_file": "写文件",
    "replace_text": "局部替换",
    "read_file": "读文件",
    "run_iverilog": "编译",
    "run_vvp": "仿真",
    "query_knowledge": "知识检索",
}


class CLIProgressReporter:
    """把工作流和 Agent 事件转换为更清爽的终端日志。"""

    def __init__(self, output: Callable[[str], None] = print) -> None:
        self._output = output
        self._last_location = "未知位置"

    def set_output(self, output: Callable[[str], None]) -> None:
        self._output = output

    def describe_current(self) -> str:
        return self._last_location

    def emit(self, topic: str, sender: str, payload: dict[str, Any]) -> None:
        self.handle_message(Message(topic=topic, sender=sender, payload=payload))

    def handle_message(self, message: Message) -> None:
        self._update_location(message)
        rendered = self._render(message)
        if rendered:
            self._output(rendered)

    def _update_location(self, message: Message) -> None:
        topic = message.topic
        sender = message.sender
        payload = message.payload

        if topic == "workflow.command.started":
            self._last_location = f"{_action_label(payload.get('action'))} / 开始"
            return
        if topic == "workflow.stage.started":
            self._last_location = _stage_label(str(payload.get("stage", "workflow")))
            return
        if topic == "workflow.stage.skipped":
            self._last_location = _stage_label(str(payload.get("stage", "workflow")))
            return
        if topic == "agent.llm.requested":
            self._last_location = f"{_role_label(sender)} / 等待模型"
            return
        if topic == "agent.llm.stream.started":
            self._last_location = f"{_role_label(sender)} / 接收输出"
            return
        if topic == "agent.tool.requested":
            self._last_location = f"{_role_label(sender)} / {_tool_label(payload.get('tool'))}"
            return
        if topic == "agent.started":
            self._last_location = f"{_role_label(sender)} / 开始"

    def _render(self, message: Message) -> str | None:
        topic = message.topic
        sender = message.sender
        payload = message.payload

        if topic.startswith("workflow."):
            return self._render_workflow(topic, payload)
        if topic.startswith("agent."):
            return self._render_agent(topic, sender, payload)
        if topic == "sim.completed":
            passed = bool(payload.get("passed"))
            tone = "success" if passed else "error"
            return f"  {badge('验证', tone)} 仿真{'通过' if passed else '失败'}"
        if topic == "review.completed":
            passed = bool(payload.get("passed"))
            tone = "success" if passed else "warn"
            failure_class = str(payload.get("failure_class", "") or "待修复")
            if passed:
                return f"  {badge('分析', tone)} 无需修复"
            owner = str(payload.get("primary_owner", "") or "unknown")
            kind = str(payload.get("primary_kind", "") or "unknown")
            return f"  {badge('分析', tone)} {failure_class} · {owner}/{kind}"
        if topic == "decision.summary":
            owner = str(payload.get("primary_owner", "") or "unknown")
            kind = str(payload.get("primary_kind", "") or "unknown")
            rerun_plan = str(payload.get("rerun_plan", "") or "unknown")
            return f"  {badge('决策', 'info')} {owner}/{kind} → {rerun_plan}"
        if topic == "rtl.drafted":
            tone = "success" if payload.get("success") else "error"
            path = payload.get("path", "artifacts/module.v")
            return f"  {badge('RTL', tone)} 已生成 {value(str(path), 'muted')}"
        if topic == "spec.extracted":
            spec = payload.get("spec", {})
            confidence = spec.get("confidence", "未知") if isinstance(spec, dict) else "未知"
            return f"  {badge('规格', 'info')} 已解析，置信度 {value(str(confidence), 'accent')}"
        return None

    def _render_workflow(self, topic: str, payload: dict[str, Any]) -> str:
        if topic == "workflow.command.started":
            action = _action_label(payload.get("action"))
            detail = []
            if payload.get("module_name"):
                detail.append(f"模块 {value(str(payload['module_name']), 'accent')}")
            if payload.get("run_id"):
                detail.append(f"运行 {value(str(payload['run_id']), 'muted')}")
            if payload.get("runs_dir"):
                detail.append(f"目录 {value(str(payload['runs_dir']), 'muted')}")
            suffix = f" · {' · '.join(detail)}" if detail else ""
            return f"{badge('开始', 'info')} {action}{suffix}"

        if topic == "workflow.command.completed":
            action = _action_label(payload.get("action"))
            status = str(payload.get("status", "完成"))
            tone = status_tone(status)
            elapsed = _format_elapsed(payload.get("elapsed"))
            path = f" · {value(str(payload['path']), 'muted')}" if payload.get("path") else ""
            return f"{badge('完成', tone)} {action} · 状态 {value(_status_label(status), tone)}{elapsed}{path}"

        if topic == "workflow.command.failed":
            action = _action_label(payload.get("action"))
            stage = _stage_label(str(payload.get("stage", "未知阶段")))
            error = str(payload.get("error", "未知错误"))
            return f"{badge('失败', 'error')} {action} · {stage} · {value(_clip(error), 'error')}"

        if topic == "workflow.command.interrupted":
            action = _action_label(payload.get("action"))
            location = str(payload.get("location", "未知位置"))
            return f"{badge('中断', 'warn')} {action} · 停在 {value(location, 'muted')}"

        if topic == "workflow.stage.started":
            return f"  {badge('步骤', 'info')} {_stage_label(str(payload.get('stage', 'stage')))}"

        if topic == "workflow.stage.completed":
            stage = _stage_label(str(payload.get("stage", "stage")))
            status = str(payload.get("status", "")) if payload.get("status") else ""
            tone = status_tone(status) if status else "success"
            status_text = f" · {value(_status_label(status), tone)}" if status else ""
            return f"  {badge('完成', tone)} {stage}{status_text}{_format_elapsed(payload.get('elapsed'))}"

        if topic == "workflow.stage.failed":
            stage = _stage_label(str(payload.get("stage", "stage")))
            error = str(payload.get("error", "未知错误"))
            return f"  {badge('失败', 'error')} {stage} · {value(_clip(error), 'error')}"

        if topic == "workflow.stage.blocked":
            stage = _stage_label(str(payload.get("stage", "stage")))
            reason = str(payload.get("reason", "需要补充信息"))
            return f"  {badge('阻断', 'warn')} {stage} · {value(_clip(reason), 'warn')}"

        if topic == "workflow.stage.skipped":
            stage = _stage_label(str(payload.get("stage", "stage")))
            reason = str(payload.get("reason", "按当前策略跳过"))
            return f"  {badge('跳过', 'muted')} {stage} · {value(_clip(reason), 'muted')}"

        if topic == "workflow.report.written":
            return f"  {badge('报告', 'success')} {value(str(payload.get('path', '')), 'muted')}"

        if topic == "workflow.evaluate.scanned":
            valid = payload.get("valid_reports", 0)
            skipped = payload.get("skipped_reports", 0)
            return f"  {badge('扫描', 'info')} 有效 {value(str(valid), 'accent')} · 跳过 {value(str(skipped), 'muted')}"

        return f"{badge('进度', 'info')} {topic}"

    def _render_agent(self, topic: str, sender: str, payload: dict[str, Any]) -> str | None:
        role = _role_label(sender)
        if topic == "agent.started":
            return f"    {badge(role, 'muted')} 启动"
        if topic == "agent.llm.requested":
            return f"    {badge(role, 'muted')} 请求模型 · 第 {payload.get('round', '?')} 轮"
        if topic == "agent.llm.stream.started":
            return f"    {badge(role, 'info')} 已收到首个输出块"
        if topic == "agent.tool.completed":
            success = bool(payload.get("success"))
            tone = "success" if success else "warn"
            tool = _tool_label(payload.get("tool"))
            return f"    {badge(role, tone)} {tool}{'通过' if success else '需调整'}"
        if topic == "agent.completed":
            success = bool(payload.get("success"))
            tone = "success" if success else "warn"
            calls = f"模型 {payload.get('llm_calls', 0)} 次 · 工具 {payload.get('tool_calls', 0)} 次"
            suffix = " · 达到轮次上限" if payload.get("max_iter_reached") else ""
            return f"    {badge(role, tone)} 完成 · {calls}{suffix}"
        if topic == "agent.failed":
            return f"    {badge(role, 'error')} 失败 · {value(_clip(str(payload.get('error', '未知错误'))), 'error')}"
        return None


def _action_label(action: object) -> str:
    return _ACTION_LABELS.get(str(action), str(action or "工作流"))


def _stage_label(stage: str) -> str:
    if stage.startswith("repair_round_"):
        return f"修复第 {stage.rsplit('_', 1)[-1]} 轮"
    return _STAGE_LABELS.get(stage, stage)


def _role_label(role: str) -> str:
    return _ROLE_LABELS.get(role, role)


def _tool_label(tool: object) -> str:
    return _TOOL_LABELS.get(str(tool), str(tool or "工具"))


def _status_label(status: str) -> str:
    labels = {
        "verification_passed": "验证通过",
        "verification_failed": "验证失败",
        "spec_blocked": "规格阻断",
        "report_refreshed": "报告已刷新",
        "completed": "完成",
    }
    return labels.get(status, status)


def _format_elapsed(raw: object) -> str:
    if raw in (None, ""):
        return ""
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return ""
    return f" · {value(f'{seconds:.1f}s', 'muted')}"


def _clip(text: str, limit: int = 96) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 1] + "…"
