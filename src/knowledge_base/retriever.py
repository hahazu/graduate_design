"""KB Retriever：基于关键词评分的轻量级检索器。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .loader import load_all


class KBRetriever:
    """关键词匹配检索器，无外部依赖。"""

    def __init__(self, kb_dir: Path) -> None:
        self._entries = load_all(kb_dir)

    def retrieve(
        self,
        query: str,
        target_kind: str = "",
        tags: list[str] | None = None,
        top_n: int = 3,
    ) -> list[dict[str, Any]]:
        """返回与 query 最相关的前 top_n 条 KB 条目。

        评分规则：
        - exact target_kind match → +3.0
        - keyword overlap          → +1.0/词
        - description 词重叠       → +0.5/词
        - 端口名重叠               → +0.3/词
        """
        query_tokens = set(re.split(r"[\s_\-,./]+", query.lower()))
        query_tokens.discard("")

        scored: list[tuple[float, dict[str, Any]]] = []
        for entry in self._entries:
            if tags and not set(entry.get("tags", [])) & set(tags):
                continue
            score = self._score(entry, query_tokens, target_kind)
            if score > 0:
                scored.append((score, entry))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [e for _, e in scored[:top_n]]

    @staticmethod
    def _score(
        entry: dict[str, Any],
        query_tokens: set[str],
        target_kind: str,
    ) -> float:
        score = 0.0

        # exact alias match
        if target_kind:
            aliases = {a.lower() for a in entry.get("aliases", [])}
            aliases.add(entry.get("id", "").lower())
            if target_kind.lower() in aliases:
                score += 3.0

        # keyword overlap
        kw_tokens: set[str] = set()
        for kw in entry.get("keywords", []):
            kw_tokens.update(re.split(r"[\s_\-,./]+", kw.lower()))
        kw_tokens.discard("")
        score += len(query_tokens & kw_tokens) * 1.0

        # description overlap
        desc_tokens = set(re.split(r"[\s_\-,./]+", entry.get("description", "").lower()))
        desc_tokens.discard("")
        score += len(query_tokens & desc_tokens) * 0.5

        # port name overlap
        port_names = {p["name"].lower() for p in entry.get("ports", [])}
        score += len(query_tokens & port_names) * 0.3

        return score

    @staticmethod
    def format_context(entries: list[dict[str, Any]], max_chars: int = 3000) -> str:
        """将检索结果格式化为 LLM prompt 注入用的紧凑文本块。"""
        parts: list[str] = []
        total = 0
        for entry in entries:
            section = _format_entry(entry)
            if total + len(section) > max_chars:
                break
            parts.append(section)
            total += len(section)
        return "\n".join(parts)


def _format_entry(entry: dict[str, Any]) -> str:
    lines = [f"### KB: {entry.get('name', entry['id'])} [{entry['id']}]"]
    lines.append(f"Spec: {entry.get('spec_source', '')}")
    lines.append(f"描述: {entry.get('description', '')}")

    ports = entry.get("ports", [])
    if ports:
        port_strs = [
            f"{p['name']}({p['direction']},{p['width']}b)"
            for p in ports
        ]
        lines.append("端口: " + ", ".join(port_strs))

    lines.append(f"时序: {entry.get('timing', '')}")

    constraints = entry.get("constraints", [])
    if constraints:
        lines.append("约束:")
        for c in constraints:
            lines.append(f"  - {c}")

    hints = entry.get("rtl_hints", [])
    if hints:
        lines.append("RTL提示:")
        for h in hints:
            lines.append(f"  - {h}")

    tb_patterns = entry.get("tb_patterns", [])
    if tb_patterns:
        lines.append("TB模式:")
        for p in tb_patterns:
            lines.append(f"  - {p}")

    return "\n".join(lines)
