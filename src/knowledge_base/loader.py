"""KB Loader：从 knowledge_base/ 目录加载所有 JSON 条目。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_all(kb_dir: Path) -> list[dict[str, Any]]:
    """加载 kb_dir/rv32i/*.json 中的所有知识库条目。

    格式错误的文件被静默跳过，不会导致流水线中断。
    """
    entries: list[dict[str, Any]] = []
    if not kb_dir.exists():
        return entries
    for subdir in ("rv32i",):
        target = kb_dir / subdir
        if not target.exists():
            continue
        for json_file in sorted(target.glob("*.json")):
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "id" in data:
                    entries.append(data)
            except (json.JSONDecodeError, OSError):
                pass
    return entries
