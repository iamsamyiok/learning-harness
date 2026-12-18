# -*- coding: utf-8 -*-
"""真语义嵌入可选模式: 配置校验、语义分数、失败回退哈希。"""
import pytest

from learning_harness.core.config import HarnessConfig
from learning_harness.memory.embedding import semantic_scores
from learning_harness.memory.retriever import Retriever
from learning_harness.sdk import LearningHarness


class _FakeModel:
    def embed(self, texts):
        return [[1.0, 0.0]] + [[0.9, 0.1], [0.0, 1.0]][:len(texts) - 1]


def test_semantic_scores_rank_similar_first():
    scores = semantic_scores("日期惯例", ["日期格式", "金额括号"], model=_FakeModel())
    assert scores[0] > 0.9 > scores[1]


def test_semantic_scores_fallback_on_broken_model():
    scores = semantic_scores("日期惯例", ["日期格式惯例", "金额"], model=object())
    assert len(scores) == 2 and all(0.0 <= s <= 1.0 for s in scores)


def test_config_accepts_semantic():
    assert HarnessConfig(memory_embedding="semantic").memory_embedding == "semantic"
    with pytest.raises(Exception):
        HarnessConfig(memory_embedding="bogus")


def test_retriever_and_sdk_accept_semantic(tmp_path):
    r = Retriever(repo=None, embedding_mode="semantic")
    assert r.embedding_mode == "semantic"
    sdk = LearningHarness(data_dir=str(tmp_path / "d"), embedding_mode="semantic")
    sdk.close()
