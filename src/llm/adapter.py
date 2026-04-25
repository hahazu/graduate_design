"""轻量 Anthropic 兼容模型适配层。"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

try:
    from dotenv import load_dotenv
    DOTENV_AVAILABLE = True
except ImportError:
    DOTENV_AVAILABLE = False

    def load_dotenv(*_args: Any, **_kwargs: Any) -> bool:
        return False

try:
    from anthropic import Anthropic
    ANTHROPIC_SDK_AVAILABLE = True
except ImportError:
    ANTHROPIC_SDK_AVAILABLE = False
    Anthropic = None  # type: ignore[assignment]


class LLMNotConfiguredError(RuntimeError):
    """LLM 未配置时抛出，不再 fallback 到规则引擎。"""


class LLMAdapterError(RuntimeError):
    """统一封装模型调用错误。"""


@dataclass
class ToolDefinition:
    """工具定义，用于 Anthropic tool use。"""

    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ToolUseBlock:
    """LLM 发起的工具调用。"""

    tool_use_id: str
    name: str
    input: dict[str, Any]


@dataclass
class LLMResponse:
    """模型调用返回值。"""

    text: str
    model: str
    provider: str
    attempts: int
    stop_reason: str | None = None
    tool_calls: list[ToolUseBlock] = field(default_factory=list)


class LLMAdapter:
    """统一管理 Anthropic 兼容模型调用。"""

    PROJECT_ROOT = Path(__file__).resolve().parents[2]
    SDK_MAX_RETRIES = 0

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        client: Any | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.dotenv_loaded = self._load_project_dotenv()
        self.api_key = api_key if api_key is not None else os.getenv("ANTHROPIC_API_KEY", "")
        self.model = model if model is not None else os.getenv("MODEL_ID", "")
        self.base_url = base_url if base_url is not None else os.getenv("ANTHROPIC_BASE_URL")
        self.provider = "anthropic-compatible"
        self.sleep_fn = sleep_fn or time.sleep
        self.client = client if client is not None else self._build_client()

    def _load_project_dotenv(self) -> bool:
        """优先加载项目根目录 `.env`，避免依赖当前工作目录。"""

        if not DOTENV_AVAILABLE:
            return False
        env_path = self.PROJECT_ROOT / ".env"
        if env_path.exists():
            return bool(load_dotenv(dotenv_path=env_path, override=True))
        return bool(load_dotenv(override=True))

    def _build_client(self) -> Any | None:
        if not self.is_configured() or Anthropic is None:
            return None
        kwargs: dict[str, Any] = {
            "api_key": self.api_key,
            "max_retries": self.SDK_MAX_RETRIES,
        }
        if self.base_url:
            kwargs["base_url"] = self.base_url
        return Anthropic(**kwargs)

    def is_configured(self) -> bool:
        return bool(self.api_key and self.model)

    def is_available(self) -> bool:
        return self.client is not None and self.is_configured()

    def _build_unavailable_message(self) -> str:
        """根据真实失败原因构造提示，避免把缺依赖误报为缺配置。"""

        details: list[str] = []
        if not DOTENV_AVAILABLE:
            details.append(
                "当前 Python 环境缺少 `python-dotenv`，项目 `.env` 不会被自动加载。"
            )
        if not ANTHROPIC_SDK_AVAILABLE:
            details.append(
                "当前 Python 环境缺少 `anthropic` SDK，无法创建模型客户端。"
            )

        missing_vars: list[str] = []
        if not self.api_key:
            missing_vars.append("ANTHROPIC_API_KEY")
        if not self.model:
            missing_vars.append("MODEL_ID")
        if missing_vars:
            env_path = self.PROJECT_ROOT / ".env"
            details.append(
                f"缺少配置：{', '.join(missing_vars)}。已尝试从 `{env_path}` 加载。"
            )

        if not details:
            details.append("模型客户端初始化失败，请检查网络、Base URL 与鉴权配置。")

        details.append(
            "请确认当前命令使用的是正确的 Python 解释器，并执行 `python -m pip install -r requirements.txt`。"
        )
        return "LLM 不可用，无法继续。 " + " ".join(details)

    def require_available(self) -> None:
        """不可用时直接抛出 LLMNotConfiguredError，不做任何 fallback。"""
        if not self.is_available():
            raise LLMNotConfiguredError(self._build_unavailable_message())

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 4096,
        max_retries: int = 1,
        max_continuations: int = 2,
        on_text_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        """执行一次带重试和截断续写的文本生成。LLM 不可用时直接失败。"""

        self.require_available()

        messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
        attempts = 0
        fragments: list[str] = []
        final_stop_reason: str | None = None

        while True:
            if on_text_delta is None:
                response = self._call_with_retry(
                    system_prompt=system_prompt,
                    messages=messages,
                    max_tokens=max_tokens,
                    max_retries=max_retries,
                )
                text, stop_reason = self._extract_text_and_stop_reason(response)
            else:
                text, stop_reason = self._stream_text_with_retry(
                    system_prompt=system_prompt,
                    messages=messages,
                    max_tokens=max_tokens,
                    max_retries=max_retries,
                    on_text_delta=on_text_delta,
                )
            attempts += 1
            fragments.append(text)
            final_stop_reason = stop_reason
            if stop_reason != "max_tokens" or max_continuations <= 0:
                break
            max_continuations -= 1
            messages.extend(
                [
                    {"role": "assistant", "content": text},
                    {
                        "role": "user",
                        "content": "上一次输出被截断，请只继续剩余内容，不要重复已输出的部分。",
                    },
                ]
            )

        return LLMResponse(
            text="".join(fragments).strip(),
            model=self.model,
            provider=self.provider,
            attempts=attempts,
            stop_reason=final_stop_reason,
        )

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 4096,
        max_retries: int = 1,
        max_continuations: int = 0,
        on_text_delta: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """执行一次 JSON 生成并解析结果。"""

        response = self.generate_text(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=max_tokens,
            max_retries=max_retries,
            max_continuations=max_continuations,
            on_text_delta=on_text_delta,
        )
        return self.extract_json_object(response.text)

    def _build_system_param(self, system_prompt: str) -> Any:
        """构建 system 参数；Claude 模型启用 prompt caching，其他模型传字符串。"""
        if "claude" in self.model.lower():
            return [{"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}]
        return system_prompt

    def generate_with_tools(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition],
        max_tokens: int = 4096,
        max_retries: int = 1,
        max_continuations: int = 2,
    ) -> LLMResponse:
        """执行带工具调用的 LLM 对话，返回文本或工具调用列表。"""

        self.require_available()

        tool_defs = [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": t.input_schema,
            }
            for t in tools
        ]
        system_param = self._build_system_param(system_prompt)
        extra_headers = {"anthropic-beta": "prompt-caching-2024-07-31"} if "claude" in self.model.lower() else {}

        current_messages = list(messages)
        attempts = 0
        fragments: list[str] = []

        while True:
            response_payload: LLMResponse | None = None
            for attempt in range(max_retries + 1):
                try:
                    response = self.client.messages.create(
                        model=self.model,
                        system=system_param,
                        messages=current_messages,
                        tools=tool_defs,
                        max_tokens=max_tokens,
                        **({"extra_headers": extra_headers} if extra_headers else {}),
                    )
                    text_parts: list[str] = []
                    tool_calls: list[ToolUseBlock] = []
                    for block in getattr(response, "content", []):
                        block_type = getattr(block, "type", None)
                        if block_type == "text":
                            text_parts.append(str(getattr(block, "text", "")))
                        elif block_type == "tool_use":
                            tool_calls.append(
                                ToolUseBlock(
                                    tool_use_id=str(getattr(block, "id", "")),
                                    name=str(getattr(block, "name", "")),
                                    input=dict(getattr(block, "input", {})),
                                )
                            )
                        elif isinstance(block, dict) and block.get("type") == "text":
                            text_parts.append(str(block.get("text", "")))
                    response_payload = LLMResponse(
                        text=" ".join(text_parts).strip(),
                        model=self.model,
                        provider=self.provider,
                        attempts=attempt + 1,
                        stop_reason=getattr(response, "stop_reason", None),
                        tool_calls=tool_calls,
                    )
                    break
                except Exception as error:
                    if attempt >= max_retries:
                        raise LLMAdapterError(f"工具调用失败：{error}") from error
                    self.sleep_fn(2**attempt)

            if response_payload is None:
                raise LLMAdapterError("工具调用重试耗尽。")

            attempts += response_payload.attempts
            if response_payload.tool_calls or response_payload.stop_reason != "max_tokens" or max_continuations <= 0:
                if fragments:
                    fragments.append(response_payload.text)
                    response_payload.text = "".join(fragments).strip()
                response_payload.attempts = attempts
                return response_payload

            fragments.append(response_payload.text)
            max_continuations -= 1
            current_messages = [
                *current_messages,
                {"role": "assistant", "content": response_payload.text},
                {
                    "role": "user",
                    "content": "上一次输出被截断，请只继续剩余内容，不要重复已输出的部分，也不要重新规划。",
                },
            ]

    def _call_with_retry(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        max_retries: int,
    ) -> Any:
        """执行带指数退避的模型调用。"""

        if self.client is None:
            raise LLMNotConfiguredError("模型客户端不可用，请配置 LLM。")

        system_param = self._build_system_param(system_prompt)
        extra_headers = {"anthropic-beta": "prompt-caching-2024-07-31"} if "claude" in self.model.lower() else {}

        last_error: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                return self.client.messages.create(
                    model=self.model,
                    system=system_param,
                    messages=messages,
                    max_tokens=max_tokens,
                    **({"extra_headers": extra_headers} if extra_headers else {}),
                )
            except Exception as error:
                last_error = error
                if attempt >= max_retries:
                    break
                self.sleep_fn(2**attempt)
        raise LLMAdapterError(f"模型调用失败：{last_error}") from last_error

    def _stream_text_with_retry(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        max_retries: int,
        on_text_delta: Callable[[str], None],
    ) -> tuple[str, str | None]:
        """对无工具文本生成启用流式输出；若流式不可用则回退为普通请求。"""

        if self.client is None:
            raise LLMNotConfiguredError("模型客户端不可用，请配置 LLM。")

        stream_fn = getattr(getattr(self.client, "messages", None), "stream", None)
        if not callable(stream_fn):
            response = self._call_with_retry(
                system_prompt=system_prompt,
                messages=messages,
                max_tokens=max_tokens,
                max_retries=max_retries,
            )
            text, stop_reason = self._extract_text_and_stop_reason(response)
            if text:
                on_text_delta(text)
            return text, stop_reason

        last_error: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                return self._stream_text_once(
                    system_prompt=system_prompt,
                    messages=messages,
                    max_tokens=max_tokens,
                    on_text_delta=on_text_delta,
                )
            except Exception as error:
                last_error = error
                if attempt >= max_retries:
                    try:
                        response = self._call_with_retry(
                            system_prompt=system_prompt,
                            messages=messages,
                            max_tokens=max_tokens,
                            max_retries=0,
                        )
                        text, stop_reason = self._extract_text_and_stop_reason(response)
                        if text:
                            on_text_delta(text)
                        return text, stop_reason
                    except Exception:
                        break
                self.sleep_fn(2**attempt)
        raise LLMAdapterError(f"模型调用失败：{last_error}") from last_error

    def _stream_text_once(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        on_text_delta: Callable[[str], None],
    ) -> tuple[str, str | None]:
        """执行单次流式文本生成，并累积为完整响应文本。"""

        if self.client is None:
            raise LLMNotConfiguredError("模型客户端不可用，请配置 LLM。")

        system_param = self._build_system_param(system_prompt)
        extra_headers = {"anthropic-beta": "prompt-caching-2024-07-31"} if "claude" in self.model.lower() else {}
        fragments: list[str] = []

        with self.client.messages.stream(
            model=self.model,
            system=system_param,
            messages=messages,
            max_tokens=max_tokens,
            **({"extra_headers": extra_headers} if extra_headers else {}),
        ) as stream:
            for delta in getattr(stream, "text_stream", []):
                chunk = str(delta or "")
                if not chunk:
                    continue
                fragments.append(chunk)
                on_text_delta(chunk)
            final_message = stream.get_final_message()

        text = "".join(fragments).strip()
        if not text:
            text, _ = self._extract_text_and_stop_reason(final_message)
            if text:
                on_text_delta(text)
        return text, getattr(final_message, "stop_reason", None)

    @staticmethod
    def _extract_text_and_stop_reason(response: Any) -> tuple[str, str | None]:
        """兼容对象与字典两类响应格式。"""

        if isinstance(response, dict):
            content = response.get("content", [])
            stop_reason = response.get("stop_reason")
        else:
            content = getattr(response, "content", [])
            stop_reason = getattr(response, "stop_reason", None)

        if isinstance(content, str):
            return content, stop_reason

        fragments: list[str] = []
        for block in content:
            if isinstance(block, str):
                fragments.append(block)
                continue
            if isinstance(block, dict) and block.get("type") == "text":
                fragments.append(str(block.get("text", "")))
                continue
            block_type = getattr(block, "type", None)
            if block_type == "text":
                fragments.append(str(getattr(block, "text", "")))
        return "".join(fragments).strip(), stop_reason

    @staticmethod
    def extract_json_object(text: str) -> dict[str, Any]:
        """从文本或代码块中抽取 JSON 对象。

        优先从 ```json ... ``` 代码块提取；回退到括号平衡扫描；
        再回退到 find/rfind 并做常见清洗（全角引号、尾随逗号、// 注释）。
        """

        normalized = (text or "").strip()
        if not normalized:
            raise LLMAdapterError("模型输出为空，无法解析 JSON。")

        candidates: list[str] = []
        for match in re.finditer(
            r"```(?:json|JSON)?\s*\n?(.*?)```", normalized, re.DOTALL
        ):
            block = match.group(1).strip()
            if block:
                candidates.append(block)

        for block in LLMAdapter._balanced_json_spans(normalized):
            candidates.append(block)

        start = normalized.find("{")
        end = normalized.rfind("}")
        if start >= 0 and end > start:
            candidates.append(normalized[start : end + 1])

        last_error: Exception | None = None
        for candidate in candidates:
            for cleaner in (lambda s: s, LLMAdapter._clean_json_like):
                try:
                    obj = json.loads(cleaner(candidate))
                except json.JSONDecodeError as error:
                    last_error = error
                    continue
                if isinstance(obj, dict):
                    return obj

        if last_error is None:
            raise LLMAdapterError("模型输出中未找到 JSON 对象。")
        raise LLMAdapterError(f"模型输出 JSON 解析失败：{last_error}") from last_error

    @staticmethod
    def _balanced_json_spans(text: str) -> list[str]:
        """按花括号平衡扫描，返回所有顶层 {...} 片段（忽略字符串内的括号）。"""

        spans: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            if text[i] != "{":
                i += 1
                continue
            depth = 0
            in_string = False
            escape = False
            start = i
            while i < n:
                ch = text[i]
                if in_string:
                    if escape:
                        escape = False
                    elif ch == "\\":
                        escape = True
                    elif ch == '"':
                        in_string = False
                else:
                    if ch == '"':
                        in_string = True
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            spans.append(text[start : i + 1])
                            i += 1
                            break
                i += 1
            else:
                break
        spans.sort(key=len, reverse=True)
        return spans

    @staticmethod
    def _clean_json_like(raw: str) -> str:
        """对常见 LLM 输出问题做温和修正，提升 json.loads 成功率。"""

        cleaned = raw
        cleaned = cleaned.replace("“", '"').replace("”", '"')
        cleaned = cleaned.replace("‘", "'").replace("’", "'")
        cleaned = re.sub(r"//[^\n]*", "", cleaned)
        cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL)
        cleaned = re.sub(r",\s*(?=[}\]])", "", cleaned)
        return cleaned
