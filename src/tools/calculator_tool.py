"""批量 Verilog 表达式计算工具。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any


_TOKEN_PATTERN = re.compile(
    r"""
    (?P<SPACE>\s+)
    |(?P<VERILOG>\d+'[sS]?[bBoOdDhH][0-9a-fA-F_]+)
    |(?P<HEX>0[xX][0-9a-fA-F_]+)
    |(?P<BIN>0[bB][01_]+)
    |(?P<INT>\d+)
    |(?P<ID>[A-Za-z_]\w*)
    |(?P<OP>>>>|<<<|&&|\|\||<=|>=|==|!=|~&|~\||~\^|\^~|<<|>>|[?:,{}\[\]()+\-*/%&|^~!<>])
    """,
    re.VERBOSE,
)

_UNARY_OPS = {"+", "-", "~", "!", "&", "~&", "|", "~|", "^", "~^", "^~"}
_SHIFT_OPS = {"<<", ">>", "<<<", ">>>"}


class CalculatorError(ValueError):
    """计算器输入或求值失败。"""


@dataclass(frozen=True)
class _Token:
    kind: str
    text: str


@dataclass(frozen=True)
class _Value:
    """携带位宽和 signed 信息的中间值。"""

    bits: int
    width: int
    signed: bool = False

    def __post_init__(self) -> None:
        if self.width < 1:
            raise CalculatorError(f"位宽必须 >= 1，收到 {self.width}")
        object.__setattr__(self, "bits", self.bits & self.mask)

    @property
    def mask(self) -> int:
        return (1 << self.width) - 1

    @property
    def uint(self) -> int:
        return self.bits

    @property
    def sint(self) -> int:
        if not self.signed:
            return self.bits
        sign_bit = 1 << (self.width - 1)
        if self.bits & sign_bit:
            return self.bits - (1 << self.width)
        return self.bits

    @property
    def truthy(self) -> bool:
        return self.uint != 0

    def resize(self, width: int, signed: bool | None = None) -> "_Value":
        return _Value(self.bits, width, self.signed if signed is None else signed)

    def slice(self, msb: int, lsb: int) -> "_Value":
        if msb < lsb:
            raise CalculatorError(f"切片上界 {msb} 小于下界 {lsb}")
        if lsb < 0:
            raise CalculatorError(f"切片下界不能为负数：{lsb}")
        if msb >= self.width:
            raise CalculatorError(f"切片上界 {msb} 越界，当前位宽为 {self.width}")
        width = msb - lsb + 1
        return _Value((self.uint >> lsb) & ((1 << width) - 1), width, False)

    @classmethod
    def from_int(cls, value: int, width: int, signed: bool = False) -> "_Value":
        return cls(value, width, signed)


def calculator(args: dict[str, Any], context: dict[str, Any]) -> str:
    """批量计算一组 Verilog 风格表达式。"""

    del context
    items = args.get("items")
    if not isinstance(items, list) or not items:
        return "[错误] calculator 需要非空 items 列表。"

    try:
        results = [_evaluate_item(item) for item in items]
    except CalculatorError as exc:
        return f"[错误] calculator 执行失败：{exc}"

    return json.dumps({"items": results}, ensure_ascii=False)


def _evaluate_item(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise CalculatorError(f"items 中存在非对象项：{item!r}")

    name = str(item.get("name", "") or "").strip()
    expression = str(item.get("expression", "") or "").strip()
    width = int(item.get("width", 32) or 32)
    signed = bool(item.get("signed", False))
    bindings = item.get("bindings") or {}
    if not name:
        raise CalculatorError("存在缺少 name 的计算项。")
    if not expression:
        raise CalculatorError(f"计算项 {name} 缺少 expression。")
    if width < 1:
        raise CalculatorError(f"计算项 {name} 的 width 必须 >= 1，收到 {width}")
    if not isinstance(bindings, dict):
        raise CalculatorError(f"计算项 {name} 的 bindings 必须是对象。")

    binding_values = {
        str(key): _binding_to_value(value)
        for key, value in bindings.items()
    }

    parser = _Parser(expression, binding_values)
    value = parser.parse().resize(width, signed=signed)
    hex_digits = max(1, (width + 3) // 4)

    return {
        "name": name,
        "expression": expression,
        "value_uint": value.uint,
        "value_sint": value.sint if signed else value.uint,
        "value_hex": f"0x{value.uint:0{hex_digits}x}",
        "value_bin": "0b" + format(value.uint, f"0{width}b"),
        "width": width,
        "signed": signed,
    }


def _binding_to_value(raw: Any) -> _Value:
    if isinstance(raw, bool):
        return _Value.from_int(int(raw), 1, False)
    if isinstance(raw, int):
        signed = raw < 0
        width = _default_int_width(raw, signed=signed)
        return _Value.from_int(raw, width, signed=signed)
    if isinstance(raw, str):
        parser = _Parser(raw, {})
        return parser.parse()
    raise CalculatorError(f"不支持的 bindings 值类型：{type(raw).__name__}")


def _default_int_width(value: int, signed: bool) -> int:
    if signed:
        magnitude = abs(value)
        needed = max(1, magnitude.bit_length() + 1)
    else:
        needed = max(1, value.bit_length())
    return max(32, needed)


class _Parser:
    """受限 Verilog 表达式解析与求值。"""

    def __init__(self, text: str, bindings: dict[str, _Value]) -> None:
        self.tokens = _tokenize(text)
        self.bindings = bindings
        self.index = 0

    def parse(self) -> _Value:
        value = self._parse_conditional()
        self._expect("EOF")
        return value

    def _parse_conditional(self) -> _Value:
        condition = self._parse_logical_or()
        if self._match("?"):
            when_true = self._parse_logical_or()
            self._expect(":")
            when_false = self._parse_conditional()
            return when_true if condition.truthy else when_false
        return condition

    def _parse_logical_or(self) -> _Value:
        value = self._parse_logical_and()
        while self._match("||"):
            rhs = self._parse_logical_and()
            value = _logic_result(value.truthy or rhs.truthy)
        return value

    def _parse_logical_and(self) -> _Value:
        value = self._parse_bitwise_or()
        while self._match("&&"):
            rhs = self._parse_bitwise_or()
            value = _logic_result(value.truthy and rhs.truthy)
        return value

    def _parse_bitwise_or(self) -> _Value:
        value = self._parse_bitwise_xor()
        while self._match("|"):
            rhs = self._parse_bitwise_xor()
            value = _bitwise_binary(value, rhs, "|")
        return value

    def _parse_bitwise_xor(self) -> _Value:
        value = self._parse_bitwise_and()
        while self._match("^"):
            rhs = self._parse_bitwise_and()
            value = _bitwise_binary(value, rhs, "^")
        return value

    def _parse_bitwise_and(self) -> _Value:
        value = self._parse_equality()
        while self._match("&"):
            rhs = self._parse_equality()
            value = _bitwise_binary(value, rhs, "&")
        return value

    def _parse_equality(self) -> _Value:
        value = self._parse_relational()
        while True:
            if self._match("=="):
                rhs = self._parse_relational()
                value = _logic_result(_resize_pair(value, rhs)[0].uint == _resize_pair(value, rhs)[1].uint)
                continue
            if self._match("!="):
                rhs = self._parse_relational()
                value = _logic_result(_resize_pair(value, rhs)[0].uint != _resize_pair(value, rhs)[1].uint)
                continue
            return value

    def _parse_relational(self) -> _Value:
        value = self._parse_shift()
        while True:
            if self._match("<"):
                rhs = self._parse_shift()
                value = _logic_result(_compare(value, rhs, "<"))
                continue
            if self._match("<="):
                rhs = self._parse_shift()
                value = _logic_result(_compare(value, rhs, "<="))
                continue
            if self._match(">"):
                rhs = self._parse_shift()
                value = _logic_result(_compare(value, rhs, ">"))
                continue
            if self._match(">="):
                rhs = self._parse_shift()
                value = _logic_result(_compare(value, rhs, ">="))
                continue
            return value

    def _parse_shift(self) -> _Value:
        value = self._parse_additive()
        while True:
            op = self._peek().text
            if op not in _SHIFT_OPS:
                return value
            self.index += 1
            rhs = self._parse_additive()
            value = _shift(value, rhs, op)

    def _parse_additive(self) -> _Value:
        value = self._parse_multiplicative()
        while True:
            if self._match("+"):
                rhs = self._parse_multiplicative()
                value = _arith_binary(value, rhs, "+")
                continue
            if self._match("-"):
                rhs = self._parse_multiplicative()
                value = _arith_binary(value, rhs, "-")
                continue
            return value

    def _parse_multiplicative(self) -> _Value:
        value = self._parse_unary()
        while True:
            if self._match("*"):
                rhs = self._parse_unary()
                value = _arith_binary(value, rhs, "*")
                continue
            if self._match("/"):
                rhs = self._parse_unary()
                value = _arith_binary(value, rhs, "/")
                continue
            if self._match("%"):
                rhs = self._parse_unary()
                value = _arith_binary(value, rhs, "%")
                continue
            return value

    def _parse_unary(self) -> _Value:
        token = self._peek()
        if token.text in _UNARY_OPS:
            self.index += 1
            operand = self._parse_unary()
            return _unary(token.text, operand)
        return self._parse_postfix()

    def _parse_postfix(self) -> _Value:
        value = self._parse_primary()
        while self._match("["):
            msb = self._parse_conditional()
            if self._match(":"):
                lsb = self._parse_conditional()
                self._expect("]")
                value = value.slice(_constant_index(msb), _constant_index(lsb))
                continue
            self._expect("]")
            bit_index = _constant_index(msb)
            value = value.slice(bit_index, bit_index)
        return value

    def _parse_primary(self) -> _Value:
        token = self._peek()
        if token.text == "(":
            self.index += 1
            value = self._parse_conditional()
            self._expect(")")
            return value
        if token.text == "{":
            return self._parse_brace_construct()
        if token.kind in {"VERILOG", "HEX", "BIN", "INT"}:
            self.index += 1
            return _parse_literal(token.text, token.kind)
        if token.kind == "ID":
            self.index += 1
            if token.text not in self.bindings:
                raise CalculatorError(f"未知标识符：{token.text}")
            return self.bindings[token.text]
        raise CalculatorError(f"无法解析表达式，遇到 token：{token.text}")

    def _parse_brace_construct(self) -> _Value:
        self._expect("{")
        first = self._parse_conditional()
        if self._peek().text == "{":
            body = self._parse_brace_construct()
            self._expect("}")
            repeat_count = _constant_index(first)
            if repeat_count <= 0:
                raise CalculatorError(f"重复拼接次数必须为正整数，收到 {repeat_count}")
            return _repeat_concat(body, repeat_count)

        parts = [first]
        while self._match(","):
            parts.append(self._parse_conditional())
        self._expect("}")
        return _concat(parts)

    def _peek(self) -> _Token:
        return self.tokens[self.index]

    def _match(self, text: str) -> bool:
        if self._peek().text != text:
            return False
        self.index += 1
        return True

    def _expect(self, text: str) -> None:
        token = self._peek()
        if token.text != text:
            raise CalculatorError(f"期待 token {text}，实际收到 {token.text}")
        self.index += 1


def _tokenize(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    index = 0
    while index < len(text):
        match = _TOKEN_PATTERN.match(text, index)
        if match is None:
            raise CalculatorError(f"存在无法识别的 token，位置 {index}，附近内容：{text[index:index + 16]!r}")
        kind = match.lastgroup or ""
        token_text = match.group(0)
        index = match.end()
        if kind == "SPACE":
            continue
        tokens.append(_Token(kind, token_text))
    tokens.append(_Token("EOF", "EOF"))
    return tokens


def _parse_literal(text: str, kind: str) -> _Value:
    if kind == "INT":
        return _Value.from_int(int(text), _default_int_width(int(text), signed=False), signed=False)
    if kind == "HEX":
        digits = text[2:].replace("_", "")
        return _Value.from_int(int(digits, 16), max(1, len(digits) * 4), signed=False)
    if kind == "BIN":
        digits = text[2:].replace("_", "")
        return _Value.from_int(int(digits, 2), max(1, len(digits)), signed=False)

    verilog_match = re.fullmatch(r"(?P<width>\d+)'(?P<signed>[sS]?)(?P<base>[bBoOdDhH])(?P<digits>[0-9a-fA-F_]+)", text)
    if verilog_match is None:
        raise CalculatorError(f"非法 Verilog 常量：{text}")

    width = int(verilog_match.group("width"))
    if width < 1:
        raise CalculatorError(f"Verilog 常量位宽必须 >= 1：{text}")
    signed = bool(verilog_match.group("signed"))
    base = verilog_match.group("base").lower()
    digits = verilog_match.group("digits").replace("_", "")
    if not digits:
        raise CalculatorError(f"Verilog 常量缺少数值部分：{text}")
    validators = {
        "b": lambda raw: re.fullmatch(r"[01]+", raw),
        "o": lambda raw: re.fullmatch(r"[0-7]+", raw),
        "d": lambda raw: re.fullmatch(r"[0-9]+", raw),
        "h": lambda raw: re.fullmatch(r"[0-9a-fA-F]+", raw),
    }
    if validators[base](digits) is None:
        raise CalculatorError(f"Verilog 常量包含不支持的数值字符：{text}")
    value = int(digits, {"b": 2, "o": 8, "d": 10, "h": 16}[base])
    return _Value.from_int(value, width, signed=signed)


def _logic_result(flag: bool) -> _Value:
    return _Value.from_int(1 if flag else 0, 1, signed=False)


def _constant_index(value: _Value) -> int:
    index = value.sint if value.signed else value.uint
    if index < 0:
        raise CalculatorError(f"索引/重复次数必须为非负整数，收到 {index}")
    return index


def _resize_pair(lhs: _Value, rhs: _Value) -> tuple[_Value, _Value]:
    width = max(lhs.width, rhs.width)
    signed = lhs.signed or rhs.signed
    return lhs.resize(width, signed=signed), rhs.resize(width, signed=signed)


def _numeric_value(value: _Value) -> int:
    return value.sint if value.signed else value.uint


def _arith_binary(lhs: _Value, rhs: _Value, op: str) -> _Value:
    lhs_raw = _numeric_value(lhs)
    rhs_raw = _numeric_value(rhs)
    signed = lhs.signed or rhs.signed

    if op == "+":
        width = max(lhs.width, rhs.width) + 1
        return _Value.from_int(lhs_raw + rhs_raw, width, signed=signed)
    if op == "-":
        width = max(lhs.width, rhs.width) + 1
        return _Value.from_int(lhs_raw - rhs_raw, width, signed=signed)
    if op == "*":
        width = lhs.width + rhs.width
        return _Value.from_int(lhs_raw * rhs_raw, width, signed=signed)
    if op == "/":
        if rhs_raw == 0:
            raise CalculatorError("除数不能为 0")
        quotient = int(lhs_raw / rhs_raw)
        return _Value.from_int(quotient, lhs.width, signed=signed)
    if op == "%":
        if rhs_raw == 0:
            raise CalculatorError("模运算的除数不能为 0")
        quotient = int(lhs_raw / rhs_raw)
        remainder = lhs_raw - quotient * rhs_raw
        return _Value.from_int(remainder, lhs.width, signed=signed)
    raise CalculatorError(f"不支持的算术运算：{op}")


def _bitwise_binary(lhs: _Value, rhs: _Value, op: str) -> _Value:
    lhs_resized, rhs_resized = _resize_pair(lhs, rhs)
    signed = lhs.signed or rhs.signed
    if op == "&":
        result = lhs_resized.uint & rhs_resized.uint
    elif op == "|":
        result = lhs_resized.uint | rhs_resized.uint
    elif op == "^":
        result = lhs_resized.uint ^ rhs_resized.uint
    else:
        raise CalculatorError(f"不支持的按位运算：{op}")
    return _Value.from_int(result, lhs_resized.width, signed=signed)


def _compare(lhs: _Value, rhs: _Value, op: str) -> bool:
    lhs_value = _numeric_value(lhs) if lhs.signed or rhs.signed else lhs.uint
    rhs_value = _numeric_value(rhs) if lhs.signed or rhs.signed else rhs.uint
    if op == "<":
        return lhs_value < rhs_value
    if op == "<=":
        return lhs_value <= rhs_value
    if op == ">":
        return lhs_value > rhs_value
    if op == ">=":
        return lhs_value >= rhs_value
    raise CalculatorError(f"不支持的比较运算：{op}")


def _shift(lhs: _Value, rhs: _Value, op: str) -> _Value:
    amount = _constant_index(rhs)
    if op == "<<":
        return _Value.from_int(lhs.uint << amount, lhs.width, signed=lhs.signed)
    if op == ">>":
        return _Value.from_int(lhs.uint >> amount, lhs.width, signed=lhs.signed)
    if op == "<<<":
        return _Value.from_int(lhs.uint << amount, lhs.width, signed=lhs.signed)
    if op == ">>>":
        raw = lhs.sint if lhs.signed else lhs.uint
        return _Value.from_int(raw >> amount, lhs.width, signed=lhs.signed)
    raise CalculatorError(f"不支持的移位运算：{op}")


def _unary(op: str, operand: _Value) -> _Value:
    if op == "+":
        return operand
    if op == "-":
        return _Value.from_int(-_numeric_value(operand), operand.width, signed=True)
    if op == "~":
        return _Value.from_int((~operand.uint) & operand.mask, operand.width, signed=operand.signed)
    if op == "!":
        return _logic_result(not operand.truthy)
    if op in {"&", "~&", "|", "~|", "^", "~^", "^~"}:
        return _reduce(op, operand)
    raise CalculatorError(f"不支持的一元运算：{op}")


def _reduce(op: str, operand: _Value) -> _Value:
    bits = format(operand.uint, f"0{operand.width}b")
    if op == "&":
        result = all(bit == "1" for bit in bits)
    elif op == "~&":
        result = not all(bit == "1" for bit in bits)
    elif op == "|":
        result = any(bit == "1" for bit in bits)
    elif op == "~|":
        result = not any(bit == "1" for bit in bits)
    elif op == "^":
        result = bits.count("1") % 2 == 1
    elif op in {"~^", "^~"}:
        result = bits.count("1") % 2 == 0
    else:
        raise CalculatorError(f"不支持的归约运算：{op}")
    return _logic_result(result)


def _concat(parts: list[_Value]) -> _Value:
    width = sum(part.width for part in parts)
    bits = 0
    for part in parts:
        bits = (bits << part.width) | part.uint
    return _Value.from_int(bits, width, signed=False)


def _repeat_concat(body: _Value, count: int) -> _Value:
    if count <= 0:
        raise CalculatorError(f"重复拼接次数必须为正整数，收到 {count}")
    bits = 0
    for _ in range(count):
        bits = (bits << body.width) | body.uint
    return _Value.from_int(bits, body.width * count, signed=False)
