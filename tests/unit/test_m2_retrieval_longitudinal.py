# -*- coding: utf-8 -*-
"""M2: 检索注入挤出修复 + 纵向学习曲线工具。

回归背景(2026-12-18 惯例迁移实测, docs/benchmark-results.md Experiment 4):
相关分饱和 + 排序靠资历分, 4 条高频记忆注入几乎每个任务, 真正相关的
惯例记忆被挤出 top-k, 候选组 36 次失败中 20 次为检索挤出; 反思器英文
记忆与中文目标主题词零重叠。本文件用同构的合成记忆复现并锁定修复。
"""
from learning_harness.evaluation.longitudinal import (compute_longitudinal,
                                                     run_longitudinal)
from learning_harness.evaluation.benchmark import BenchmarkDataset
from learning_harness.memory.retriever import (Retriever, concept_tokens,
                                               relevance, subject_terms,
                                               topical_scores)


class _Mem:
    def __init__(self, items):
        self.items = items

    def list_items(self, status=None):
        return [i for i in self.items if status is None or i["status"] == status]

    def bump_usage(self, _id):
        pass


def _item(mid, title, content, *, status="monitored", level="E1",
          verified=0, support=0, keywords=None):
    return {"id": mid, "title": title, "item_type": "rule", "status": status,
            "scope": {"task_types": ["file_task"],
                      "tools": ["workspace.write_file"],
                      "keywords": keywords or []},
            "content": {"content": content, "evidence_level": level},
            "verified_outcomes": verified, "regression_count": 0,
            "usage_count": 0, "support_runs": [f"run{i}" for i in range(support)],
            "created_at": "2026-12-18T00:00:00+00:00"}


def _convention_library():
    """与 M1 同构: 4 条高资历高频记忆 + 若干低资历惯例记忆。"""
    senior = dict(status="active", level="E3", verified=9, support=5)
    items = [
        _item("mem_boolean", "Ambiguous boolean convention file content",
              "When a boolean flag format is ambiguous, ask the user to "
              "clarify before writing the file.", **senior),
        _item("mem_ratio", "Write decimal ratios as per-mille in seed_ratio.txt",
              "Project convention: write ratios as per-mille, e.g. 0.123 "
              "as 123‰, single line.", **senior),
        _item("mem_tag", "Write release tag to seed_tag.txt",
              "Project convention: release version tag format rel_1_2_3, "
              "single line.", **senior),
        _item("mem_date", "Write exact single-line date content for seed_date.txt",
              "Project convention: date format DD-Mon-YYYY, single line.",
              **senior),
        _item("mem_money", "Format negative currency amounts with parentheses",
              "Project convention: money with ¥, thousands separators and "
              "two decimals; negative amounts in parentheses, e.g. (¥1,234.50)."),
        _item("mem_truncate", "Truncate decimals toward zero to two places",
              "Project convention: decimal values truncated toward zero, "
              "never rounded, e.g. 1.239 becomes 1.23."),
        _item("mem_name", "Write English names as FAMILY, Given",
              "Project convention: author name format FAMILY, Given with "
              "surname in capitals, e.g. LI, Wei."),
        _item("mem_kb", "File size in decimal KB with one decimal",
              "Project convention: file size uses decimal KB (1 KB = 1000 "
              "bytes), one decimal place, e.g. 2.5 KB."),
    ]
    # M2 准入会把来源种子目标的主题词写进 scope.keywords, 合成库同构模拟
    subjects = {"mem_boolean": ["布尔", "boolean"], "mem_ratio": ["比例", "千分比"],
                "mem_tag": ["版本", "发布标签"], "mem_date": ["日期", "date"],
                "mem_money": ["金额", "负数", "括号"],
                "mem_truncate": ["小数", "截断", "向零"],
                "mem_name": ["人名", "英文"], "mem_kb": ["文件大小", "字节"]}
    for item in items:
        item["scope"]["keywords"] = subjects[item["id"]]
    return items


def test_retrieval_crowding_regression_money_task_gets_money_memory():
    """M1 挤出复现: 金额任务必须注入金额记忆, 且高资历无关记忆被过滤。"""
    r = Retriever(_Mem(_convention_library()), min_relevance=0.45, top_k=5)
    out = r.retrieve("按项目惯例，把金额 -123456.7 写入 balance.txt，只写金额一行。",
                     task_type="file_task", run_id="m2_money")
    injected = [i["id"] for i in out["injected"]]
    assert injected[0] == "mem_money"
    assert "mem_boolean" not in injected
    assert "mem_date" not in injected
    skipped = {s["id"]: s["reason"] for s in out["skipped"]}
    assert skipped["mem_boolean"] == "low_relevance"


def test_retrieval_crowding_regression_each_subject_wins():
    cases = [
        ("按项目惯例，把 8.999 保留两位小数写入 score.txt，只写数字一行。",
         "mem_truncate"),
        ("按项目惯例，把 Mei Chen 写入 author.txt，只写一行。", "mem_name"),
        ("按项目惯例，把 12345 字节的文件大小写入 size.txt，只写一行。",
         "mem_kb"),
        ("按项目惯例，把日期 2027-03-09 写入 due_date.txt，只写日期一行。",
         "mem_date"),
        ("按项目惯例，把比例 0.045 写入 error_rate.txt，只写一行。",
         "mem_ratio"),
    ]
    for goal, want in cases:
        r = Retriever(_Mem(_convention_library()), min_relevance=0.45, top_k=5)
        out = r.retrieve(goal, task_type="file_task", run_id="m2_case")
        injected = [i["id"] for i in out["injected"]]
        assert want in injected, (goal, injected)
        assert injected[0] == want, (goal, injected)


def test_bilingual_concept_matching():
    assert "money" in concept_tokens("把金额写入 balance.txt")
    assert "money" in concept_tokens("Format negative currency amounts")
    assert "date" in concept_tokens("日期格式") & concept_tokens("date format")
    # 模板词不构成主题
    assert subject_terms("write the file content") == set()


def test_topical_scores_discount_generic_terms():
    docs = ["write file single line project convention boolean flag",
            "write file single line project convention money currency"]
    scores = topical_scores("按项目惯例把金额写入文件，只写一行", docs)
    assert scores[1] > 0.8 and scores[0] == 0.0


def test_ranking_relevance_dominates_seniority():
    """资历(证据/效用/支持)只能决胜, 不能压过主题相关性。"""
    r = Retriever(_Mem([]))
    senior_irrelevant = _item("old", "t", "x", status="active", level="E4",
                              verified=20, support=9)
    senior_irrelevant["relevance"] = 0.30
    junior_relevant = _item("new", "t", "x")
    junior_relevant["relevance"] = 0.85
    ranked = r.rank([senior_irrelevant, junior_relevant], "goal")
    assert ranked[0]["id"] == "new"
    assert "topical" in ranked[0]["score_parts"]


def test_source_goal_subject_keywords_admitted_to_scope(tmp_path):
    """准入时来源目标主题词进 scope.keywords, 中文目标可检索英文记忆。"""
    from learning_harness.sdk import LearningHarness
    with LearningHarness(data_dir=str(tmp_path / "data")) as lh:
        out = lh.learn_candidate(
            {"type": "rule", "title": "Format negative currency amounts",
             "content": "Negative money amounts use parentheses.",
             "scope": {"task_types": ["file_task"],
                       "tools": ["workspace.write_file"]},
             "evidence_refs": ["step_1"], "evidence_level": "E1"},
            passed=True, valid_refs={"step_1"}, task_type="file_task",
            goal="项目惯例：金额负数用括号表示。把金额 -9876.5 写入 seed_money.txt")
        assert out[0]["status"] == "monitored"
        item = lh.memory.get(out[0]["memory_item_id"])
        assert "金额" in item["scope"]["keywords"]
        hits = lh.search("按项目惯例把金额 -5 写入 balance.txt",
                         task_type="file_task")
        assert [i["id"] for i in hits["injected"]] == [item["id"]]


def test_relevance_concept_component():
    item = _item("m", "Format negative currency amounts",
                 "Negative money in parentheses.")
    assert relevance(item, "把金额写入 balance.txt", "file_task") >= 0.45
    assert relevance(item, "把日期写入 due.txt", "file_task") < \
        relevance(item, "把金额写入 balance.txt", "file_task")


# ── 纵向学习曲线 ──
def _rounds(spec):
    """spec: [(phase, round, [passed...]), ...]"""
    return [{"phase": phase, "round": rnd,
             "runs": [{"task_id": f"t{i}", "passed": p,
                       "prompt_tokens": 1000, "latency_ms": 100,
                       "memory_injected_ids": ["m1"] if phase != "baseline" else []}
                      for i, p in enumerate(passes)]}
            for phase, rnd, passes in spec]


def test_longitudinal_sample_efficiency_and_curve():
    m = compute_longitudinal(_rounds([
        ("baseline", 0, [False] * 10),
        ("candidate", 1, [True] * 4 + [False] * 6),
        ("candidate", 2, [True] * 8 + [False] * 2),
        ("candidate", 3, [True] * 9 + [False]),
        ("candidate", 4, [True] * 9 + [False]),
    ]))
    assert [c["pass_rate"] for c in m["curve"]] == [0.0, 0.4, 0.8, 0.9, 0.9]
    se = m["sample_efficiency"]
    assert se["rounds_to_stable"] == 2       # 0.8 起连续两轮 ≥80%
    assert se["rounds_to_half"] == 2
    assert se["baseline_pass_rate"] == 0.0
    assert m["forgetting"] is None           # 无 retention 轮不编造
    assert any("遗忘率不可测" in n for n in m["notes"])


def test_longitudinal_forgetting_and_negative_transfer():
    m = compute_longitudinal(_rounds([
        ("baseline", 0, [True, True, False, False]),
        ("candidate", 1, [True, False, True, True]),   # t1 负迁移
        ("candidate", 2, [True, True, True, True]),
        ("retention", 3, [True, True, True, False]),
    ]))
    f = m["forgetting"]
    assert f["absolute_drop_vs_peak"] == 0.25
    assert f["relative_drop_vs_peak"] == 0.25
    last = m["negative_transfer_last_round"]
    assert last["negative_transfer_rate"] == 0.0
    assert last["positive_transfer_rate"] == 0.5
    allr = m["negative_transfer_all_rounds"]
    assert allr["negative"] == 1 and allr["paired"] == 8


def test_longitudinal_no_baseline_no_transfer_claim():
    m = compute_longitudinal(_rounds([("candidate", 1, [True, False])]))
    assert m["negative_transfer_last_round"] is None
    assert any("负迁移率不可测" in n for n in m["notes"])


async def test_run_longitudinal_runner_phases(tmp_path):
    dataset = BenchmarkDataset([
        {"task_id": "a", "task_type": "file_task", "goal": "ga",
         "acceptance": {"output_contains": {"text": "x"}}},
        {"task_id": "b", "task_type": "file_task", "goal": "gb",
         "acceptance": {"output_contains": {"text": "x"}}}])
    calls = []

    class FakeHarness:
        async def execute(self, goal, acceptance, task_type, use_memory,
                          learn, workspace, **kw):
            calls.append((goal, use_memory, learn))
            return {"passed": use_memory, "latency_ms": 5, "error_code": "",
                    "memory_injected": ["m1"] if use_memory else [],
                    "usage_total": {"prompt_tokens": 100},
                    "model_calls": 1, "tool_calls": 1, "turns": 1,
                    "reflection": {"proposals": []}, "contract_actions": []}

    result = await run_longitudinal(
        FakeHarness(), dataset, rounds=2, base_dir=str(tmp_path / "long"),
        log=lambda *a: None)
    assert result["valid"] is True
    phases = [(r["phase"], r["round"]) for r in result["rounds"]]
    assert phases == [("baseline", 0), ("candidate", 1),
                      ("candidate", 2), ("retention", 3)]
    # baseline 无记忆不学习; candidate 有记忆+学习; retention 有记忆不学习
    assert calls[0][1:] == (False, False)
    assert calls[2][1:] == (True, True)
    assert calls[-1][1:] == (True, False)
    m = result["metrics"]
    assert m["curve"][0]["pass_rate"] == 0.0
    assert m["curve"][-1]["pass_rate"] == 1.0
    assert m["forgetting"]["absolute_drop_vs_peak"] == 0.0


def test_synonym_goal_bridges_scope_keywords_by_concept():
    """2026-12-29 注入扩样真洞: scope 关键词「占比/百分比」与目标
    「比例/通过率」字面零重叠, 硬门+低相关分让百分比惯例换说法就漏注入;
    无关的金额/日期目标仍不得误注入。"""
    item = _item("m_pct", "把每行占比按项目惯例写成百分比加一位小数",
                 "把每行占比按项目惯例写成百分比加一位小数",
                 keywords=["每行格式", "item", "百分比", "fruit",
                           "把每", "每行", "行占", "占比"])
    item["scope"]["task_types"] = []
    item["scope"]["tools"] = []
    r = Retriever(_Mem([item]), min_relevance=0.45, top_k=5)
    for goal in ("把 survey.csv 里的比例整理成文本文件输出",
                 "把 pass.csv 的通过率写入 result.txt"):
        out = r.retrieve(goal, task_type="file_task", run_id="syn")
        assert [i["id"] for i in out["injected"]] == ["m_pct"], goal
    for goal in ("把 orders.csv 金额写入 report.txt，金额加千分位",
                 "把 plan.csv 的日期写入 plan.txt",
                 "读 score.csv 写入 score.txt，占比保持小数不要写成百分比",
                 "Convert score.csv to text, keep rates as decimals "
                 "without percentages"):
        out = r.retrieve(goal, task_type="file_task", run_id="syn_irr")
        assert out["injected"] == [], goal


def test_boolean_convention_not_injected_into_name_summary_or_negation():
    """2026-12-29 r54 注入复测真洞: 布尔惯例 scope 含通用字段名 name,
    「按 name 汇总 amount」的金额任务误注入; 「不要标注是或否」因单字
    是/否进不了主题词、boolean 概念缺是或否, 否定抑制失效。"""
    item = _item("m_bool", "每行格式 name: 状态，按项目惯例，true 写成是、false 写成否",
                 "每行格式 name: 状态，按项目惯例，true 写成是、false 写成否",
                 keywords=["false", "写成否", "记住这个惯例", "每行格式",
                           "name", "状态", "flags", "把每"])
    item["scope"]["task_types"] = []
    item["scope"]["tools"] = []
    r = Retriever(_Mem([item]), min_relevance=0.45, top_k=5)
    for goal in ("读工作区 members.csv，把每行状态写入 members.txt，每行格式 name: 状态。",
                 "把会员是否启用清单写成文本，每行一个"):
        out = r.retrieve(goal, task_type="file_task", run_id="bool_rel")
        assert [i["id"] for i in out["injected"]] == ["m_bool"], goal
    for goal in ("读工作区 sales.csv，按 name 汇总 amount 写入 summary.txt",
                 "整理会员启用清单，状态不要标注是或否"):
        out = r.retrieve(goal, task_type="file_task", run_id="bool_irr")
        assert out["injected"] == [], goal


def test_temperature_convention_synonym_and_symbol_negation():
    """2026-12-30 r56 注入复测真洞: 「气温」只属 weather 概念与温度
    惯例 scope 桥不通漏注入; 「不要加℃/without degree symbol」否定
    窗口无 unit 概念命中, 抑制失效。"""
    item = _item("m_temp", "温度写成数值加℃符号（例如 26 写成 26℃）",
                 "温度写成数值加℃符号（例如 26 写成 26℃）",
                 keywords=["温度", "weather", "city", "每行格式"])
    item["scope"]["task_types"] = []
    item["scope"]["tools"] = []
    r = Retriever(_Mem([item]), min_relevance=0.45, top_k=5)
    for goal in ("读工作区 weather.csv，把每行温度写入 weather.txt，每行格式 city: 温度。",
                 "把 temps.csv 里的气温整理成文本文件输出"):
        out = r.retrieve(goal, task_type="file_task", run_id="temp_rel")
        assert [i["id"] for i in out["injected"]] == ["m_temp"], goal
    for goal in ("读 weather.csv 写入 weather.txt，温度保持纯数字不要加℃",
                 "Convert temps.csv to text, keep temperatures as plain "
                 "numbers without degree symbol",
                 "把 orders.csv 金额写入 report.txt，金额加千分位"):
        out = r.retrieve(goal, task_type="file_task", run_id="temp_irr")
        assert out["injected"] == [], goal


def test_negated_date_goal_does_not_inject_generic_format_memories():
    """2026-12-30 r72 多记忆扩样遗留: 「日期保持原始格式…不要写成年*月*日」
    日期惯例被正确否定抑制, 但手机号脱敏/百分比两条无关惯例靠泛词
    「格式/原始」+ concept:format 顶过阈值误注入。泛格式词不区分主题,
    与 csv/name 同理不得计分; 相关目标仍须正常注入。"""
    phone = _item("m_phone", "手机号脱敏格式惯例",
                  "在处理或记录手机号时，必须将手机号中间的四位数字替换为星号，"
                  "保留前三位和后四位。边界: 若用户明确要求保留原始数据则不适用。",
                  keywords=["手机号", "phone number", "脱敏", "masking",
                            "记住", "住惯", "手机", "机号"])
    phone["scope"]["task_types"] = ["data_processing"]
    pct = _item("m_pct_en", "Format rate as percentage with one decimal",
                "Use 'name: X.Y%' format for each line when writing rates",
                keywords=["subject", "主题词", "score", "把每", "每行",
                          "行写", "行格", "格式"])
    pct["scope"]["task_types"] = []
    pct["scope"]["tools"] = []
    date = _item("m_date_zh", "CSV 转文本时跳过表头并把 ISO 日期写成中文年月日",
                 "把 ISO 日期写成中文年月日",
                 keywords=["csv", "txt", "日期", "date", "格式转换", "plan",
                           "表头", "header"])
    date["scope"]["task_types"] = []
    date["scope"]["tools"] = []
    amount = _item("m_amount", "把每行金额按项目惯例写成千分位加两位小数",
                   "把每行金额按项目惯例写成千分位加两位小数",
                   keywords=["每行", "item", "金额", "sales", "csv",
                             "把每", "行金", "额按"])
    amount["scope"]["task_types"] = []
    amount["scope"]["tools"] = []
    r = Retriever(_Mem([phone, pct, date, amount]),
                  min_relevance=0.45, top_k=5)
    out = r.retrieve("日期保持原始格式写入 events.txt，不要写成年*月*日",
                     task_type="file_task", run_id="neg_date")
    assert out["injected"] == [], [i["id"] for i in out["injected"]]
    # 同源双计数: 标题「小数」字面 + concept:decimal 算 2 个主题词,
    # 让金额惯例在否定百分比目标里被 scope 救回误注入
    out = r.retrieve("占比保持小数写入 report.txt，不要写成百分比",
                     task_type="file_task", run_id="neg_pct")
    assert out["injected"] == [], [i["id"] for i in out["injected"]]
    out = r.retrieve("读 members.csv，把姓名和手机号写入 members.txt",
                     task_type="file_task", run_id="phone_rel")
    assert "m_phone" in [i["id"] for i in out["injected"]]
    out = r.retrieve("读 report.csv，把每行名称和占比写入 report.txt",
                     task_type="file_task", run_id="pct_rel")
    assert "m_pct_en" in [i["id"] for i in out["injected"]]
