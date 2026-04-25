"""常驻 REPL 与自然语言路由实现。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from src.common.io import read_json
from src.common.terminal_ui import badge, label, section, status_tone, value
from src.orchestrator.workflow import WorkflowOrchestrator

RUN_ID_PATTERN = re.compile(r"\b\d{8}-\d{6}-[A-Za-z0-9_-]+\b")
RUN_PATH_PATTERN = re.compile(r"(?P<path>(?:/|\.)?[^\s]*runs/[^\s]+)")
MODULE_HINT_PATTERNS = (
    re.compile(r"模块名(?:叫|为)\s*([A-Za-z0-9_/-]+)"),
    re.compile(r"命名为\s*([A-Za-z0-9_/-]+)"),
    re.compile(r"\bmodule\s+([A-Za-z0-9_/-]+)", re.IGNORECASE),
)
RECENT_RUN_PATTERN = re.compile(r"(上一次|最近一次|刚才那个|刚才的|上一轮)")
MAX_ROUNDS_PATTERNS = (
    re.compile(r"最多\s*(\d+)\s*轮"),
    re.compile(r"修复\s*(\d+)\s*轮"),
    re.compile(r"max-rounds\s*(\d+)", re.IGNORECASE),
)


@dataclass
class ChatSessionState:
    """记录单次 REPL 会话内的最近运行状态。"""

    last_run_id: str | None = None
    last_run_path: str | None = None
    last_module_name: str | None = None
    last_action: str | None = None


@dataclass
class ChatIntent:
    """自然语言路由后的结构化意图。"""

    action: str
    query: str
    module_name_hint: str | None = None
    spec_text: str | None = None
    run_id: str | None = None
    run_path: str | None = None
    max_rounds: int = 1
    runs_dir: str | None = None


@dataclass
class ChatResult:
    """一次聊天命令执行结果。"""

    action: str
    ok: bool
    stdout_summary: str
    run_dir: str | None = None
    result_dir: str | None = None
    report_path: str | None = None
    error: str | None = None


def run_chat_repl(
    orchestrator: WorkflowOrchestrator,
    project_root: Path,
    input_func: Callable[[str], str] = input,
    output_func: Callable[[str], None] = print,
) -> int:
    """启动常驻 REPL。"""

    state = ChatSessionState()
    _configure_progress_output(orchestrator, output_func)
    output_func(f"{section('graduate_design 交互模式')} 输入 {value('/help', 'accent')} 查看帮助，输入 {value('/exit', 'accent')} 退出。")
    while True:
        try:
            query = input_func("gd >> ")
        except (EOFError, KeyboardInterrupt):
            output_func("")
            break

        query = query.strip()
        if not query:
            continue

        if query in {"/exit", "/quit"}:
            break

        result = run_chat_once(
            query=query,
            orchestrator=orchestrator,
            project_root=project_root,
            session_state=state,
            output_func=output_func,
        )
        output_func(result.stdout_summary)
        if result.stdout_summary and not result.stdout_summary.endswith("\n"):
            output_func("")
    return 0


def run_chat_once(
    query: str,
    orchestrator: WorkflowOrchestrator,
    project_root: Path,
    session_state: ChatSessionState | None = None,
    output_func: Callable[[str], None] | None = None,
) -> ChatResult:
    """执行一次聊天请求。"""

    state = session_state or ChatSessionState()
    stripped = query.strip()
    if output_func is not None:
        _configure_progress_output(orchestrator, output_func)

    if stripped == "/help":
        return ChatResult(action="help", ok=True, stdout_summary=_render_help())
    if stripped == "/last":
        return ChatResult(action="last", ok=True, stdout_summary=_render_last(state))
    if stripped == "/runs":
        return ChatResult(action="runs", ok=True, stdout_summary=_render_runs(project_root))
    if stripped in {"/exit", "/quit"}:
        return ChatResult(action="exit", ok=True, stdout_summary=f"{badge('退出', 'muted')} 已结束本次会话")

    try:
        intent = parse_chat_intent(stripped, state, orchestrator=orchestrator)
        result = execute_chat_intent(intent, orchestrator)
    except KeyboardInterrupt:
        location = _describe_progress_location(orchestrator)
        return ChatResult(
            action="interrupted",
            ok=False,
            stdout_summary=f"{badge('中断', 'warn')} 执行被打断\n{label('位置')} {value(location, 'muted')}",
            error="KeyboardInterrupt",
        )
    except ValueError as error:
        return ChatResult(
            action="parse",
            ok=False,
            stdout_summary=(
                f"{badge('解析失败', 'error')} 我没能理解这条指令\n"
                f"{label('原因')} {value(str(error), 'error')}\n"
                f"{label('示例')} {_usage_example(stripped)}"
            ),
            error=str(error),
        )
    except Exception as error:  # pragma: no cover - 作为命令行兜底保护
        return ChatResult(
            action="runtime",
            ok=False,
            stdout_summary=(
                f"{badge('运行失败', 'error')} 命令没有成功执行\n"
                f"{label('原因')} {value(str(error), 'error')}"
            ),
            error=str(error),
        )

    _update_session_state(state, result, intent)
    return result


def parse_chat_intent(
    query: str,
    session_state: ChatSessionState,
    orchestrator: "WorkflowOrchestrator | None" = None,
) -> ChatIntent:
    """把自然语言解析为结构化动作。"""

    action = _detect_action(query, orchestrator)
    run_id = _extract_run_id(query)
    run_path = _extract_run_path(query)
    if not run_id and not run_path and RECENT_RUN_PATTERN.search(query):
        if session_state.last_run_id or session_state.last_run_path:
            run_id = session_state.last_run_id
            run_path = session_state.last_run_path
        else:
            raise ValueError("当前会话还没有最近一次运行，请先执行 generate，或显式提供 run-id / run-path。")

    if action in {"repair", "report"} and not (run_id or run_path):
        raise ValueError("repair / report 必须显式提供 run-id / run-path，或在会话内使用“上一次”。")

    return ChatIntent(
        action=action,
        query=query,
        module_name_hint=_extract_module_name_hint(query),
        spec_text=query if action == "generate" else None,
        run_id=run_id,
        run_path=run_path,
        max_rounds=_extract_max_rounds(query),
        runs_dir=_extract_runs_dir(query) if action == "evaluate" else None,
    )


def execute_chat_intent(intent: ChatIntent, orchestrator: WorkflowOrchestrator) -> ChatResult:
    """执行路由后的结构化动作。"""

    if intent.action == "generate":
        run_dir = orchestrator.generate(module_name=intent.module_name_hint, spec_text=intent.spec_text or intent.query)
        report_path = run_dir / "reports" / "run_report.json"
        payload = read_json(report_path)
        return ChatResult(
            action="generate",
            ok=True,
            stdout_summary=format_run_report_summary("generate", payload, run_dir),
            run_dir=str(run_dir),
            report_path=str(run_dir / "reports" / "run_report.md"),
        )

    if intent.action == "repair":
        run_dir = orchestrator.repair(
            run_id=intent.run_id,
            run_path=intent.run_path,
            max_rounds=intent.max_rounds,
        )
        payload = read_json(run_dir / "reports" / "run_report.json")
        ok = payload.get("status") in {"verification_passed", "report_refreshed"}
        return ChatResult(
            action="repair",
            ok=bool(ok),
            stdout_summary=format_run_report_summary("repair", payload, run_dir),
            run_dir=str(run_dir),
            report_path=str(run_dir / "reports" / "run_report.md"),
        )

    if intent.action == "report":
        run_dir = orchestrator.rebuild_report(
            run_id=intent.run_id,
            run_path=intent.run_path,
        )
        payload = read_json(run_dir / "reports" / "run_report.json")
        return ChatResult(
            action="report",
            ok=True,
            stdout_summary=format_run_report_summary("report", payload, run_dir),
            run_dir=str(run_dir),
            report_path=str(run_dir / "reports" / "run_report.md"),
        )

    if intent.action == "evaluate":
        result_dir = orchestrator.evaluate(runs_dir=intent.runs_dir)
        payload = read_json(result_dir / "summary.json")
        return ChatResult(
            action="evaluate",
            ok=True,
            stdout_summary=format_evaluate_report_summary(payload, result_dir),
            result_dir=str(result_dir),
            report_path=str(result_dir / "summary.md"),
        )

    raise ValueError(f"不支持的动作：{intent.action}")


def _detect_action(query: str, orchestrator: "WorkflowOrchestrator | None" = None) -> str:
    """用 LLM 识别动作意图；LLM 不可用时使用关键词快速路径。"""

    if orchestrator is not None and orchestrator.llm.is_available():
        try:
            result = orchestrator.llm.generate_json(
                system_prompt=(
                    "你是一个意图分类器。将用户输入分类为以下之一：\n"
                    "generate（生成新模块）/ repair（修复已有模块）/ "
                    "report（查看报告）/ evaluate（统计所有运行）。\n"
                    '只返回 JSON：{"action": "generate|repair|report|evaluate"}'
                ),
                user_prompt=query,
                max_tokens=64,
            )
            action = result.get("action", "generate")
            if action in ("generate", "repair", "report", "evaluate"):
                return action
        except Exception:
            pass

    lower = query.lower()
    if "repair" in lower or "修复" in query:
        return "repair"
    if "evaluate" in lower or "评测" in query or "统计" in query or "汇总" in query:
        return "evaluate"
    if "report" in lower or "报告" in query:
        return "report"
    return "generate"


def _extract_run_id(query: str) -> str | None:
    """提取运行编号。"""

    match = RUN_ID_PATTERN.search(query)
    return match.group(0) if match else None


def _extract_run_path(query: str) -> str | None:
    """提取运行路径。"""

    match = RUN_PATH_PATTERN.search(query)
    if not match:
        return None
    return match.group("path").rstrip("，。,.")


def _extract_module_name_hint(query: str) -> str | None:
    """提取模块命名提示。"""

    for pattern in MODULE_HINT_PATTERNS:
        match = pattern.search(query)
        if match:
            return match.group(1).strip().strip("，。,.")
    return None


def _extract_max_rounds(query: str) -> int:
    """提取 repair 轮次。"""

    for pattern in MAX_ROUNDS_PATTERNS:
        match = pattern.search(query)
        if match:
            return max(1, int(match.group(1)))
    return 1


def _extract_runs_dir(query: str) -> str | None:
    """提取评测目录。"""

    path = _extract_run_path(query)
    if path and "runs/" in path:
        return str(Path(path).parent if Path(path).name != "evaluation" else Path(path))
    return None


def format_run_report_summary(action: str, payload: dict[str, object], run_dir: Path) -> str:
    """格式化运行类摘要。"""

    status = payload.get("status")
    is_success = status in {"verification_passed", "report_refreshed"}
    tone = "success" if is_success else status_tone(str(status))
    action_label = {
        "generate": "生成",
        "repair": "修复",
        "report": "报告",
    }.get(action, action)
    lines = [
        section(f"{action_label}{'完成' if is_success else '结果'}", tone),
        f"{label('模块')} {value(str(payload.get('module_name', 'unknown')), 'accent')}",
        f"{label('运行')} {value(str(payload.get('run_id', run_dir.name)), 'muted')}",
        f"{label('状态')} {value(_display_status(status), tone)}",
        f"{label('编译')} {value(str(payload.get('compile_result', '未记录')), 'plain')}",
        f"{label('仿真')} {value(str(payload.get('simulation_result', '未记录')), 'plain')}",
        f"{label('报告')} {value(str(run_dir / 'reports' / 'run_report.md'), 'muted')}",
    ]
    if not is_success:
        lines.insert(
            6,
            f"{label('失败分类')} {value(str(payload.get('failure_classification', '未分类') or '无'), 'warn')}",
        )
    return "\n".join(lines)


def format_evaluate_report_summary(payload: dict[str, object], result_dir: Path) -> str:
    """格式化评测摘要。"""

    lines = [
        section("评测汇总", "info"),
        f"{label('运行数')} {value(str(payload.get('run_count', 0)), 'accent')}",
        f"{label('通过数')} {value(str(payload.get('pass_count', 0)), 'success')}",
        f"{label('通过率')} {value(str(payload.get('pass_rate', 0.0)), 'accent')}",
        f"{label('平均修复轮次')} {value(str(payload.get('average_repair_rounds', 0.0)), 'plain')}",
        f"{label('报告')} {value(str(result_dir / 'summary.md'), 'muted')}",
    ]
    return "\n".join(lines)


def _display_status(status: object) -> str:
    mapping = {
        "verification_passed": "验证通过",
        "verification_failed": "验证失败",
        "spec_blocked": "规格阻断",
        "report_refreshed": "报告已刷新",
        "completed": "完成",
    }
    return mapping.get(str(status or "unknown"), str(status or "unknown"))


def _render_help() -> str:
    """渲染帮助信息。"""

    return "\n".join(
        [
            section("帮助", "info"),
            "支持动作：",
            "直接输入规格，默认执行生成。",
            "包含“修复 / repair”会执行修复。",
            "包含“报告 / report”会查看报告。",
            "包含“评测 / 统计 / evaluate / 汇总”会执行评测汇总。",
            "",
            "基础命令：",
            "/help 查看帮助",
            "/last 查看本会话最近一次运行",
            "/runs 查看最近 5 个运行",
            "/exit 或 /quit 退出",
            "",
            "示例：",
            "实现一个 RV32I ALU，支持加减、与或异或和非法操作码默认清零。",
            "修复上一次，最多 2 轮。",
            "查看上一次的报告。",
            "统计当前所有运行。",
        ]
    )


def _render_last(session_state: ChatSessionState) -> str:
    """渲染最近一次运行信息。"""

    if not (session_state.last_run_id or session_state.last_run_path):
        return f"{badge('最近运行', 'muted')} 当前会话还没有运行记录。"
    return "\n".join(
        [
            section("最近运行", "info"),
            f"{label('动作')} {value(session_state.last_action or 'unknown', 'plain')}",
            f"{label('模块')} {value(session_state.last_module_name or 'unknown', 'accent')}",
            f"{label('运行 ID')} {value(session_state.last_run_id or 'unknown', 'muted')}",
            f"{label('路径')} {value(session_state.last_run_path or 'unknown', 'muted')}",
        ]
    )


def _render_runs(project_root: Path) -> str:
    """列出最近 5 个运行。"""

    runs_dir = project_root / "runs"
    candidates = [path for path in runs_dir.iterdir() if path.is_dir() and path.name != "evaluation"]
    lines = [section("最近运行列表", "info")]
    if not candidates:
        lines.append("当前没有运行记录。")
        return "\n".join(lines)

    for path in sorted(candidates, key=lambda item: item.name, reverse=True)[:5]:
        report_json = path / "reports" / "run_report.json"
        if report_json.exists():
            payload = read_json(report_json)
            module_name = payload.get("module_name", "unknown")
            status = payload.get("status", "unknown")
        else:
            module_name = "unknown"
            status = "unknown"
        lines.append(
            f"{value(path.name, 'muted')}  {value(str(module_name), 'accent')}  {value(str(status), status_tone(str(status)))}"
        )
    return "\n".join(lines)


def _update_session_state(session_state: ChatSessionState, result: ChatResult, intent: ChatIntent) -> None:
    """根据成功执行结果更新会话状态。"""

    if not result.ok:
        return
    session_state.last_action = result.action
    if result.action in {"generate", "repair", "report"} and result.run_dir:
        run_dir = Path(result.run_dir)
        session_state.last_run_id = run_dir.name
        session_state.last_run_path = str(run_dir)
        report_json = run_dir / "reports" / "run_report.json"
        if report_json.exists():
            payload = read_json(report_json)
            session_state.last_module_name = str(payload.get("module_name", session_state.last_module_name or "unknown"))
        elif intent.module_name_hint:
            session_state.last_module_name = intent.module_name_hint


def _usage_example(query: str) -> str:
    """根据失败输入返回最近的使用示例。"""

    if "修复" in query or "repair" in query.lower():
        return "修复 run 20260419-221046-rv32i_register_file，最多 2 轮。"
    if "报告" in query or "report" in query.lower():
        return "查看 run 20260419-221046-rv32i_register_file 的报告。"
    if "评测" in query or "统计" in query or "evaluate" in query.lower():
        return "统计当前所有运行。"
    return "实现一个 RV32I ALU，支持加减、与或异或和非法操作码默认清零。"


def _configure_progress_output(
    orchestrator: WorkflowOrchestrator,
    output_func: Callable[[str], None],
) -> None:
    if hasattr(orchestrator, "set_progress_output"):
        orchestrator.set_progress_output(output_func)


def _describe_progress_location(orchestrator: WorkflowOrchestrator) -> str:
    if hasattr(orchestrator, "describe_progress_location"):
        return str(orchestrator.describe_progress_location())
    return "unknown"
