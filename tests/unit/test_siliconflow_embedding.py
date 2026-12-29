# -*- coding: utf-8 -*-
"""硅基流动远程语义嵌入: mock HTTP, 不需真 key、不联网。

锁定: 默认端点/模型、模型与 base_url 可改、key 只从环境变量
SILICONFLOW_API_KEY 读且不落 config、无 key/超时/HTTP 错误/畸形响应
一律回退本地哈希信号且检索不崩。
"""
import asyncio
import json

import httpx
import pytest

from learning_harness.core.config import HarnessConfig
from learning_harness.memory import embedding as _emb
from learning_harness.memory.embedding import (
    SiliconFlowEmbeddingProvider, embedding_scores, siliconflow_endpoint,
    siliconflow_scores)
from learning_harness.memory.retriever import Retriever
from learning_harness.sdk import LearningHarness

FAKE_KEY = "test-fake-key-not-real"


@pytest.fixture(autouse=True)
def _clear_sf_cache():
    _emb._SF_CACHE.clear()
    yield
    _emb._SF_CACHE.clear()
DOCS = ["日期格式惯例", "金额括号惯例"]


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "error", request=httpx.Request("POST", "https://x"),
                response=httpx.Response(self.status_code))

    def json(self):
        return self._payload


def _ok_payload():
    # 故意乱序: 实现必须按 index 还原 (query, doc1, doc2)
    return {"data": [
        {"index": 2, "embedding": [0.0, 1.0]},
        {"index": 0, "embedding": [1.0, 0.0]},
        {"index": 1, "embedding": [0.9, 0.1]},
    ]}


def test_siliconflow_scores_success_default_endpoint_and_model(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", FAKE_KEY)
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen.update(url=url, json=json, headers=headers, timeout=timeout)
        return _Resp(_ok_payload())

    monkeypatch.setattr(httpx, "post", fake_post)
    scores = siliconflow_scores("日期惯例", DOCS)
    assert scores[0] > 0.9 > scores[1]
    assert seen["url"] == "https://api.siliconflow.cn/v1/embeddings"
    assert seen["json"]["model"] == "BAAI/bge-m3"
    assert seen["json"]["input"] == ["日期惯例", *DOCS]
    assert seen["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"
    assert seen["timeout"] == 10.0


def test_siliconflow_custom_model_base_url_timeout(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", FAKE_KEY)
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen.update(url=url, json=json, timeout=timeout)
        return _Resp(_ok_payload())

    monkeypatch.setattr(httpx, "post", fake_post)
    siliconflow_scores("q", DOCS, model="BAAI/bge-large-zh-v1.5",
                       base_url="https://example.test/v1/embeddings/",
                       timeout_s=3.5)
    assert seen["url"] == "https://example.test/v1/embeddings"
    assert seen["json"]["model"] == "BAAI/bge-large-zh-v1.5"
    assert seen["timeout"] == 3.5
    assert siliconflow_endpoint("https://api.siliconflow.cn/v1") == \
        "https://api.siliconflow.cn/v1/embeddings"
    assert siliconflow_endpoint("") == \
        "https://api.siliconflow.cn/v1/embeddings"


def test_siliconflow_no_key_falls_back_without_http(monkeypatch):
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)

    def boom(*a, **k):
        raise AssertionError("无 key 不应发 HTTP 请求")

    monkeypatch.setattr(httpx, "post", boom)
    assert siliconflow_scores("日期惯例", DOCS) == \
        embedding_scores("日期惯例", DOCS)


@pytest.mark.parametrize("failure", ["timeout", "http500", "malformed",
                                     "wrong_count", "non_finite"])
def test_siliconflow_failures_fall_back_to_hash(monkeypatch, failure):
    monkeypatch.setenv("SILICONFLOW_API_KEY", FAKE_KEY)

    def fake_post(url, json=None, headers=None, timeout=None):
        if failure == "timeout":
            raise httpx.TimeoutException("timed out")
        if failure == "http500":
            return _Resp({}, status=500)
        if failure == "malformed":
            return _Resp({"data": "nope"})
        if failure == "wrong_count":
            return _Resp({"data": [{"index": 0, "embedding": [1.0, 0.0]}]})
        return _Resp({"data": [
            {"index": 0, "embedding": [float("inf"), 0.0]},
            {"index": 1, "embedding": [1.0, 0.0]},
            {"index": 2, "embedding": [0.0, 1.0]}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    assert siliconflow_scores("日期惯例", DOCS) == \
        embedding_scores("日期惯例", DOCS)


def test_siliconflow_empty_documents_no_http(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", FAKE_KEY)
    monkeypatch.setattr(httpx, "post",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    assert siliconflow_scores("q", []) == []


def test_config_siliconflow_defaults_custom_and_validation():
    cfg = HarnessConfig(memory_embedding="siliconflow")
    assert cfg.memory_embedding_model == "BAAI/bge-m3"
    assert cfg.memory_embedding_base_url == "https://api.siliconflow.cn/v1"
    assert cfg.memory_embedding_timeout_s == 10.0
    cfg = HarnessConfig(memory_embedding="siliconflow",
                        memory_embedding_model="BAAI/bge-large-zh-v1.5",
                        memory_embedding_base_url="https://example.test/v1/",
                        memory_embedding_timeout_s=3)
    assert cfg.memory_embedding_base_url == "https://example.test/v1"
    # 原有模式保留
    for mode in ("hash", "semantic", "off"):
        assert HarnessConfig(memory_embedding=mode).memory_embedding == mode
    with pytest.raises(Exception):
        HarnessConfig(memory_embedding="bogus")
    with pytest.raises(Exception):
        HarnessConfig(memory_embedding_model="  ")
    with pytest.raises(Exception):
        HarnessConfig(memory_embedding_timeout_s=0)


def test_config_save_never_contains_siliconflow_key(monkeypatch, tmp_path):
    monkeypatch.setenv("SILICONFLOW_API_KEY", FAKE_KEY)
    cfg = HarnessConfig(memory_embedding="siliconflow")
    path = cfg.save(str(tmp_path / "config.json"))
    text = open(path, encoding="utf-8").read()
    assert FAKE_KEY not in text
    assert "SILICONFLOW_API_KEY" not in text
    saved = json.loads(text)
    assert saved["memory_embedding"] == "siliconflow"
    assert saved["memory_embedding_model"] == "BAAI/bge-m3"
    assert FAKE_KEY not in json.dumps(cfg.redacted())


class _Mem:
    def __init__(self, items):
        self.items = items

    def list_items(self, status=None):
        return [i for i in self.items if status is None or i["status"] == status]

    def bump_usage(self, _id):
        pass


def _item(mid, title, content, keywords):
    return {"id": mid, "title": title, "item_type": "rule",
            "status": "monitored",
            "scope": {"task_types": ["file_task"],
                      "tools": ["workspace.write_file"],
                      "keywords": keywords},
            "content": {"content": content, "evidence_level": "E1"},
            "verified_outcomes": 0, "regression_count": 0,
            "usage_count": 0, "support_runs": [],
            "created_at": "2026-12-19T00:00:00+00:00"}


def test_retriever_siliconflow_no_key_retrieval_still_works(monkeypatch):
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    items = [_item("mem_date", "Date convention",
                   "Project convention: date format DD-Mon-YYYY.",
                   ["日期", "date"]),
             _item("mem_money", "Money convention",
                   "Project convention: money in parentheses.",
                   ["金额", "括号"])]
    r = Retriever(_Mem(items), embedding_mode="siliconflow",
                  embedding_model="BAAI/bge-m3")
    assert r.embedding_mode == "siliconflow"
    out = r.retrieve("按项目惯例，把日期写入文件", task_type="file_task")
    assert out["injected"] and out["injected"][0]["id"] == "mem_date"
    assert "embedding" in out["injected"][0]["score_parts"]


def test_sdk_and_provider_accept_siliconflow(monkeypatch, tmp_path):
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    sdk = LearningHarness(data_dir=str(tmp_path / "d"),
                          embedding_mode="siliconflow",
                          embedding_model="BAAI/bge-m3")
    try:
        assert sdk.retriever.embedding_mode == "siliconflow"
        assert sdk.search("日期惯例")["injected"] == []
    finally:
        sdk.close()
    # provider 无 key 回退哈希向量(维度一致, 不崩)
    vecs = asyncio.run(SiliconFlowEmbeddingProvider().embed(["a", "b"]))
    assert len(vecs) == 2 and len(vecs[0]) == len(vecs[1]) > 0


def test_cloudflare_mode_and_token_env(monkeypatch):
    """cloudflare 模式: CLOUDFLARE_API_TOKEN 环境变量 + 自定义 base_url/model。"""
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    monkeypatch.delenv("EMBEDDING_API_KEY", raising=False)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", FAKE_KEY)
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen["url"] = url
        seen["model"] = json["model"]
        seen["auth"] = headers["Authorization"]
        return _Resp(_ok_payload())

    monkeypatch.setattr(httpx, "post", fake_post)
    cfg = HarnessConfig(memory_embedding="cloudflare",
                        memory_embedding_model="@cf/baai/bge-m3",
                        memory_embedding_base_url=(
                            "https://api.cloudflare.com/client/v4/accounts"
                            "/acct/ai/v1"))
    assert cfg.memory_embedding == "cloudflare"
    scores = siliconflow_scores(
        "查询", DOCS, model=cfg.memory_embedding_model,
        base_url=cfg.memory_embedding_base_url)
    assert seen["url"].endswith("/ai/v1/embeddings")
    assert seen["model"] == "@cf/baai/bge-m3"
    assert seen["auth"] == f"Bearer {FAKE_KEY}"
    assert scores[0] > scores[1]
    from learning_harness.memory.embedding import embedding_status
    st = embedding_status("cloudflare")
    assert st["key_configured"] is True
    assert st["effective_mode"] == "cloudflare"
