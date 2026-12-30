# -*- coding: utf-8 -*-
"""合同 scope 边界: 文件名-only 过窄、泛词过宽都清洗收窄, 正常 scope 不动。"""
from learning_harness.governance.contract import evaluate_candidate

BASE = {"type": "convention", "title": "校对标注惯例",
        "content": "校对时错别字用【错】标注", "evidence_refs": ["step_1"]}
CTX = {"passed": True, "task_type": "proofread"}


def test_filename_only_keywords_narrowed_from_title():
    r = evaluate_candidate({**BASE, "scope": {"keywords": ["draft3.txt"]}},
                           context=CTX)
    assert r["action"] == "publish_trial"
    assert "draft3.txt" not in r["scope"]["keywords"]
    assert "校对" in r["scope"]["keywords"]


def test_generic_keywords_narrowed():
    r = evaluate_candidate(
        {**BASE, "scope": {"keywords": ["文件", "内容", "处理", "任务"]}},
        context=CTX)
    assert r["action"] == "publish_trial"
    assert not ({"文件", "内容"} & set(r["scope"]["keywords"]))


def test_normal_scope_untouched():
    r = evaluate_candidate({**BASE, "scope": {"keywords": ["校对", "错别字"]}},
                           context=CTX)
    assert r["reason_codes"] == ["CONTRACT_OK"]
    assert r["scope"]["keywords"] == ["校对", "错别字"]


def test_goal_negates_memory():
    from learning_harness.memory.retriever import goal_negates_memory
    item = {"title": "校对结果保留原文错别字并在其后标注【错】",
            "content": {"content": "校对时标注错别字，不要直接改掉"}}
    assert goal_negates_memory("把错别字直接改掉，不要标注。", item)
    assert not goal_negates_memory("校对这段文字的错别字，结果写到 out.txt。", item)
    assert not goal_negates_memory("按项目惯例校对 draft.txt，写入 proof.txt。", item)


def test_goal_negates_memory_cross_language():
    # 英文否定 + 中文记忆: 靠双语概念(money: thousand↔千分位)抑制,
    # 字面主题词无交集时也不能注入被否定的惯例。
    from learning_harness.memory.retriever import goal_negates_memory
    item = {"title": "订单金额输出格式：每行 item: 金额，金额千分位+两位小数",
            "content": {"content": "把每行金额按项目惯例写成千分位加两位小数"}}
    assert goal_negates_memory(
        "write amounts without thousand separators to out.txt", item)
    assert goal_negates_memory("金额不要加千分位，直接写原始数字", item)
    assert not goal_negates_memory("把金额汇总写入 report.txt", item)
    assert not goal_negates_memory("format the amounts into out.txt", item)


class _Mem:
    def __init__(self, items):
        self.items = items

    def list_items(self, status=None):
        return [i for i in self.items if status is None or i["status"] == status]

    def bump_usage(self, _id):
        pass


def _item(mid, title, content, keywords):
    return {"id": mid, "title": title, "item_type": "convention",
            "status": "monitored",
            "scope": {"task_types": [], "tools": [], "keywords": keywords},
            "content": {"content": content, "evidence_level": "E1"},
            "verified_outcomes": 1, "regression_count": 0, "usage_count": 0,
            "support_runs": [], "created_at": "2026-12-29T00:00:00+00:00"}


def test_title_subject_rescues_noisy_scope_keywords():
    # 2026-12-29 注入精度扩样: 旧记忆 scope 关键词是来源目标噪声二元组,
    # 目标换说法(检查错别字标注)时 scope_mismatch 漏注入; 标题主题词
    # 强匹配应救回, 无关目标仍不注入。
    from learning_harness.memory.retriever import Retriever
    items = [_item("m1", "校对结果保留原文错别字并在其后标注【错】",
                   "校对时保留原文错别字并标注【错】",
                   ["校对工作区", "对工", "作区", "draft", "proof"])]
    r = Retriever(_Mem(items), min_relevance=0.45, top_k=5)
    out = r.retrieve("检查 article.txt 里的错别字，按惯例标注后保存",
                     record_usage=False)
    assert [i["id"] for i in out["injected"]] == ["m1"]
    out = r.retrieve("统计 sales.csv 每月销售额写入 summary.txt",
                     record_usage=False)
    assert out["injected"] == []


def test_english_stem_merge_matches_merged():
    # 英文目标 merge 与记忆标题 merged.txt 词形不同, 词干化后应注入。
    from learning_harness.memory.retriever import Retriever
    items = [_item("m2", "使用 merged.txt 作为合并文件的默认文件名",
                   "合并文件默认写入 merged.txt",
                   ["合并", "文件名", "并工", "工作"])]
    items[0]["scope"]["task_types"] = ["merge"]
    r = Retriever(_Mem(items), min_relevance=0.45, top_k=5)
    out = r.retrieve("merge part1.txt and part2.txt into one file",
                     record_usage=False)
    assert [i["id"] for i in out["injected"]] == ["m2"]


def test_taught_fallback_rule_before_marker():
    # 「按项目惯例写成千分位…记住这个惯例, 以后都这样写」规则在标记前,
    # 反思超时兜底不能因标记后只有「这样写」就漏学(金额族真测)。
    from learning_harness.learning.reflector import deterministic_taught_proposal
    goal = ("读 sales.csv，把每行金额按项目惯例写成千分位加两位小数"
            "（例如 1,234.50），写入 report.txt。记住这个金额格式惯例，以后都这样写。")
    t = f"[run] task goal: {goal}\nacceptance_outcome=verified_success"
    p = deterministic_taught_proposal(t, {"run", "result"})
    assert p is not None and "千分位" in p["content"]
    assert "report.txt" not in p["content"] and "记住" not in p["content"]
    # 只引用已有惯例不算明教, 不提取
    goal2 = "按项目惯例校对工作区 draft.txt，把校对结果写入 proof.txt。"
    t2 = f"[run] task goal: {goal2}\nacceptance_outcome=verified_success"
    assert deterministic_taught_proposal(t2, {"run", "result"}) is None


def test_container_words_do_not_inject_date_convention():
    # 2026-12-29 注入精度换库复测: 小库里 csv/工作区/单字「把」让
    # 日期惯例误注入金额汇总任务; 容器词不算主题, 相关日期任务仍注入。
    from learning_harness.memory.retriever import Retriever
    items = [_item("m3", "CSV 转文本时跳过表头并把 ISO 日期写成中文年月日",
                   "把 YYYY-MM-DD 日期渲染为 YYYY年M月D日写入文本文件",
                   ["csv", "txt", "日期", "date", "表头", "header"])]
    items[0]["scope"]["tools"] = ["workspace.read_file", "workspace.write_file"]
    r = Retriever(_Mem(items), min_relevance=0.45, top_k=5)
    for goal in ("读工作区 sales.csv，按 name 汇总 amount 写入 summary.txt",
                 "把 orders.csv 金额写入 report.txt"):
        assert r.retrieve(goal, task_type="file_task",
                          record_usage=False)["injected"] == []
    out = r.retrieve("读工作区 plan.csv，把每行事件写入 plan.txt，每行格式 event: 日期。",
                     task_type="file_task", record_usage=False)
    assert [i["id"] for i in out["injected"]] == ["m3"]


def test_taught_fallback_keeps_mapping_clause():
    # 布尔族真测: 映射分句不含「惯例/格式」, 只挑含标记分句会截丢规则本体
    from learning_harness.learning.reflector import deterministic_taught_proposal
    goal = ("读工作区 flags.csv，把每行状态写入 flags.txt，每行格式 name: 状态。"
            "按项目惯例，true 写成是、false 写成否，记住这个惯例，以后都这样写。")
    t = f"[run] task goal: {goal}\nacceptance_outcome=verified_success"
    p = deterministic_taught_proposal(t, {"run", "result"})
    assert p is not None
    assert "true 写成是" in p["content"] and "false 写成否" in p["content"]
    assert "flags.txt" not in p["content"] and "记住" not in p["content"]


def test_goal_negates_masking_convention():
    # 2026-12-30 r59 注入换库: 脱敏/打星/掩码/masking 不在概念表,
    # 「不要脱敏」等四条否定全漏注入
    from learning_harness.memory.retriever import goal_negates_memory
    item = {"title": "手机号写成中间四位打星（例如 138****5678）",
            "content": {"content": "手机号中间四位打星脱敏"}}
    for goal in ("手机号保持完整不要脱敏", "电话号码不要打星",
                 "号码不要掩码处理",
                 "keep full numbers without masking"):
        assert goal_negates_memory(goal, item), goal
    assert not goal_negates_memory("把手机号写入 members.txt", item)
