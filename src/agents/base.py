"""Agent 基础类：LLM 驱动的自主推理与工具调用循环。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable

from src.llm.adapter import LLMAdapter, ToolDefinition, ToolUseBlock
from src.orchestrator.message_bus import MessageBus


@dataclass
class AgentResult:
    """Agent 完成一次任务的输出。"""

    role: str
    success: bool
    output: dict[str, Any]
    reasoning: str = ""
    tool_calls_made: list[str] = field(default_factory=list)
    llm_calls: int = 0
    error: str = ""


class BaseAgent(ABC):
    """所有 Agent 的基类：持有 LLM 适配器、工具集和消息总线。"""

    MAX_ITER = 8

    def __init__(
        self,
        llm: LLMAdapter,
        bus: MessageBus,
        tools: dict[str, Any] | None = None,
    ) -> None:
        self.llm = llm
        self.bus = bus
        self.tools: dict[str, Any] = tools or {}

    @property
    @abstractmethod
    def role_name(self) -> str: ...

    @property
    @abstractmethod
    def system_prompt(self) -> str: ...

    @property
    def tool_definitions(self) -> list[ToolDefinition]:
        return []

    @abstractmethod
    def run(self, task: dict[str, Any]) -> AgentResult: ...

    def _llm_text(
        self,
        user_prompt: str,
        max_tokens: int = 4096,
        system_prompt_override: str | None = None,
        max_retries: int = 1,
        max_continuations: int = 1,
    ) -> str:
        """单轮文本生成，LLM 不可用时立即失败。"""
        on_text_delta = self._build_text_delta_callback()
        resp = self.llm.generate_text(
            system_prompt=system_prompt_override or self.system_prompt,
            user_prompt=user_prompt,
            max_tokens=max_tokens,
            max_retries=max_retries,
            max_continuations=max_continuations,
            on_text_delta=on_text_delta,
        )
        return resp.text

    def _llm_json(
        self,
        user_prompt: str,
        max_tokens: int = 4096,
        system_prompt_override: str | None = None,
        max_retries: int = 1,
        max_continuations: int = 0,
    ) -> dict[str, Any]:
        """单轮 JSON 生成。"""
        on_text_delta = self._build_text_delta_callback()
        return self.llm.generate_json(
            system_prompt=system_prompt_override or self.system_prompt,
            user_prompt=user_prompt,
            max_tokens=max_tokens,
            max_retries=max_retries,
            max_continuations=max_continuations,
            on_text_delta=on_text_delta,
        )

    def _llm_with_tools(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 4096,
        system_prompt_override: str | None = None,
        max_retries: int = 1,
    ) -> tuple[str, list[ToolUseBlock]]:
        """带工具调用的 LLM 对话，返回 (text, tool_calls)。"""
        resp = self.llm.generate_with_tools(
            system_prompt=system_prompt_override or self.system_prompt,
            messages=messages,
            tools=self.tool_definitions,
            max_tokens=max_tokens,
            max_retries=max_retries,
        )
        return resp.text, resp.tool_calls

    def _run_tool_loop(
        self,
        initial_prompt: str,
        context: dict[str, Any],
        max_iter: int | None = None,
        system_prompt_override: str | None = None,
        max_tokens: int = 4096,
        llm_max_retries: int = 1,
        stop_after_successful_tools: set[str] | None = None,
    ) -> tuple[str, list[str], int, list[dict[str, Any]]]:
        """执行工具调用循环直到 LLM 停止请求工具。

        返回 (最终文本输出, 调用过的工具名列表, LLM 调用次数, 工具调用轨迹)

        stop_after_successful_tools：若本轮工具全部成功执行，且其中任一工具名命中该集合，
        则立即终止循环，不再请求模型——避免 LLM 在“任务已完成”之后继续发起多余回合。
        """
        tool_defs = self.tool_definitions
        iters = max_iter or self.MAX_ITER
        tool_names_used: list[str] = []
        tool_trace: list[dict[str, Any]] = []
        llm_call_count = 0
        last_text = ""
        terminal_tools = set(stop_after_successful_tools or ())

        self._emit("agent.started", {"has_tools": bool(tool_defs), "max_iter": iters})
        try:
            if not tool_defs:
                self._emit(
                    "agent.llm.requested",
                    {"round": 1, "with_tools": False, "max_tokens": max_tokens},
                )
                text = self._llm_text(
                    initial_prompt,
                    system_prompt_override=system_prompt_override,
                    max_tokens=max_tokens,
                    max_retries=llm_max_retries,
                )
                llm_call_count = 1
                self._emit(
                    "agent.llm.responded",
                    {"round": 1, "tool_calls": 0, "text_len": len(text or "")},
                )
                self._emit(
                    "agent.completed",
                    {"success": bool(text.strip()), "llm_calls": 1, "tool_calls": 0},
                )
                return text, [], 1, []

            messages: list[dict[str, Any]] = [{"role": "user", "content": initial_prompt}]
            for round_id in range(1, iters + 1):
                self._emit(
                    "agent.llm.requested",
                    {"round": round_id, "with_tools": True, "max_tokens": max_tokens},
                )
                text, tool_calls = self._llm_with_tools(
                    messages,
                    system_prompt_override=system_prompt_override,
                    max_tokens=max_tokens,
                    max_retries=llm_max_retries,
                )
                last_text = text
                llm_call_count += 1
                self._emit(
                    "agent.llm.responded",
                    {
                        "round": round_id,
                        "tool_calls": len(tool_calls),
                        "text_len": len(text or ""),
                    },
                )

                if not tool_calls:
                    self._emit(
                        "agent.completed",
                        {
                            "success": bool(text.strip()),
                            "llm_calls": llm_call_count,
                            "tool_calls": len(tool_names_used),
                        },
                    )
                    return text, tool_names_used, llm_call_count, tool_trace

                messages.append({"role": "assistant", "content": self._build_assistant_content(text, tool_calls)})
                tool_results: list[dict[str, Any]] = []
                round_successful_tools: list[str] = []

                for tc in tool_calls:
                    tool_names_used.append(tc.name)
                    self._emit(
                        "agent.tool.requested",
                        {
                            "round": round_id,
                            "tool": tc.name,
                            "args_summary": self._summarize_tool_args(tc.input),
                        },
                    )
                    result = self._dispatch_tool(tc.name, tc.input, context)
                    success = self._tool_result_succeeded(tc.name, result)
                    if success:
                        round_successful_tools.append(tc.name)
                    tool_trace.append({
                        "round": round_id,
                        "tool": tc.name,
                        "success": success,
                    })
                    self._emit(
                        "agent.tool.completed",
                        {
                            "round": round_id,
                            "tool": tc.name,
                            "success": success,
                            "result_summary": self._summarize_tool_result(result),
                        },
                    )
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": tc.tool_use_id,
                        "content": self._prepare_tool_result_content(tc.name, result),
                    })

                messages.append({"role": "user", "content": tool_results})

                if terminal_tools and any(name in terminal_tools for name in round_successful_tools):
                    self._emit(
                        "agent.completed",
                        {
                            "success": True,
                            "llm_calls": llm_call_count,
                            "tool_calls": len(tool_names_used),
                            "early_stop": True,
                        },
                    )
                    return text, tool_names_used, llm_call_count, tool_trace
        except Exception as exc:
            self._emit(
                "agent.failed",
                {
                    "error": str(exc),
                    "llm_calls": llm_call_count,
                    "tool_calls": len(tool_names_used),
                },
            )
            raise

        self._emit(
            "agent.completed",
            {
                "success": bool(last_text.strip()),
                "llm_calls": llm_call_count,
                "tool_calls": len(tool_names_used),
                "max_iter_reached": True,
            },
        )
        return last_text, tool_names_used, llm_call_count, tool_trace

    def _dispatch_tool(self, name: str, args: dict[str, Any], context: dict[str, Any]) -> Any:
        tool_fn = self.tools.get(name)
        if tool_fn is None:
            return f"[错误] 未知工具：{name}"
        try:
            return tool_fn(args, context)
        except Exception as exc:
            return f"[错误] 工具 {name} 执行失败：{exc}"

    @staticmethod
    def _build_assistant_content(text: str, tool_calls: list[ToolUseBlock]) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = []
        if text:
            content.append({"type": "text", "text": text})
        for tc in tool_calls:
            content.append({
                "type": "tool_use",
                "id": tc.tool_use_id,
                "name": tc.name,
                "input": tc.input,
            })
        return content

    def _emit(self, topic: str, payload: dict[str, Any]) -> None:
        self.bus.send(topic=topic, sender=self.role_name, payload=payload)

    def _build_text_delta_callback(self) -> Callable[[str], None]:
        """仅在收到首个非空文本块时发一次进度事件。"""

        stream_started = False

        def _handle_delta(delta: str) -> None:
            nonlocal stream_started
            if stream_started:
                return
            if not str(delta or "").strip():
                return
            stream_started = True
            self._emit("agent.llm.stream.started", {})

        return _handle_delta

    @staticmethod
    def _summarize_tool_args(args: dict[str, Any]) -> str:
        fragments: list[str] = []
        if "query" in args:
            fragments.append(f'query="{BaseAgent._clip_text(str(args["query"]))}"')
        if "path" in args:
            fragments.append(f'path="{args["path"]}"')
        if "top_k" in args:
            fragments.append(f"top_k={args['top_k']}")
        if "module_scope" in args:
            fragments.append(f'module_scope="{args["module_scope"]}"')
        if "content" in args:
            fragments.append(f"content_len={len(str(args['content']))}")
        if "code" in args:
            fragments.append(f"code_len={len(str(args['code']))}")
        if "items" in args and isinstance(args["items"], list):
            fragments.append(f"items={len(args['items'])}")
        if not fragments:
            fragments.append(f"keys={','.join(sorted(args.keys())) or 'none'}")
        return " ".join(fragments)

    @staticmethod
    def _summarize_tool_result(result: Any) -> str:
        text = str(result)
        if text.startswith("[错误]"):
            return f'error="{BaseAgent._clip_text(text)}"'
        return f"result_len={len(text)}"

    @staticmethod
    def _tool_result_succeeded(tool_name: str, result: Any) -> bool:
        text = str(result)
        if text.startswith("[错误]"):
            return False
        if tool_name == "syntax_check":
            return "语法检查通过" in text or text.startswith("[警告]")
        if tool_name == "run_iverilog":
            return "编译成功" in text
        if tool_name == "run_vvp":
            return "仿真通过" in text
        return True

    @staticmethod
    def _prepare_tool_result_content(tool_name: str, result: Any) -> str:
        text = str(result)
        if len(text) <= 4000:
            return text
        if tool_name == "read_file":
            head_limit = 2200
            tail_limit = 1200
        else:
            head_limit = 1600
            tail_limit = 800
        return (
            text[:head_limit]
            + f"\n...<已截断，原始长度 {len(text)} 字符>...\n"
            + text[-tail_limit:]
        )

    @staticmethod
    def _clip_text(text: str, limit: int = 60) -> str:
        normalized = " ".join(text.split())
        if len(normalized) <= limit:
            return normalized
        return normalized[: limit - 3] + "..."
