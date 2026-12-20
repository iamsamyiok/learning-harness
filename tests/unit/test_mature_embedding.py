# -*- coding: utf-8 -*-
"""成熟化: 概念同义扩展 / 硅基流动重试缓存状态 / doctor 嵌入行。"""
import os

from learning_harness.memory import embedding as emb
from learning_harness.memory.retriever import concept_tokens


def test_paraphrase_concepts_align():
    assert "money" in concept_tokens("账上欠的款子怎么标")
    assert "money" in concept_tokens("赤字数额的书写规矩")
    assert "date" in concept_tokens("交货日子该怎么排版")
    scores = emb.embedding_scores(
        "账上欠的款子落纸时怎么标",
        ["负金额用括号表示, 只限金额字段", "日期写成 DD-Mon-YYYY"])
    assert scores[0] > scores[1]


def test_siliconflow_status_no_key(monkeypatch):
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    st = emb.embedding_status("siliconflow")
    assert st["key_configured"] is False and st["fallback"] == "hash"
    assert emb.siliconflow_embed(["x"]) is None  # 无 key 回退, 不抛错


def test_siliconflow_retry_and_cache(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "test-key-123")
    emb._SF_CACHE.clear()
    calls = {"n": 0}

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"index": 0, "embedding": [1.0, 0.0]},
                             {"index": 1, "embedding": [0.0, 1.0]}]}

    import httpx

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom", request=None)
        return Resp()

    monkeypatch.setattr(httpx, "post", flaky)
    vecs = emb.siliconflow_embed(["a", "b"])
    assert vecs == [[1.0, 0.0], [0.0, 1.0]] and calls["n"] == 2
    assert emb.siliconflow_embed(["a", "b"]) == vecs and calls["n"] == 2  # 缓存
    assert emb.embedding_status("siliconflow")["last_probe"]["ok"] is True


def test_siliconflow_401_no_retry(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "bad-key")
    emb._SF_CACHE.clear()
    calls = {"n": 0}

    class Resp:
        status_code = 401

    import httpx

    def post(*a, **k):
        calls["n"] += 1
        return Resp()

    monkeypatch.setattr(httpx, "post", post)
    assert emb.siliconflow_embed(["z"]) is None and calls["n"] == 1
    assert "401" in emb.embedding_status("siliconflow")["last_probe"]["detail"]
