"""测试 KBRetriever：检索评分、tag 过滤、截断。"""

from pathlib import Path

import pytest

from src.knowledge_base.retriever import KBRetriever

KB_DIR = Path(__file__).parent.parent / "knowledge_base"


@pytest.fixture(scope="module")
def retriever():
    return KBRetriever(KB_DIR)


def test_exact_target_kind_match_is_rank_first(retriever):
    results = retriever.retrieve(query="alu add sub", target_kind="rv32i_alu")
    assert results, "should return at least one result"
    assert results[0]["id"] == "rv32i_alu"


def test_exact_alias_match_bonus(retriever):
    results = retriever.retrieve(query="alu", target_kind="alu")
    assert results[0]["id"] == "rv32i_alu"


def test_keyword_query_returns_alu(retriever):
    results = retriever.retrieve(query="slt sltu shift funct3")
    ids = [r["id"] for r in results]
    assert "rv32i_alu" in ids


def test_tag_filter_rv32i_includes_all(retriever):
    results = retriever.retrieve(query="register alu", tags=["rv32i"], top_n=10)
    for r in results:
        assert "rv32i" in r.get("tags", [])


def test_zero_score_query_returns_empty(retriever):
    results = retriever.retrieve(query="zzzzunrelatedxyz123")
    assert results == []


def test_top_n_limits_results(retriever):
    results = retriever.retrieve(query="rv32i", top_n=2)
    assert len(results) <= 2


def test_format_context_respects_max_chars(retriever):
    results = retriever.retrieve(query="alu", target_kind="rv32i_alu", top_n=1)
    ctx = retriever.format_context(results, max_chars=100)
    assert len(ctx) <= 100


def test_format_context_contains_spec_source(retriever):
    results = retriever.retrieve(query="alu", target_kind="rv32i_alu", top_n=1)
    ctx = retriever.format_context(results, max_chars=5000)
    assert "§2.4" in ctx or "20260421" in ctx


def test_lsu_found_by_keyword(retriever):
    results = retriever.retrieve(query="load store LW LH misalign")
    ids = [r["id"] for r in results]
    assert "rv32i_lsu" in ids


def test_immgen_found_by_keyword(retriever):
    results = retriever.retrieve(query="immediate sign extend B-type J-type")
    ids = [r["id"] for r in results]
    assert "rv32i_immediate_generator" in ids
