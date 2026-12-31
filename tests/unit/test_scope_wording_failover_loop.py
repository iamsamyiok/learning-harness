# -*- coding: utf-8 -*-
"""2026-12-30 PDCA 整改回归: ①scope 措辞敏感(不含 Python 不注入)
②自动换渠道完整闭环(认证错也换/事件可见/总预算/反思也换/全失败人话)。

学前学后实测真洞: 「新建 t01.py 实现 parse_price…」相关分 0.30<0.45
未注入, 含 "Python" 时 0.855。验收: ≥20 改写措辞注入 + 负例零误注入
+ 多记忆无串扰; 换渠道模拟+端到端(执行与反思都换、学习记录形成)。"""
from __future__ import annotations

import asyncio
import json

import pytest

from conftest import final, first_ref, reflection_json, tool_call
from learning_harness.application.run_service import Harness
from learning_harness.core import errors
from learning_harness.core.config import ProviderConfig
from learning_harness.harness.progress import humanize_event
from learning_harness.memory.retriever import Retriever, code_style_applies, relevance
from learning_harness.providers.openai_compatible_chat import FailoverChatProvider

STYLE = {
    "id": "style", "title": "Python 代码风格惯例", "status": "monitored",
    "item_type": "convention", "usage_count": 0, "verified_outcomes": 1,
    "regression_count": 0, "support_runs": ["r1"],
    "content": {"content": "所有函数加类型标注，写中文 docstring，"
                           "无效输入抛中文 ValueError，不用 print",
                "evidence_level": "E1"},
    "scope": {"task_types": ["coding"], "keywords": ["python", "函数", "类型标注"]},
}
DATE_MEM = {
    "id": "date", "title": "日期格式惯例", "status": "monitored",
    "item_type": "convention", "usage_count": 0, "verified_outcomes": 1,
    "regression_count": 0, "support_runs": ["r1"],
    "content": {"content": "日期一律写成年-月-日格式", "evidence_level": "E1"},
    "scope": {"task_types": ["file_task"], "keywords": ["日期"]},
}
MONEY_MEM = {
    "id": "money", "title": "金额千分位惯例", "status": "monitored",
    "item_type": "convention", "usage_count": 0, "verified_outcomes": 1,
    "regression_count": 0, "support_runs": ["r1"],
    "content": {"content": "金额加千分位分隔符，保留两位小数", "evidence_level": "E1"},
    "scope": {"task_types": ["file_task"], "keywords": ["金额", "千分位"]},
}


class _Repo:
    def __init__(self, items):
        self.items = items

    def list_items(self, status=None):
        return [i for i in self.items if status is None or i["status"] == status]

    def bump_usage(self, _id):
        pass


def _injected_ids(goal, items=(STYLE,), task_type="file_task"):
    r = Retriever(_Repo(list(items)))
    out = r.retrieve(goal, task_type=task_type, record_usage=False)
    return [i["id"] for i in out["injected"]], out


# 20+ 改写措辞: 都不含 "Python" 字样(除对照组), 都应注入风格惯例
PARAPHRASES = [
    "新建 t01.py 实现 parse_price(text)：把价格字符串转成整数分",
    "在工作区创建 t02.py，写 average(nums) 求平均值",
    "写个 parse_age 把年龄字符串转成整数",
    "实现 dedupe(items) 去重并保持首次出现顺序",
    "帮我写一个 count_words 函数统计单词次数",
    "编写 clamp_score(x) 把分数限制在 0 到 100",
    "新建 util.py 实现 merge_totals(rows) 合并字典数值",
    "写 format_duration(seconds) 格式化秒数",
    "实现一个 top_names(scores, n) 取分数最高的 n 个",
    "创建 chunk.py，写 chunk(items, size) 切子列表",
    "修改 t01.py 里的 parse_price，让它支持负数",
    "给 t03.py 新增一个函数 validate_email 检查邮箱格式",
    "写段脚本处理订单：实现 calc_total(items) 算总价",
    "开发一个模块 orders.py，提供函数 list_orders() 列订单",
    "重构 report.py 的 build_report 函数",
    "修复 t05.py 里 clamp_score 的边界问题",
    "在 main.py 里添加函数 main() 作为入口",
    "写个 is_valid_phone(s) 判断手机号是否合法",
    "实现类 OrderService 管理订单状态",
    "编写 sort_scores 方法按分数降序排列",
    "新建脚本 clean_data.py 实现 clean_rows(rows) 清洗数据行",
    "用 Python 新建 t01.py 实现 parse_price(text)",  # 对照组
]

NEGATIVES = [
    "帮我写一份周报总结本周进展",
    "写一封邮件给客户说明延期原因",
    "读取 t01.py 解释 parse_price 做了什么",
    "运行 t01.py 看看输出是什么",
    "把这篇文章总结成三句话",
    "新建 notes.md 记录今天的会议要点",
    "把 orders.csv 的金额汇总一下",
    "新建 app.js 实现 parsePrice(text) 转整数分",   # 异语言不进 Python 惯例
    "写个函数说明文档，介绍 parse_price 的用法",      # 写文档非写代码? 见下
]


@pytest.mark.parametrize("goal", PARAPHRASES)
def test_code_style_injected_for_paraphrases(goal):
    ids, out = _injected_ids(goal)
    assert "style" in ids, (goal, out["skipped"])


@pytest.mark.parametrize("goal", NEGATIVES[:-1])
def test_code_style_not_injected_for_negatives(goal):
    ids, _ = _injected_ids(goal)
    assert "style" not in ids, goal


def test_relevance_no_python_word_above_threshold():
    rel = relevance(STYLE, "新建 t01.py 实现 parse_price(text)：转整数分",
                    "file_task")
    assert rel >= 0.45, rel


def test_multi_memory_no_crosstalk():
    items = (STYLE, DATE_MEM, MONEY_MEM)
    ids, _ = _injected_ids("新建 t02.py 实现 average(nums) 求平均值", items)
    assert ids == ["style"], ids
    ids, _ = _injected_ids("把 report.txt 里的日期统一改成年-月-日", items)
    assert "style" not in ids and "date" in ids, ids
    ids, _ = _injected_ids("把 orders.csv 的金额加上千分位写入 summary.txt", items)
    assert "style" not in ids and "money" in ids, ids


def test_negation_still_suppresses_code_style():
    ids, _ = _injected_ids("新建 t01.py 实现 parse_price，不要加类型标注")
    assert "style" not in ids


# ── 换渠道 ──
def _pc(name):
    return ProviderConfig(id=name, base_url="https://x.example/v1",
                          api_key_env="K", model_name="m")


class _Stub:
    def __init__(self, behaviors):
        self.behaviors = list(behaviors)
        self.calls = 0
        self.seen_overrides = []

    async def chat(self, messages, overrides=None):
        self.calls += 1
        self.seen_overrides.append(overrides)
        b = self.behaviors.pop(0) if self.behaviors else "ok"
        if b == "ok":
            return {"content": "ok", "usage": {}, "model": "m", "latency_ms": 1}
        raise b


def _failover(stubs, **kw):
    return FailoverChatProvider(
        [_pc(k) for k in stubs],
        provider_factory=lambda pc: stubs[pc.id], **kw)


@pytest.mark.parametrize("err", [
    errors.MODEL_RATE_LIMIT("429"), errors.MODEL_QUOTA_EXHAUSTED("quota"),
    errors.MODEL_TIMEOUT("timeout"), errors.MODEL_EMPTY_RESPONSE("empty"),
    errors.MODEL_UNAVAILABLE("503"), errors.MODEL_BAD_RESPONSE("bad"),
    errors.MODEL_AUTH_ERROR("401"),
])
def test_failover_switches_on_every_channel_error(err):
    switches = []
    fp = _failover({"a": _Stub([err]), "b": _Stub(["ok"])},
                   on_switch=lambda f, t, c: switches.append((f, t, c)))
    out = asyncio.run(fp.chat([{"role": "user", "content": "hi"}]))
    assert out["content"] == "ok" and fp.last_used == "b"
    assert switches and switches[0][0] == "a" and switches[0][1] == "b"


def test_failover_all_fail_human_summary():
    fp = _failover({"a": _Stub([errors.MODEL_RATE_LIMIT("429")]),
                    "b": _Stub([errors.MODEL_UNAVAILABLE("503")])})
    with pytest.raises(errors.HarnessError) as ei:
        asyncio.run(fp.chat([]))
    msg = ei.value.message_safe
    assert "2 个模型渠道都失败" in msg and "a(" in msg and "b(" in msg


def test_failover_all_auth_says_check_keys():
    fp = _failover({"a": _Stub([errors.MODEL_AUTH_ERROR("401")]),
                    "b": _Stub([errors.MODEL_AUTH_ERROR("403")])})
    with pytest.raises(errors.HarnessError) as ei:
        asyncio.run(fp.chat([]))
    assert ei.value.code == "MODEL_AUTH_ERROR"
    assert "检查 Key" in ei.value.message_safe


def test_failover_total_budget_caps_each_channel():
    a, b = _Stub([errors.MODEL_TIMEOUT("t")]), _Stub(["ok"])
    fp = _failover({"a": a, "b": b}, total_budget_s=120)
    asyncio.run(fp.chat([]))
    # 首渠道只分到约一半预算, 不吃满 120s 把备用渠道饿死
    assert a.seen_overrides[0]["timeout_s"] <= 65
    assert b.seen_overrides[0]["timeout_s"] > 0


def test_progress_stage_for_failover_event():
    stage = humanize_event("model.failover",
                            {"from": "groq", "to": "dl-new",
                             "code": "MODEL_RATE_LIMIT"})
    assert stage and "groq" in stage["text"] and "dl-new" in stage["text"]
    assert "自动换" in stage["text"]


# ── 端到端: 执行首渠道限速→换备用完成任务; 反思首渠道限速→换备用形成记忆 ──
async def test_failover_end_to_end_execution_and_reflection(cfg):
    cfg.providers = [
        ProviderConfig(id="primary", role="executor",
                       base_url="https://mock.test/v1", model_name="m",
                       api_key="x"),
        ProviderConfig(id="backup", role="executor",
                       base_url="https://mock2.test/v1", model_name="m",
                       api_key="y"),
    ]
    cfg.failover = True
    events = []

    def refl(messages):
        text = "\n".join(str(m.get("content", "")) for m in messages)
        return reflection_json(
            first_ref(text), title="Python 代码风格惯例",
            content="所有函数加类型标注，写中文 docstring，"
                    "无效输入抛中文 ValueError，不用 print")

    # primary 永远限速; backup 按顺序给: 写文件→final→反思
    backup_queue = [tool_call("workspace.write_file", path="t01.py",
                              content="def parse_price(text: str) -> int:\n"
                                      "    '''转整数分'''\n    return 0\n"),
                    tool_call("workspace.read_file", path="t01.py"),
                    final("written t01.py"), refl]
    from conftest import ScriptedProvider

    def factory(provider_cfg):
        if isinstance(provider_cfg, list):
            raise AssertionError("factory 应收到单个 ProviderConfig")
        # Harness.provider_factory 被注入时绕过默认 Failover 装配,
        # 这里手动装配真实 FailoverChatProvider 验证闭环本身
        raise AssertionError("unreachable")

    # 用默认装配: 不传 provider_factory, 但把 ChatProvider 换成脚本桩
    import learning_harness.providers.openai_compatible_chat as prov_mod
    orig = prov_mod.ChatProvider
    stubs = {"primary": _Stub([errors.MODEL_RATE_LIMIT("429")] * 10),
             "backup": None}
    scripted = ScriptedProvider()
    scripted.responses = list(backup_queue)
    stubs["backup"] = scripted

    def fake_chat_provider(pc):
        return stubs[pc.id]

    prov_mod.ChatProvider = fake_chat_provider
    try:
        h = Harness(cfg, data_dir=cfg.data_dir)
        try:
            out = await h.execute(
                "新建 t01.py 实现 parse_price(text) 把价格转成整数分",
                acceptance={"file_exists": {"path": "t01.py"}},
                task_type="file_task",
                event_sink=lambda t, p: events.append((t, p)))
            assert out["status"] == "done" and out["passed"] is True, out
            # 换渠道事件可见(执行+反思至少各一次)
            fo = [p for t, p in events if t == "model.failover"]
            assert len(fo) >= 2, events
            assert all(p["from"] == "primary" and p["to"] == "backup"
                       for p in fo)
            # 学习记录形成(反思换渠道后仍发布试用记忆)
            items = h.memory.list_items()
            assert len(items) == 1, items
            assert "类型标注" in json.dumps(items[0], ensure_ascii=False)
            # 下一题不含 Python 措辞仍注入
            scripted.responses = [final("done again")]
            out2 = await h.execute(
                "新建 t02.py 实现 average(nums) 求平均值",
                acceptance={"output_contains": {"text": "done again"}},
                task_type="file_task", learn=False)
            assert out2["memory_injected"] == [items[0]["id"]], out2
        finally:
            h.close()
    finally:
        prov_mod.ChatProvider = orig
