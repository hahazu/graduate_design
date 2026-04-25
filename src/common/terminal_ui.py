"""终端输出样式工具。"""

from __future__ import annotations

import os


def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    term = os.environ.get("TERM", "")
    return term not in {"", "dumb"}


_USE_COLOR = _supports_color()

_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"

_SLATE = "\033[38;5;245m"
_MINT = "\033[38;5;79m"
_AQUA = "\033[38;5;116m"
_AMBER = "\033[38;5;221m"
_CORAL = "\033[38;5;210m"
_ROSE = "\033[38;5;174m"


def style(text: str, *codes: str) -> str:
    """按需应用 ANSI 样式。"""
    if not _USE_COLOR or not codes:
        return text
    return "".join(codes) + text + _RESET


def badge(text: str, tone: str = "info") -> str:
    """渲染简短标签。"""
    palette = {
        "info": (_BOLD, _AQUA),
        "success": (_BOLD, _MINT),
        "warn": (_BOLD, _AMBER),
        "error": (_BOLD, _CORAL),
        "muted": (_DIM, _SLATE),
    }
    return style(text, *palette.get(tone, palette["info"]))


def label(text: str) -> str:
    """渲染字段标签。"""
    return style(text, _BOLD, _SLATE)


def value(text: str, tone: str = "plain") -> str:
    """渲染字段值。"""
    palette = {
        "plain": (),
        "success": (_MINT,),
        "warn": (_AMBER,),
        "error": (_CORAL,),
        "accent": (_AQUA,),
        "muted": (_DIM, _SLATE),
    }
    return style(text, *palette.get(tone, ()))


def section(title: str, tone: str = "info") -> str:
    """渲染分节标题。"""
    return f"{badge('▌', tone)} {style(title, _BOLD)}"


def status_tone(status: str | None) -> str:
    """按状态挑选颜色。"""
    normalized = str(status or "").lower()
    if "pass" in normalized or "完成" in normalized or "through" in normalized:
        return "success"
    if "block" in normalized or "warn" in normalized:
        return "warn"
    if "fail" in normalized or "error" in normalized or "失败" in normalized:
        return "error"
    return "info"
