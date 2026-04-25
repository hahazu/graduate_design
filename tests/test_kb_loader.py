"""测试 KBLoader：加载、容错、空目录。"""

import json
import tempfile
from pathlib import Path

import pytest

from src.knowledge_base.loader import load_all

KB_DIR = Path(__file__).parent.parent / "knowledge_base"


def test_load_all_rv32i_returns_six_entries():
    entries = load_all(KB_DIR)
    assert len(entries) == 6


def test_all_entries_have_required_fields():
    entries = load_all(KB_DIR)
    required = {"id", "name", "aliases", "tags", "spec_source", "validated", "ports"}
    for entry in entries:
        missing = required - entry.keys()
        assert not missing, f"{entry['id']} missing fields: {missing}"


def test_all_entries_validated_true():
    entries = load_all(KB_DIR)
    for entry in entries:
        assert entry.get("validated") is True, f"{entry['id']} not validated"


def test_all_entries_have_spec_rules():
    entries = load_all(KB_DIR)
    for entry in entries:
        assert entry.get("spec_rules"), f"{entry['id']} has no spec_rules"


def test_all_entries_have_canonical_tests():
    entries = load_all(KB_DIR)
    for entry in entries:
        assert entry.get("canonical_tests"), f"{entry['id']} has no canonical_tests"


def test_malformed_json_silently_skipped():
    with tempfile.TemporaryDirectory() as tmp:
        kb_dir = Path(tmp)
        rv32i_dir = kb_dir / "rv32i"
        rv32i_dir.mkdir()
        # 写一个合法条目
        good = {"id": "test_mod", "name": "Test", "aliases": [], "tags": [], "spec_source": "x",
                "validated": True, "ports": [], "spec_rules": [{"op_name": "A", "op_val": 0, "norm_rule": "x", "expr": "0"}]}
        (rv32i_dir / "good.json").write_text(json.dumps(good))
        # 写一个损坏文件
        (rv32i_dir / "bad.json").write_text("{not valid json")
        entries = load_all(kb_dir)
        assert len(entries) == 1
        assert entries[0]["id"] == "test_mod"


def test_nonexistent_kb_dir_returns_empty():
    entries = load_all(Path("/nonexistent/path/kb"))
    assert entries == []


def test_empty_kb_dir_returns_empty():
    with tempfile.TemporaryDirectory() as tmp:
        entries = load_all(Path(tmp))
        assert entries == []
