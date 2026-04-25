"""进度日志与 Agent 事件测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.agents.base import BaseAgent
from src.llm.adapter import ToolDefinition, ToolUseBlock
from src.orchestrator.message_bus import MessageBus
from src.orchestrator.progress import CLIProgressReporter


class _ToolLoopAgent(BaseAgent):
    @property
    def role_name(self) -> str:
        return "architect"

    @property
    def system_prompt(self) -> str:
        return "system"

    @property
    def tool_definitions(self) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name="query_knowledge",
                description="query",
                input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
            )
        ]

    def run(self, task):
        del task
        return None


class _PlainTextAgent(BaseAgent):
    @property
    def role_name(self) -> str:
        return "architect"

    @property
    def system_prompt(self) -> str:
        return "system"

    def run(self, task):
        del task
        return None


class _FakeToolLLM:
    def __init__(self) -> None:
        self.calls = 0

    def generate_with_tools(self, system_prompt, messages, tools, max_tokens, **kwargs):
        del system_prompt, messages, tools, max_tokens, kwargs
        self.calls += 1
        if self.calls == 1:
            return type(
                "Response",
                (),
                {
                    "text": "",
                    "tool_calls": [
                        ToolUseBlock(
                            tool_use_id="tool-1",
                            name="query_knowledge",
                            input={"query": "rv32i alu"},
                        )
                    ],
                },
            )()
        return type("Response", (), {"text": "{\"ok\": true}", "tool_calls": []})()


class _FakeStreamingLLM:
    @staticmethod
    def generate_text(system_prompt, user_prompt, max_tokens, on_text_delta=None, **kwargs):
        del system_prompt, user_prompt, max_tokens, kwargs
        if on_text_delta is not None:
            on_text_delta("首个文本块")
        return SimpleNamespace(text='{"ok": true}')


class ProgressReportingTestCase(unittest.TestCase):
    def test_run_tool_loop_emits_progress_events(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            lines: list[str] = []
            reporter = CLIProgressReporter(output=lines.append)
            bus = MessageBus(trace_path=run_dir / "agent_trace.jsonl")
            bus.attach_observer(reporter.handle_message)
            agent = _ToolLoopAgent(
                _FakeToolLLM(),
                bus,
                tools={"query_knowledge": lambda args, context: f"hits for {args['query']} @ {context['run_dir']}"},
            )

            text, tool_names, llm_calls, tool_trace = agent._run_tool_loop(
                initial_prompt="请查询知识库",
                context={"run_dir": run_dir},
                max_iter=2,
            )

            joined = "\n".join(lines)
            self.assertEqual(text, "{\"ok\": true}")
            self.assertEqual(tool_names, ["query_knowledge"])
            self.assertEqual(llm_calls, 2)
            self.assertEqual(tool_trace, [{"round": 1, "tool": "query_knowledge", "success": True}])
            self.assertIn("架构", joined)
            self.assertIn("启动", joined)
            self.assertIn("请求模型", joined)
            self.assertIn("知识检索通过", joined)
            self.assertIn("完成", joined)

    def test_run_tool_loop_stops_after_terminal_tool(self) -> None:
        """命中 terminal 工具集后应立即停止，省掉一轮多余的 LLM 调用。"""

        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            bus = MessageBus(trace_path=run_dir / "agent_trace.jsonl")
            agent = _ToolLoopAgent(
                _FakeToolLLM(),
                bus,
                tools={"query_knowledge": lambda args, context: "done"},
            )

            _text, tool_names, llm_calls, tool_trace = agent._run_tool_loop(
                initial_prompt="请查询知识库",
                context={"run_dir": run_dir},
                max_iter=3,
                stop_after_successful_tools={"query_knowledge"},
            )

            self.assertEqual(tool_names, ["query_knowledge"])
            self.assertEqual(llm_calls, 1)
            self.assertEqual(tool_trace, [{"round": 1, "tool": "query_knowledge", "success": True}])

    def test_plain_text_llm_emits_stream_started_event(self) -> None:
        """无工具调用模式下，应在收到首个输出块时更新进度。"""

        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            lines: list[str] = []
            reporter = CLIProgressReporter(output=lines.append)
            bus = MessageBus(trace_path=run_dir / "agent_trace.jsonl")
            bus.attach_observer(reporter.handle_message)
            agent = _PlainTextAgent(_FakeStreamingLLM(), bus)

            text, tool_names, llm_calls, tool_trace = agent._run_tool_loop(
                initial_prompt="请输出 JSON",
                context={"run_dir": run_dir},
                max_iter=1,
            )

            joined = "\n".join(lines)
            self.assertEqual(text, '{"ok": true}')
            self.assertEqual(tool_names, [])
            self.assertEqual(llm_calls, 1)
            self.assertEqual(tool_trace, [])
            self.assertIn("已收到首个输出块", joined)

    def test_workflow_stage_skipped_has_dedicated_rendering(self) -> None:
        lines: list[str] = []
        reporter = CLIProgressReporter(output=lines.append)

        reporter.emit(
            topic="workflow.stage.skipped",
            sender="workflow",
            payload={"stage": "rtl", "reason": "testbench_缺陷，跳过 RTL，直接重跑验证"},
        )

        joined = "\n".join(lines)
        self.assertIn("跳过", joined)
        self.assertIn("RTL 生成", joined)


if __name__ == "__main__":
    unittest.main()
