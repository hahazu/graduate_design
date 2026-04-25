"""文件读写工具，供 Agent 通过工具调用访问。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

_LOG_TAIL_LIMIT = 6000
_SPLIT_CLIP_LIMIT = 3000


def read_file(args: dict[str, Any], context: dict[str, Any]) -> str:
    """读取 run_dir 内的文件内容。"""
    run_dir: Path = context["run_dir"]
    rel_path = str(args.get("path", "") or "").strip()
    if not rel_path:
        return "[错误] 缺少 path。"
    target = (run_dir / rel_path).resolve()
    if not str(target).startswith(str(run_dir)):
        return "[错误] 路径越界，只能访问 run_dir 内部文件。"
    if not target.exists():
        return f"[错误] 文件不存在：{rel_path}"
    if target.is_dir():
        return f"[错误] 目标路径是目录，不可直接读取：{rel_path}"
    content = target.read_text(encoding="utf-8")
    paged = _read_with_line_window(args, rel_path, content)
    if paged is not None:
        return paged
    return _clip_read_content(target, rel_path, content)


def write_file(args: dict[str, Any], context: dict[str, Any]) -> str:
    """向 run_dir 内的文件写入内容。"""
    run_dir: Path = context["run_dir"]
    rel_path = str(args.get("path", "") or "").strip()
    content = str(args.get("content", ""))
    if not rel_path:
        return (
            "[错误] 缺少 path：本次 tool_use 的 input 为空。"
            "请在下一次 write_file 调用中，把参数完整放入 tool_use 的 input 字段，"
            "例如 input={\"path\": \"artifacts/tb.v\", \"content\": \"<完整 testbench>\"}，"
            "不要把 Verilog 代码放在普通 text 回复里。"
        )
    if not content:
        return (
            "[错误] write_file 收到 path 但 content 为空。"
            "请把完整的文件内容放入 tool_use input 的 content 字段再重试。"
        )
    target = (run_dir / rel_path).resolve()
    if not str(target).startswith(str(run_dir)):
        return "[错误] 路径越界。"
    if target.exists() and target.is_dir():
        return f"[错误] 目标路径是目录，不可直接写入：{rel_path or '.'}"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"已写入 {len(content)} 字符到 {rel_path}"


def replace_text(args: dict[str, Any], context: dict[str, Any]) -> str:
    """在 run_dir 内对文件执行精确文本替换。"""
    run_dir: Path = context["run_dir"]
    rel_path = str(args.get("path", "") or "").strip()
    old = str(args.get("old", ""))
    new = str(args.get("new", ""))
    count_arg = args.get("count", 1)

    if not rel_path:
        return "[错误] 缺少 path。"
    if not old:
        return "[错误] 缺少 old，无法执行空文本替换。"

    try:
        count = int(count_arg)
    except (TypeError, ValueError):
        return f"[错误] count 必须是整数，收到：{count_arg}"
    if count < 1:
        return f"[错误] count 必须大于等于 1，收到：{count}"

    target = (run_dir / rel_path).resolve()
    if not str(target).startswith(str(run_dir)):
        return "[错误] 路径越界。"
    if not target.exists():
        return f"[错误] 文件不存在：{rel_path}"
    if target.is_dir():
        return f"[错误] 目标路径是目录，不可直接替换：{rel_path}"

    content = target.read_text(encoding="utf-8")
    occurrences = content.count(old)
    if occurrences == 0:
        return f"[错误] 未找到待替换文本：{old[:80]}"
    if occurrences < count:
        return f"[错误] 待替换文本匹配次数不足：期望 {count} 次，实际 {occurrences} 次。"

    updated = content.replace(old, new, count)
    target.write_text(updated, encoding="utf-8")
    return f"已在 {rel_path} 中替换 {count} 处文本"


def _read_with_line_window(args: dict[str, Any], rel_path: str, content: str) -> str | None:
    """按行号或关键字返回定位片段，避免大文件一次性灌入上下文。"""

    start_line = _coerce_optional_int(args.get("start_line"))
    end_line = _coerce_optional_int(args.get("end_line"))
    around_line = _coerce_optional_int(args.get("around_line"))
    max_lines = _coerce_optional_int(args.get("max_lines")) or 80
    contains = str(args.get("contains", "") or "").strip()

    if start_line is None and end_line is None and around_line is None and not contains:
        return None

    lines = content.splitlines()
    total = len(lines)
    if total == 0:
        return ""

    if contains:
        matched_indexes = [
            index for index, line in enumerate(lines, start=1)
            if contains in line
        ]
        if not matched_indexes:
            return f"[错误] 未找到关键字：{contains}"
        focus_line = matched_indexes[0]
        start = max(1, focus_line - max_lines // 2)
        end = min(total, start + max_lines - 1)
        return _render_line_window(rel_path, lines, start, end, total)

    if around_line is not None:
        if around_line < 1 or around_line > total:
            return f"[错误] around_line 越界：{around_line}，文件总行数 {total}"
        start = max(1, around_line - max_lines // 2)
        end = min(total, start + max_lines - 1)
        return _render_line_window(rel_path, lines, start, end, total)

    start = start_line or 1
    end = end_line or min(total, start + max_lines - 1)
    if start < 1 or end < start:
        return f"[错误] 非法行范围：start_line={start} end_line={end}"
    if start > total:
        return f"[错误] start_line 越界：{start}，文件总行数 {total}"
    end = min(end, total)
    return _render_line_window(rel_path, lines, start, end, total)


def _render_line_window(rel_path: str, lines: list[str], start: int, end: int, total: int) -> str:
    """渲染带行号的文本窗口。"""

    body = "\n".join(
        f"{index:>5}: {lines[index - 1]}"
        for index in range(start, end + 1)
    )
    return f"[定位片段] {rel_path} 第 {start}-{end} 行 / 共 {total} 行\n{body}"


def _coerce_optional_int(raw: Any) -> int | None:
    """把可选整数参数解析为 int。"""

    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _clip_read_content(target: Path, rel_path: str, content: str) -> str:
    suffix = target.suffix.lower()
    if suffix == ".log":
        if len(content) <= _LOG_TAIL_LIMIT:
            return content
        return (
            f"[提示] 文件过长，已截断，仅保留末尾 {_LOG_TAIL_LIMIT} 字符：{rel_path}\n"
            + content[-_LOG_TAIL_LIMIT:]
        )

    if suffix in {".v", ".sv", ".json"}:
        if len(content) <= _SPLIT_CLIP_LIMIT * 2:
            return content
        head = content[:_SPLIT_CLIP_LIMIT]
        tail = content[-_SPLIT_CLIP_LIMIT:]
        return (
            f"[提示] 文件过长，已截断，保留前 {_SPLIT_CLIP_LIMIT} 与后 {_SPLIT_CLIP_LIMIT} 字符：{rel_path}\n"
            f"{head}\n...\n{tail}"
        )

    return content
