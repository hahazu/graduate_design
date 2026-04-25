"""文件工具测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.tools.file_tools import read_file, replace_text, write_file


class FileToolsTestCase(unittest.TestCase):
    """验证文件工具对非法参数有清晰反馈。"""

    def test_write_file_requires_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            result = write_file({"content": "module x; endmodule"}, {"run_dir": run_dir})
            self.assertIn("缺少 path", result)

    def test_write_file_rejects_directory_target(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            (run_dir / "artifacts").mkdir(parents=True, exist_ok=True)
            result = write_file({"path": "artifacts", "content": "tb"}, {"run_dir": run_dir})
            self.assertIn("目标路径是目录", result)

    def test_read_file_rejects_directory_target(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            (run_dir / "artifacts").mkdir(parents=True, exist_ok=True)
            result = read_file({"path": "artifacts"}, {"run_dir": run_dir})
            self.assertIn("目标路径是目录", result)

    def test_read_file_clips_large_log_to_tail(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            target = run_dir / "artifacts" / "sim.log"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("A" * 7000 + "TAIL", encoding="utf-8")

            result = read_file({"path": "artifacts/sim.log"}, {"run_dir": run_dir})

            self.assertIn("仅保留末尾 6000 字符", result)
            self.assertIn("TAIL", result)
            self.assertNotIn("A" * 6500, result)

    def test_read_file_clips_large_verilog_to_head_and_tail(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            target = run_dir / "artifacts" / "module.v"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("HEAD" + ("X" * 6500) + "TAIL", encoding="utf-8")

            result = read_file({"path": "artifacts/module.v"}, {"run_dir": run_dir})

            self.assertIn("保留前 3000 与后 3000 字符", result)
            self.assertIn("HEAD", result)
            self.assertIn("TAIL", result)
            self.assertIn("\n...\n", result)

    def test_replace_text_updates_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            target = run_dir / "artifacts" / "tb.v"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("line_a\nline_b\n", encoding="utf-8")

            result = replace_text(
                {
                    "path": "artifacts/tb.v",
                    "old": "line_b",
                    "new": "line_c",
                },
                {"run_dir": run_dir},
            )

            self.assertIn("替换 1 处文本", result)
            self.assertEqual(target.read_text(encoding="utf-8"), "line_a\nline_c\n")

    def test_replace_text_requires_existing_match(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            target = run_dir / "artifacts" / "tb.v"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("line_a\nline_b\n", encoding="utf-8")

            result = replace_text(
                {
                    "path": "artifacts/tb.v",
                    "old": "missing_line",
                    "new": "line_c",
                },
                {"run_dir": run_dir},
            )

            self.assertIn("未找到待替换文本", result)

    def test_read_file_supports_around_line_window(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            target = run_dir / "artifacts" / "tb.v"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("\n".join(f"line_{index}" for index in range(1, 21)), encoding="utf-8")

            result = read_file(
                {"path": "artifacts/tb.v", "around_line": 10, "max_lines": 5},
                {"run_dir": run_dir},
            )

            self.assertIn("[定位片段] artifacts/tb.v 第 8-12 行", result)
            self.assertIn("10: line_10", result)

    def test_read_file_supports_contains_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir)
            target = run_dir / "artifacts" / "sim.log"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("alpha\nbeta\nneedle\nomega\n", encoding="utf-8")

            result = read_file(
                {"path": "artifacts/sim.log", "contains": "needle", "max_lines": 3},
                {"run_dir": run_dir},
            )

            self.assertIn("[定位片段] artifacts/sim.log", result)
            self.assertIn("needle", result)


if __name__ == "__main__":
    unittest.main()
