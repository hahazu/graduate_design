"""验证 Verification/Debug agent 的提示词与接口契约。"""

from __future__ import annotations

import unittest

from src.agents.debug_reviewer import DebugReviewerAgent
from src.agents.verification_engineer import VerificationEngineerAgent
from src.orchestrator.message_bus import MessageBus


class _DummyLLM:
    """提供最小初始化能力的假 LLM。"""


class VerificationAgentContractTestCase(unittest.TestCase):
    """验证 agent 的当前工具契约。"""

    def test_verification_engineer_exposes_lightweight_tb_tools(self) -> None:
        agent = VerificationEngineerAgent(_DummyLLM(), MessageBus())
        tool_names = [tool.name for tool in agent.tool_definitions]

        self.assertEqual(tool_names, ["calculator", "replace_text", "check_and_write_tb"])
        self.assertNotIn("tb_plan", agent.system_prompt)
        self.assertIn("artifacts/tb.v", agent.system_prompt)
        self.assertIn("SIM_PASS", agent.system_prompt)
        self.assertIn("calculator", agent.system_prompt)
        self.assertIn("check_and_write_tb", agent.system_prompt)

    def test_debug_reviewer_prompt_reads_tb_related_artifacts_only(self) -> None:
        agent = DebugReviewerAgent(_DummyLLM(), MessageBus())

        self.assertIn("artifacts/compile.log", agent.system_prompt)
        self.assertIn("artifacts/sim.log", agent.system_prompt)
        self.assertIn("artifacts/module.v", agent.system_prompt)
        self.assertIn("artifacts/tb.v", agent.system_prompt)
        self.assertNotIn("state/tb_plan.json", agent.system_prompt)
        self.assertNotIn("state/tb_calculations.json", agent.system_prompt)


if __name__ == "__main__":
    unittest.main()
