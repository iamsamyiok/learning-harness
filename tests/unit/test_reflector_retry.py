# -*- coding: utf-8 -*-
"""反思超时降级重试: 慢免费模型首次超时后压缩轨迹重试一次。"""
import asyncio
import json

from learning_harness.core import errors
from learning_harness.learning.reflector import Reflector


class _FlakyProvider:
    def __init__(self, fail_first=True):
        self.calls = []
        self.fail_first = fail_first

    async def chat(self, messages, overrides=None):
        self.calls.append((messages, overrides))
        if self.fail_first and len(self.calls) == 1:
            raise errors.MODEL_TIMEOUT("等模型回复等了 90 秒")
        return {"content": json.dumps({
            "summary": "s", "learning_value": "medium",
            "observations": [], "hypotheses": [],
            "proposals": [{"type": "convention", "title": "报表惯例",
                           "content": "负数用括号",
                           "scope": {"task_types": [], "tools": [],
                                     "keywords": ["报表", "report"]},
                           "evidence_refs": [], "counterexamples": []}]},
            ensure_ascii=False)}


def test_reflector_retries_compact_after_timeout():
    provider = _FlakyProvider()
    out = asyncio.run(Reflector(provider).reflect("轨迹" * 5000))
    assert out["error"] == ""
    assert len(out["proposals"]) == 1
    assert len(provider.calls) == 2
    retry_messages, retry_overrides = provider.calls[1]
    assert len(retry_messages[1]["content"]) < 7000
    assert retry_overrides == {"thinking": "disabled", "max_tokens": 2048}


def test_reflector_no_retry_on_non_transient():
    class _Bad:
        calls = 0
        async def chat(self, messages, overrides=None):
            _Bad.calls += 1
            raise errors.MODEL_BAD_RESPONSE("响应不是 JSON")
    out = asyncio.run(Reflector(_Bad()).reflect("轨迹"))
    assert _Bad.calls == 1
    assert "MODEL_BAD_RESPONSE" in out["error"]
