# -*- coding: utf-8 -*-
"""强力免费模型轮换(2026-12-31 用户定): 复杂任务强者优先,
简单任务稀缺强档靠后省额度, 健康/熔断/日预算规则不变。"""
from types import SimpleNamespace

from learning_harness.providers.routing import RouteStats


def _cfg(pid, strength, budget=0):
    return SimpleNamespace(id=pid, strength=strength, daily_budget=budget)


POOL = [_cfg("dl", 70), _cfg("zai", 65), _cfg("lite", 60),
        _cfg("groq120", 90, 90), _cfg("gemflash", 90, 15),
        _cfg("nemotron", 88, 300)]


def _ids(order):
    return [POOL[i].id for i in order]


def test_complex_task_strong_first():
    order, _ = RouteStats().order(POOL, complexity=2.0)
    assert _ids(order)[:3] == ["groq120", "gemflash", "nemotron"]
    assert _ids(order)[-1] == "lite"


def test_simple_task_scarce_strong_saved():
    order, _ = RouteStats().order(POOL, complexity=0.0)
    ids = _ids(order)
    assert ids[:3] == ["dl", "zai", "lite"]          # 普通渠道先上
    assert set(ids[3:]) == {"groq120", "gemflash", "nemotron"}


def test_medium_task_scarce_strong_saved():
    # 2026-12-31 额度调度加强: 中等任务不再保持配置顺序烧稀缺强档,
    # 中强/普通先上, 稀缺强档(groq120/gemflash/nemotron)靠后
    order, _ = RouteStats().order(POOL, complexity=1.0)
    ids = _ids(order)
    assert ids[:3] == ["dl", "zai", "lite"]
    assert set(ids[3:]) == {"groq120", "gemflash", "nemotron"}


def test_daily_budget_still_skips_strong():
    rs = RouteStats()
    for _ in range(15):
        rs.record("gemflash", True)
    order, skipped = rs.order(POOL, complexity=3.0)
    assert "gemflash" not in _ids(order)
    assert any(s["id"] == "gemflash" and s["reason"] == "daily_budget"
               for s in skipped)


def test_unmarked_strength_defaults_mid():
    pool = [_cfg("a", 0), SimpleNamespace(id="b", daily_budget=0),
            _cfg("c", 95)]
    order, _ = RouteStats().order(pool, complexity=2.0)
    assert [pool[i].id for i in order][0] == "c"
