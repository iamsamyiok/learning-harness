# -*- coding: utf-8 -*-
"""2026-12-20 Ark deepseek-v4-flash 真机实测发现的两个问题回归。

1. Ark 套餐接口 GET /models 返回 401 但聊天可用, doctor/网页连通测试误报
   MODEL_AUTH_ERROR。test_connection 须以最小聊天探测兜底。
2. 同一惯例被反思多次形成近重复记忆, 全部注入只涨 token。检索注入须去重。
"""
import asyncio

import httpx

from learning_harness.core.config import ProviderConfig
from learning_harness.memory.retriever import Retriever
from learning_harness.providers.openai_compatible_chat import ChatProvider


def test_connection_falls_back_to_chat_probe_when_models_401():
    def handler(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(401, json={"error": {"message": "no"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
    p = ProviderConfig(base_url="https://ark.example/api/plan/v3",
                       model_name="deepseek-v4-flash", api_key="sk-abc")
    cp = ChatProvider(p, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    conn = asyncio.run(cp.test_connection())
    assert conn["ok"] is True


def test_connection_still_fails_when_chat_also_401():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "no"}})
    p = ProviderConfig(base_url="https://ark.example/api/plan/v3",
                       model_name="deepseek-v4-flash", api_key="sk-abc")
    cp = ChatProvider(p, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    conn = asyncio.run(cp.test_connection())
    assert conn["ok"] is False and conn["error_code"] == "MODEL_AUTH_ERROR"


class _Mem:
    def __init__(self, items):
        self.items = items

    def list_items(self, status=None):
        return [i for i in self.items if status is None or i["status"] == status]

    def bump_usage(self, _id):
        pass


def _item(mid, title, content):
    return {"id": mid, "title": title, "item_type": "convention",
            "status": "monitored",
            "scope": {"task_types": ["file_task"],
                      "tools": ["workspace.write_file"],
                      "keywords": ["金额", "amount", "日期", "date"]},
            "content": {"content": content, "evidence_level": "E1"},
            "verified_outcomes": 1, "regression_count": 0, "usage_count": 0,
            "support_runs": [], "created_at": "2026-12-20T00:00:00+00:00"}


def test_near_duplicate_memories_injected_once():
    items = [
        _item("m1", "Project convention for negative amounts and dates",
              "Negative amounts in parentheses, dates as DD-Mon-YYYY."),
        _item("m2", "Format negative amounts with parentheses and dates",
              "Negative amounts use parentheses, dates use DD-Mon-YYYY format."),
        _item("m3", "Project formatting convention for amounts and dates",
              "Amounts negative in parentheses, dates in DD-Mon-YYYY format."),
    ]
    out = Retriever(_Mem(items)).retrieve(
        "创建 report.txt 金额 -980 日期 2027-01-05 按项目惯例格式化",
        task_type="file_task", record_usage=False)
    assert len(out["injected"]) == 1
    assert {s["reason"] for s in out["skipped"]} <= {"duplicate", "low_relevance"}
