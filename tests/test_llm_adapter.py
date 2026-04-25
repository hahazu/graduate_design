"""模型适配层测试。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from src.llm.adapter import LLMAdapter, ToolDefinition


class _FakeMessages:
    def create(self, **_kwargs):
        return {
            "content": [{"type": "text", "text": "{\"target_kind\":\"alu\",\"confidence\":0.9}"}],
            "stop_reason": "end_turn",
        }


class _FakeClient:
    def __init__(self) -> None:
        self.messages = _FakeMessages()


class _FakeStream:
    def __init__(self, chunks: list[str], stop_reason: str = "end_turn") -> None:
        self.text_stream = chunks
        self._stop_reason = stop_reason

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb

    def get_final_message(self):
        return type(
            "FinalMessage",
            (),
            {
                "content": [{"type": "text", "text": "".join(self.text_stream)}],
                "stop_reason": self._stop_reason,
            },
        )()


class _StreamingMessages:
    def __init__(self) -> None:
        self.last_kwargs: dict[str, object] | None = None

    def create(self, **_kwargs):
        return {
            "content": [{"type": "text", "text": "{\"target_kind\":\"alu\",\"confidence\":0.9}"}],
            "stop_reason": "end_turn",
        }

    def stream(self, **kwargs):
        self.last_kwargs = kwargs
        return _FakeStream(["{\"target_kind\":\"alu\",", "\"confidence\":0.9}"])


class _StreamingClient:
    def __init__(self) -> None:
        self.messages = _StreamingMessages()


class _ContinuationMessages:
    def __init__(self) -> None:
        self.calls = 0
        self.request_messages: list[list[dict[str, object]]] = []

    def create(self, **kwargs):
        self.request_messages.append(list(kwargs.get("messages", [])))
        self.calls += 1
        if self.calls == 1:
            return type(
                "Response",
                (),
                {
                    "content": [{"type": "text", "text": "第一段"}],
                    "stop_reason": "max_tokens",
                },
            )()
        return type(
            "Response",
            (),
            {
                "content": [{"type": "text", "text": "第二段"}],
                "stop_reason": "end_turn",
            },
        )()


class _ContinuationClient:
    def __init__(self) -> None:
        self.messages = _ContinuationMessages()


class LLMAdapterTestCase(unittest.TestCase):
    """验证轻量模型适配层。"""

    def test_extract_json_object_supports_code_block(self) -> None:
        """应能从代码块中提取 JSON。"""

        payload = LLMAdapter.extract_json_object("```json\n{\"hello\": \"world\"}\n```")
        self.assertEqual(payload["hello"], "world")

    def test_extract_json_object_prefers_fenced_block_over_prose_braces(self) -> None:
        """散文中出现 `{变量}` 时，仍应正确挑出 ```json``` 块里的 JSON。"""

        text = (
            "分析显示 {某个字段} 未对齐，具体见下。\n"
            "```json\n"
            '{"passed": false, "failure_class": "功能错误"}\n'
            "```\n"
            "建议修复 {line 23}。"
        )
        payload = LLMAdapter.extract_json_object(text)
        self.assertFalse(payload["passed"])
        self.assertEqual(payload["failure_class"], "功能错误")

    def test_extract_json_object_strips_trailing_comma_and_comments(self) -> None:
        """对尾随逗号与行内注释做温和清洗后应可解析。"""

        text = '{\n  "passed": true, // ok\n  "items": [1, 2,],\n}'
        payload = LLMAdapter.extract_json_object(text)
        self.assertTrue(payload["passed"])
        self.assertEqual(payload["items"], [1, 2])

    def test_extract_json_object_handles_prose_with_braces(self) -> None:
        """无代码块、散文含花括号时，应能通过平衡扫描找到真正的 JSON。"""

        text = (
            "这是一份 {简要说明}：\n"
            '{"target_kind": "alu", "confidence": 0.9}\n'
            "请参照 {文件} 执行。"
        )
        payload = LLMAdapter.extract_json_object(text)
        self.assertEqual(payload["target_kind"], "alu")

    def test_generate_json_uses_fake_client(self) -> None:
        """应能通过注入客户端完成 JSON 生成。"""

        adapter = LLMAdapter(api_key="key", model="demo-model", client=_FakeClient())
        payload = adapter.generate_json(system_prompt="sys", user_prompt="user")
        self.assertEqual(payload["target_kind"], "alu")
        self.assertEqual(payload["confidence"], 0.9)

    def test_generate_text_streams_and_accumulates_chunks(self) -> None:
        """启用流式回调时，应逐块累积并返回完整文本。"""

        deltas: list[str] = []
        client = _StreamingClient()
        adapter = LLMAdapter(api_key="key", model="demo-model", client=client)

        response = adapter.generate_text(
            system_prompt="sys",
            user_prompt="user",
            on_text_delta=deltas.append,
        )

        self.assertEqual(response.text, '{"target_kind":"alu","confidence":0.9}')
        self.assertEqual(deltas, ['{"target_kind":"alu",', '"confidence":0.9}'])
        self.assertEqual(client.messages.last_kwargs["model"], "demo-model")

    def test_build_client_disables_sdk_retries_without_injecting_timeout(self) -> None:
        """构造客户端时不再注入显式 timeout，但仍关闭 SDK 内建重试。"""

        captured: dict[str, object] = {}

        def _fake_anthropic(**kwargs):
            captured["kwargs"] = kwargs
            return _FakeClient()

        with patch("src.llm.adapter.Anthropic", side_effect=_fake_anthropic):
            adapter = LLMAdapter(
                api_key="key",
                model="demo-model",
                base_url="https://example.invalid",
            )

        self.assertIsNotNone(adapter.client)
        kwargs = captured["kwargs"]
        self.assertEqual(kwargs["max_retries"], 0)
        self.assertEqual(kwargs["base_url"], "https://example.invalid")
        self.assertNotIn("timeout", kwargs)

    def test_require_available_reports_missing_dependencies(self) -> None:
        """缺少依赖时，错误信息应明确指出缺什么。"""

        with patch("src.llm.adapter.DOTENV_AVAILABLE", False), patch(
            "src.llm.adapter.ANTHROPIC_SDK_AVAILABLE", False
        ), patch("src.llm.adapter.Anthropic", None):
            adapter = LLMAdapter(api_key="key", model="demo-model")
            with self.assertRaisesRegex(  # noqa: PT012
                RuntimeError, "python-dotenv"
            ):
                adapter.require_available()

    def test_require_available_reports_missing_env_vars(self) -> None:
        """缺少环境变量时，应提示具体变量名与加载路径。"""

        adapter = LLMAdapter(api_key="", model="", client=_FakeClient())
        with self.assertRaisesRegex(RuntimeError, "ANTHROPIC_API_KEY"):  # noqa: PT012
            adapter.require_available()
        with self.assertRaisesRegex(RuntimeError, "MODEL_ID"):  # noqa: PT012
            adapter.require_available()

    def test_generate_with_tools_continues_when_text_is_truncated(self) -> None:
        """工具模式若首轮因 max_tokens 截断且无 tool_use，应自动续写。"""

        client = _ContinuationClient()
        adapter = LLMAdapter(api_key="key", model="demo-model", client=client)
        response = adapter.generate_with_tools(
            system_prompt="sys",
            messages=[{"role": "user", "content": "hello"}],
            tools=[
                ToolDefinition(
                    name="read_file",
                    description="read",
                    input_schema={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
                )
            ],
        )

        self.assertEqual(response.text, "第一段第二段")
        self.assertEqual(client.messages.calls, 2)
        self.assertEqual(
            client.messages.request_messages[1][-1]["content"],
            "上一次输出被截断，请只继续剩余内容，不要重复已输出的部分，也不要重新规划。",
        )


if __name__ == "__main__":
    unittest.main()
