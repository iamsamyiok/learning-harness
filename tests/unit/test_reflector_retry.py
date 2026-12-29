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
    assert retry_overrides == {"thinking": "disabled", "max_tokens": 8192, "timeout_s": 45}


def test_reflector_no_retry_on_non_transient():
    class _Bad:
        calls = 0
        async def chat(self, messages, overrides=None):
            _Bad.calls += 1
            raise errors.MODEL_BAD_RESPONSE("响应不是 JSON")
    out = asyncio.run(Reflector(_Bad()).reflect("轨迹"))
    assert _Bad.calls == 1
    assert "MODEL_BAD_RESPONSE" in out["error"]


def test_reflector_retries_on_bad_json():
    """2026-12-29 实测: 反思输出 JSONDecodeError 整次学习丢失。"""
    class _BadJsonFirst:
        def __init__(self):
            self.calls = 0
        async def chat(self, messages, overrides=None):
            self.calls += 1
            if self.calls == 1:
                return {"content": "好的，这是我的反思：{坏掉的JSON"}
            return {"content": json.dumps({
                "summary": "s", "learning_value": "medium",
                "observations": [], "hypotheses": [],
                "proposals": [{"type": "convention", "title": "报表惯例",
                               "content": "负数用括号",
                               "scope": {"task_types": [], "tools": [],
                                         "keywords": ["报表"]},
                               "evidence_refs": [], "counterexamples": []}]},
                ensure_ascii=False)}
    provider = _BadJsonFirst()
    out = asyncio.run(Reflector(provider).reflect("轨迹"))
    assert out["error"] == ""
    assert len(out["proposals"]) == 1
    assert provider.calls == 2


def test_reflector_maps_event_type_refs_to_step_ids():
    # 模型引用事件类型名而非 step 编号时映射回真实编号,不误杀学习
    class _P:
        async def chat(self, messages, overrides=None):
            return {"content": json.dumps({
                "summary": "s", "learning_value": "high",
                "observations": [], "hypotheses": [],
                "proposals": [{"type": "convention", "title": "纪要惯例",
                               "content": "标题以【重要】开头",
                               "scope": {"task_types": [], "tools": [],
                                         "keywords": ["纪要"]},
                               "evidence_refs": ["tool.execution_succeeded"],
                               "counterexamples": []}]}, ensure_ascii=False)}
    traj = "[run] task goal: x\n[step_3] tool.execution_succeeded {}\n[result] status=done"
    out = asyncio.run(Reflector(_P(), valid_refs={"run", "step_3", "result"}).reflect(traj))
    assert out["proposals"][0]["evidence_refs"] == ["step_3"]
    assert "dropped_refs" not in out["proposals"][0]


_TRAJ_TAUGHT = (
    "[run] task goal: 校对这段文字写入 proof.txt。项目惯例：校对结果"
    "保留原文错别字标注【错】，不要直接改掉。\n"
    "[step_1] tool.execution_succeeded {}\n"
    "[result] status=done turns=2\n"
    "[result] acceptance_outcome=verified_success checks=[]")


def test_reflector_fallback_extracts_taught_convention_on_timeout():
    # 2026-12-29 校对族 OR: 反思两次超时, 用户明教惯例静默丢失
    class _AlwaysTimeout:
        def __init__(self): self.calls = []
        async def chat(self, messages, overrides=None):
            self.calls.append(messages)
            raise errors.MODEL_TIMEOUT("等模型回复等了 45 秒")
    provider = _AlwaysTimeout()
    out = asyncio.run(Reflector(
        provider, valid_refs={"run", "result", "step_1"}).reflect(_TRAJ_TAUGHT))
    assert out["error"] == ""          # run_service 见 error 会丢提案
    assert "MODEL_TIMEOUT" in out["fallback_error"]
    assert len(out["proposals"]) == 1
    prop = out["proposals"][0]
    assert prop["type"] == "convention"
    assert "【错】" in prop["content"]
    assert prop["evidence_refs"] == ["run", "result"]
    # 重试用短提示, 不再让弱模型读 3.5k 字全量提示
    assert len(provider.calls[1][0]["content"]) < len(provider.calls[0][0]["content"]) // 2


def test_reflector_fallback_never_invents_without_marker_or_acceptance():
    class _AlwaysTimeout:
        async def chat(self, messages, overrides=None):
            raise errors.MODEL_TIMEOUT("timeout")
    no_marker = _TRAJ_TAUGHT.replace("项目惯例：", "要求：")
    out = asyncio.run(Reflector(_AlwaysTimeout()).reflect(no_marker))
    assert out["proposals"] == [] and out["error"]
    unverified = _TRAJ_TAUGHT.replace("verified_success", "unverified")
    out = asyncio.run(Reflector(_AlwaysTimeout()).reflect(unverified))
    assert out["proposals"] == [] and out["error"]


def test_reflector_fallback_ignores_referencing_existing_convention():
    # 「按项目惯例校对 draft3.txt…」是引用不是明教: 裸标记曾把任务
    # 指令提取成垃圾记忆(2026-12-29 proof2 实测污染)
    class _AlwaysTimeout:
        async def chat(self, messages, overrides=None):
            raise errors.MODEL_TIMEOUT("timeout")
    traj = ("[run] task goal: 按项目惯例校对工作区 draft3.txt，"
            "把校对结果写入 proof2.txt。\n"
            "[result] acceptance_outcome=verified_success checks=[]")
    out = asyncio.run(Reflector(_AlwaysTimeout()).reflect(traj))
    assert out["proposals"] == [] and out["error"]


def test_reflector_no_compact_retry_on_rate_limit():
    """2026-12-30 摘要迁移实测: 反思撞限速后立即压缩重试再撞限速,
    任务已完成却白等约 46 秒。限速应直接兜底, 不重试。"""
    class _RateLimited:
        def __init__(self): self.calls = 0
        async def chat(self, messages, overrides=None):
            self.calls += 1
            raise errors.MODEL_RATE_LIMIT("限速")
    provider = _RateLimited()
    out = asyncio.run(Reflector(provider).reflect("轨迹"))
    assert provider.calls == 1
    assert "MODEL_RATE_LIMIT" in out["error"]


def test_reflector_repairs_empty_evidence_for_taught_convention():
    # 2026-12-30 代码风格族: 模型提案 evidence_refs 编 "goal text"
    # 被过滤成空 -> 合同整条拒绝, 明教惯例静默丢失。明教+验收通过
    # 时补真实 result 引用。
    class _BadRefs:
        async def chat(self, messages, overrides=None):
            return {"content": json.dumps({
                "summary": "s", "learning_value": "high",
                "observations": [], "hypotheses": [],
                "proposals": [{"type": "convention", "title": "函数规范",
                               "content": "每个函数要有中文 docstring",
                               "scope": {"task_types": [], "tools": [],
                                         "keywords": ["函数", "docstring"]},
                               "evidence_refs": ["goal text"],
                               "counterexamples": []}]},
                ensure_ascii=False)}
    out = asyncio.run(Reflector(
        _BadRefs(), valid_refs={"run", "result", "step_1"}).reflect(_TRAJ_TAUGHT))
    assert out["proposals"][0]["evidence_refs"] == ["run", "result"]
    assert out["proposals"][0]["dropped_refs"] == ["goal text"]
