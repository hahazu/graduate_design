"""运行报告生成。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from src.common.schemas import RunReport, dataclass_to_dict


def build_run_report(
    run_id: str,
    module_name: str,
    command: str,
    status: str,
    summary: str,
    repair_rounds: int,
    run_path: Path,
    state_files: list[str],
    artifact_files: list[str],
    report_files: list[str],
    notes: list[str] | None = None,
    input_spec_summary: str = "",
    role_collaboration_summary: list[str] | None = None,
    compile_result: str = "",
    simulation_result: str = "",
    failure_classification: str = "",
    termination_condition: str = "",
    last_failure_round: int = 0,
    primary_owner: str = "",
    primary_kind: str = "",
    rerun_plan: str = "",
) -> RunReport:
    """构造结构化运行报告对象。"""

    return RunReport(
        run_id=run_id,
        module_name=module_name,
        command=command,
        status=status,
        summary=summary,
        repair_rounds=repair_rounds,
        generated_at=datetime.now().isoformat(timespec="seconds"),
        run_path=str(run_path),
        state_files=state_files,
        artifact_files=artifact_files,
        report_files=report_files,
        notes=notes or [],
        input_spec_summary=input_spec_summary,
        role_collaboration_summary=role_collaboration_summary or [],
        compile_result=compile_result,
        simulation_result=simulation_result,
        failure_classification=failure_classification,
        termination_condition=termination_condition,
        last_failure_round=last_failure_round,
        primary_owner=primary_owner,
        primary_kind=primary_kind,
        rerun_plan=rerun_plan,
    )


def report_from_dict(payload: dict[str, object]) -> RunReport:
    """将持久化 JSON 载荷恢复为报告对象。"""

    return RunReport(
        run_id=str(payload.get("run_id", "")),
        module_name=str(payload.get("module_name", "")),
        command=str(payload.get("command", "")),
        status=str(payload.get("status", "")),
        summary=str(payload.get("summary", "")),
        repair_rounds=int(payload.get("repair_rounds", 0) or 0),
        generated_at=str(payload.get("generated_at", "")),
        run_path=str(payload.get("run_path", "")),
        state_files=[str(item) for item in payload.get("state_files", []) or []],
        artifact_files=[str(item) for item in payload.get("artifact_files", []) or []],
        report_files=[str(item) for item in payload.get("report_files", []) or []],
        notes=[str(item) for item in payload.get("notes", []) or []],
        input_spec_summary=str(payload.get("input_spec_summary", "")),
        role_collaboration_summary=[
            str(item) for item in payload.get("role_collaboration_summary", []) or []
        ],
        compile_result=str(payload.get("compile_result", "")),
        simulation_result=str(payload.get("simulation_result", "")),
        failure_classification=str(payload.get("failure_classification", "")),
        termination_condition=str(payload.get("termination_condition", "")),
        last_failure_round=int(payload.get("last_failure_round", 0) or 0),
        primary_owner=str(payload.get("primary_owner", "")),
        primary_kind=str(payload.get("primary_kind", "")),
        rerun_plan=str(payload.get("rerun_plan", "")),
    )


def render_markdown_report(report: RunReport) -> str:
    """渲染 Markdown 报告。"""

    return f"""# 运行报告

## 基本信息

- 运行编号：`{report.run_id}`
- 模块名称：`{report.module_name}`
- 触发命令：`{report.command}`
- 当前状态：`{report.status}`
- 修复轮次：`{report.repair_rounds}`
- 生成时间：`{report.generated_at}`
- 运行目录：`{report.run_path}`

## 执行摘要

{report.summary}

## 输入规格摘要

{report.input_spec_summary or "未记录。"}

## 角色协作摘要

{chr(10).join(f"- {item}" for item in report.role_collaboration_summary) if report.role_collaboration_summary else "- 未记录。"}

## 编译结果

{report.compile_result or "未执行。"}

## 仿真结果

{report.simulation_result or "未执行。"}

## 结论

{_render_verdict(report)}

## 状态文件

{chr(10).join(f"- `{item}`" for item in report.state_files)}

## 工件文件

{chr(10).join(f"- `{item}`" for item in report.artifact_files)}

## 报告文件

{chr(10).join(f"- `{item}`" for item in report.report_files)}

## 备注

{chr(10).join(f"- {item}" for item in report.notes) if report.notes else "- 无"}
"""


def report_to_dict(report: RunReport) -> dict[str, object]:
    """将报告对象转换为字典。"""

    return dataclass_to_dict(report)


def _render_verdict(report: RunReport) -> str:
    """按通过/失败分别渲染结论块。"""

    if report.status == "verification_passed":
        lines = [
            "- 结论：通过",
            f"- 当前轮次：{report.repair_rounds}",
        ]
        return "\n".join(lines)

    lines = [
        f"- 失败分类：{report.failure_classification or '未分类'}",
        f"- 主责任方：{report.primary_owner or '未判定'}",
        f"- 主问题类型：{report.primary_kind or '未判定'}",
        f"- 下一步路由：{report.rerun_plan or '未判定'}",
        f"- 最近失败轮次：{report.last_failure_round or report.repair_rounds}",
        f"- 终止条件：{report.termination_condition or '未判断'}",
    ]
    return "\n".join(lines)
