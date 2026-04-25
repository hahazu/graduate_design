"""calculator 工具测试。"""

from __future__ import annotations

import json
import unittest

from src.tools.calculator_tool import calculator


class CalculatorToolTestCase(unittest.TestCase):
    """验证批量 Verilog 表达式计算工具。"""

    def test_calculator_supports_arithmetic_logic_and_conditional(self) -> None:
        result = calculator(
            {
                "items": [
                    {
                        "name": "mul_case",
                        "expression": "a * b",
                        "bindings": {"a": "8'd6", "b": "8'd7"},
                        "width": 16,
                    },
                    {
                        "name": "logic_case",
                        "expression": "flag && !zero ? 8'd3 : 8'd4",
                        "bindings": {"flag": "1'b1", "zero": "1'b0"},
                        "width": 8,
                    },
                    {
                        "name": "bool_case",
                        "expression": "(8'd2 < 8'd1) || (8'd5 == 8'd5)",
                        "width": 1,
                    },
                ]
            },
            {},
        )

        payload = json.loads(result)
        self.assertEqual(payload["items"][0]["value_uint"], 42)
        self.assertEqual(payload["items"][1]["value_uint"], 3)
        self.assertEqual(payload["items"][2]["value_uint"], 1)

    def test_calculator_supports_slices_concat_repeat_and_arithmetic_shift(self) -> None:
        result = calculator(
            {
                "items": [
                    {
                        "name": "concat_case",
                        "expression": "{{2{value[3:0]}}, value[7:4]}",
                        "bindings": {"value": "8'hd3"},
                        "width": 12,
                    },
                    {
                        "name": "sra_case",
                        "expression": "data >>> shamt",
                        "bindings": {"data": "8'sh90", "shamt": "3'd3"},
                        "width": 8,
                        "signed": True,
                    },
                    {
                        "name": "sla_case",
                        "expression": "data <<< 2",
                        "bindings": {"data": "8'sh03"},
                        "width": 8,
                        "signed": True,
                    },
                ]
            },
            {},
        )

        payload = json.loads(result)
        self.assertEqual(payload["items"][0]["value_hex"], "0x33d")
        self.assertEqual(payload["items"][1]["value_hex"], "0xf2")
        self.assertEqual(payload["items"][1]["value_sint"], -14)
        self.assertEqual(payload["items"][2]["value_uint"], 12)

    def test_calculator_supports_reduction_operators(self) -> None:
        result = calculator(
            {
                "items": [
                    {"name": "and_reduce", "expression": "&4'b1111", "width": 1},
                    {"name": "nor_reduce", "expression": "~|4'b0000", "width": 1},
                    {"name": "xnor_reduce", "expression": "^~4'b0011", "width": 1},
                ]
            },
            {},
        )

        payload = json.loads(result)
        self.assertEqual([item["value_uint"] for item in payload["items"]], [1, 1, 1])

    def test_calculator_rejects_invalid_operations(self) -> None:
        division_error = calculator(
            {"items": [{"name": "bad_div", "expression": "8'd4 / 8'd0", "width": 8}]},
            {},
        )
        shift_error = calculator(
            {"items": [{"name": "bad_shift", "expression": "8'd4 >>> -1", "width": 8}]},
            {},
        )

        self.assertTrue(division_error.startswith("[错误]"))
        self.assertIn("除数不能为 0", division_error)
        self.assertTrue(shift_error.startswith("[错误]"))
        self.assertIn("非负整数", shift_error)


if __name__ == "__main__":
    unittest.main()
