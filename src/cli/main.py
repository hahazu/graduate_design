"""CLI 主入口。"""

from __future__ import annotations

import argparse
from pathlib import Path

from src.common.terminal_ui import badge, label, value
from src.common.io import read_json
from src.chat.repl import (
    format_evaluate_report_summary,
    format_run_report_summary,
    run_chat_once,
    run_chat_repl,
)
from src.orchestrator.workflow import WorkflowOrchestrator


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""

    parser = argparse.ArgumentParser(
        prog="graduate_design",
        description="毕业设计系统架构与多智能体骨架 CLI。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    generate_parser = subparsers.add_parser("generate", help="创建一次新的规格驱动运行。")
    generate_parser.add_argument("--module", help="可选模块命名提示，不再决定目标类型。")
    source_group = generate_parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument("--spec-file", help="规格 Markdown 文件路径。")
    source_group.add_argument("--spec-text", help="直接输入规格文本。")

    repair_parser = subparsers.add_parser("repair", help="登记修复轮次请求。")
    repair_group = repair_parser.add_mutually_exclusive_group(required=True)
    repair_group.add_argument("--run-id", help="运行编号。")
    repair_group.add_argument("--run-path", help="运行目录路径。")
    repair_parser.add_argument("--max-rounds", type=int, default=1, help="本次最多执行的修复轮次。")

    evaluate_parser = subparsers.add_parser("evaluate", help="聚合运行报告。")
    evaluate_parser.add_argument("--runs-dir", help="待聚合的运行目录，默认使用项目 runs 目录。")

    report_parser = subparsers.add_parser("report", help="重建单次运行报告。")
    report_group = report_parser.add_mutually_exclusive_group(required=True)
    report_group.add_argument("--run-id", help="运行编号。")
    report_group.add_argument("--run-path", help="运行目录路径。")

    chat_parser = subparsers.add_parser("chat", help="启动问答式常驻 REPL。")
    chat_parser.add_argument("--query", help="单轮执行的自然语言请求。")

    return parser


def read_spec_text(spec_file: str | None, spec_text: str | None) -> str:
    """读取规格文本。"""

    if spec_text:
        return spec_text
    if not spec_file:
        raise ValueError("必须提供规格文件或规格文本。")
    return Path(spec_file).read_text(encoding="utf-8")


def main() -> int:
    """CLI 入口函数。"""

    parser = build_parser()
    args = parser.parse_args()
    project_root = Path(__file__).resolve().parents[2]
    orchestrator = WorkflowOrchestrator(project_root)

    try:
        if args.command == "generate":
            spec_text = read_spec_text(args.spec_file, args.spec_text)
            run_dir = orchestrator.generate(module_name=args.module, spec_text=spec_text)
            payload = read_json(run_dir / "reports" / "run_report.json")
            print(format_run_report_summary("generate", payload, run_dir))
            return 0

        if args.command == "repair":
            run_dir = orchestrator.repair(
                run_id=getattr(args, "run_id", None),
                run_path=getattr(args, "run_path", None),
                max_rounds=args.max_rounds,
            )
            payload = read_json(run_dir / "reports" / "run_report.json")
            print(format_run_report_summary("repair", payload, run_dir))
            return 0

        if args.command == "evaluate":
            result_dir = orchestrator.evaluate(runs_dir=args.runs_dir)
            payload = read_json(result_dir / "summary.json")
            print(format_evaluate_report_summary(payload, result_dir))
            return 0

        if args.command == "report":
            run_dir = orchestrator.rebuild_report(
                run_id=getattr(args, "run_id", None),
                run_path=getattr(args, "run_path", None),
            )
            payload = read_json(run_dir / "reports" / "run_report.json")
            print(format_run_report_summary("report", payload, run_dir))
            return 0

        if args.command == "chat":
            if args.query:
                result = run_chat_once(
                    query=args.query,
                    orchestrator=orchestrator,
                    project_root=project_root,
                    output_func=print,
                )
                print(result.stdout_summary)
                return 0 if result.ok else (130 if result.action == "interrupted" else 1)
            return run_chat_repl(
                orchestrator=orchestrator,
                project_root=project_root,
            )
    except KeyboardInterrupt:
        print(
            f"{badge('中断', 'warn')} 命令已停止\n"
            f"{label('位置')} {value(orchestrator.describe_progress_location(), 'muted')}"
        )
        return 130
    except Exception as error:
        print(
            f"{badge('失败', 'error')} 命令执行失败\n"
            f"{label('位置')} {value(orchestrator.describe_progress_location(), 'muted')}\n"
            f"{label('原因')} {value(str(error), 'error')}"
        )
        return 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
