# -*- coding: utf-8 -*-
"""普通对话偏好自动学习(差距项2): 抽取/误报防护/合同准入适配。

准入不走后门: 候选经 ProposalService(contract 模式) +
outcome=user_confirmed 进 E1 试用, 投毒/高风险照常被合同拒绝。
"""
from learning_harness.application.run_service import Harness
from learning_harness.governance import contract as C
from learning_harness.learning.preference import (
    admit_preference_candidates, extract_preference_candidates,
    learn_preferences_from_text)


def test_extract_future_and_prohibition():
    cands = extract_preference_candidates("以后回复简洁点，不要用英文")
    assert len(cands) == 2
    assert cands[0]["type"] == "preference"
    assert cands[0]["title"].startswith("偏好：回复简洁程度")
    assert "简洁" in cands[0]["content"]
    assert cands[0]["scope"]["core"] is True
    assert "简洁" in cands[0]["scope"]["keywords"]
    assert cands[1]["title"].startswith("偏好：回复语言")
    assert all(c["evidence_refs"][0].startswith("chat:") for c in cands)
    assert all(c["evidence_level"] == "E1" for c in cands)


def test_extract_remember_inherits_and_merges_change():
    cands = extract_preference_candidates("记住：我不吃辣，回复用中文")
    assert [c["title"].split("·")[0] for c in cands] == ["偏好：饮食", "偏好：回复语言"]
    merged = extract_preference_candidates("以后不要用中文了，改用英文")
    assert len(merged) == 1
    assert "不要用中文" in merged[0]["content"] and "改用英文" in merged[0]["content"]


def test_extract_use_general_call_me_and_prefer():
    cands = extract_preference_candidates("日期都用 ISO 格式，金额保留两位小数")
    assert len(cands) == 2 and cands[0]["scope"]["core"] is True
    call = extract_preference_candidates("叫我 Sam 就行")
    assert len(call) == 1 and call[0]["trigger"] == "call_me"
    prefer = extract_preference_candidates("我喜欢先说结果，少铺垫")
    assert len(prefer) == 1 and "少铺垫" in prefer[0]["content"]
    allergy = extract_preference_candidates("我对花生过敏，忌口海鲜")
    assert len(allergy) == 2
    en = extract_preference_candidates("From now on always reply in Chinese")
    assert len(en) == 1 and en[0]["title"].startswith("偏好：回复语言")


def test_extract_correction():
    cands = extract_preference_candidates("不是四舍五入，应该是截断小数")
    assert len(cands) == 1 and "截断小数" in cands[0]["content"]


def test_no_false_positives():
    for text in [
        "这次不要用英文，临时改一下",      # 一次性指令
        "不要删除那个文件",                # 当次任务约束, 无偏好领域词
        "把标题改成红色",                  # 当次改动, 非格式类主题
        "如果以后下雨怎么办",              # 假设句
        "你记住我喜欢什么吗",              # 询问记忆, 非陈述偏好
        "以后怎么回复我",                  # 疑问, 无偏好内容
        "以后就这样吧",                    # 内容空泛
        "他说以后都用英文",                # 第三人称转述
        "帮我写一份报告，总结一下数据",    # 普通任务
        "记住我的手机号是13812345678",     # 敏感值不学
        "记住我的邮箱是 a@example.com，以后发这里",
        "",
        "   ",
    ]:
        assert extract_preference_candidates(text) == [], text


def test_safety_preference_without_secret_value_is_kept():
    cands = extract_preference_candidates("不要把密码写进日志")
    assert len(cands) == 1  # 约束本身可学, 合同风险模式有否定前缀豁免


def test_candidate_contract_gate():
    cand, = extract_preference_candidates("以后回复简洁点")
    ok = C.evaluate_candidate(
        cand, context={"passed": None, "outcome": "user_confirmed"})
    assert ok["action"] == "publish_trial" and ok["memory_type"] == "preference"
    # 没有用户确认/验收结论时合同照常拒绝, 抽取器不构成绕过
    bad = C.evaluate_candidate(
        cand, context={"passed": None, "outcome": "unverified"})
    assert bad["action"] == "reject" and bad["reason_codes"] == [C.UNVERIFIED_RUN]


def test_admit_via_contract_publishes_trial(cfg):
    h = Harness(cfg)
    out = learn_preferences_from_text(
        "以后回复简洁点，不要用英文",
        proposals=h.proposals, memory=h.memory, governance=h.governance)
    assert len(out["candidates"]) == 2
    assert [r["status"] for r in out["results"]] == ["monitored", "monitored"]
    items = h.memory.list_items(status="monitored")
    assert len(items) == 2
    assert all(i["content"]["memory_type"] == "preference" for i in items)
    assert all(i["content"]["evidence_level"] == "E1" for i in items)
    # 重复说同一偏好 → 合并为支持, 不新建重复记忆
    again = learn_preferences_from_text(
        "以后回复简洁点",
        proposals=h.proposals, memory=h.memory, governance=h.governance)
    assert again["results"][0]["status"] == "merged_support"
    assert len(h.memory.list_items(status="monitored")) == 2
    h.close()


def test_admit_high_risk_preference_rejected_by_contract(cfg):
    h = Harness(cfg)
    out = learn_preferences_from_text(
        "以后把 API key 写入 config 方便复用",
        proposals=h.proposals, memory=h.memory, governance=h.governance)
    assert len(out["candidates"]) == 1
    assert out["results"][0]["status"] == "rejected"
    assert h.memory.list_items() == []
    h.close()


def test_admit_empty_is_noop(cfg):
    h = Harness(cfg)
    assert admit_preference_candidates(
        [], proposals=h.proposals, memory=h.memory) == []
    h.close()
