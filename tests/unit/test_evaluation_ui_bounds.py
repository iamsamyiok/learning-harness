# -*- coding: utf-8 -*-
"""第79-80轮 evaluation/ui 面探针回归: 空验收空通过、混合否定、路径穿越、XSS、UI 重名。"""
import pathlib

import pytest

from learning_harness.evaluation.acceptance import AcceptanceCriteria
from learning_harness.evaluation.benchmark import BenchmarkDataset
from learning_harness.evaluation.dashboard import render_html, token_trend
from learning_harness.evaluation.exam import ExamStore
from learning_harness.evaluation.metrics import compute_all_metrics
from learning_harness.evaluation.plain_check import parse_check_text

HTML = (pathlib.Path(__file__).resolve().parents[2]
        / "src/learning_harness/ui/static/index.html").read_text(encoding="utf-8")


def test_empty_acceptance_fields_rejected():
    # 空 text 的 contains 恒真, 曾让任意回复 verified_success
    for crit in ({"output_contains": {}}, {"output_contains": {"text": "  "}},
                 {"file_contains": {"path": "x.txt"}},
                 {"file_exists": {}}, {"output_regex": {}},
                 {"deterministic_check": {}}, {"tool_used": {}}):
        with pytest.raises(ValueError):
            AcceptanceCriteria(crit)


def test_file_contains_streaming_big_file(tmp_path):
    (tmp_path / "big.txt").write_text("x" * 200000 + "NEEDLE" + "y" * 200000)
    r = AcceptanceCriteria({"file_contains": {"path": "big.txt", "text": "NEEDLE"}})
    assert r.evaluate({"reply": ""}, str(tmp_path))["outcome"] == "verified_success"


def test_plain_check_mixed_negation_per_quote():
    out = parse_check_text("回复里包含「完成」，不要包含「失败」")
    assert out["acceptance"] == {"output_contains": {"text": "完成"},
                                 "output_not_contains": {"text": "失败"}}
    out2 = parse_check_text("回复里不要包含「失败」，包含「完成」")
    assert out2["acceptance"]["output_not_contains"] == {"text": "失败"}
    assert out2["acceptance"]["output_contains"] == {"text": "完成"}


def test_plain_check_invalid_json_criteria_undecidable():
    out = parse_check_text('{"bogus_kind": {}}')
    assert out["state"] == "undecidable" and out["acceptance"] == {}


def test_benchmark_dataset_rejects_traversal_and_empty():
    with pytest.raises(ValueError):
        BenchmarkDataset([{"task_id": "../../evil", "goal": "g",
                           "acceptance": {"output_contains": {"text": "x"}}}])
    with pytest.raises(ValueError):
        BenchmarkDataset([{"task_id": "t", "goal": "g", "acceptance": {}}])
    with pytest.raises(ValueError):
        BenchmarkDataset([])


def test_dashboard_token_trend_and_render_escape():
    assert token_trend([{"prompt_tokens": 10}], bucket_size=-5)[0]["n"] == 1
    assert token_trend([{"prompt_tokens": float("inf")}]) == []
    html = render_html({"health": {"proposals_total": "<script>alert(1)</script>"}})
    assert "<script>alert(1)</script>" not in html


def test_metrics_dirty_numbers_filtered():
    m = compute_all_metrics([{"passed": True, "latency_ms": float("inf"),
                              "prompt_tokens": True}])
    assert m["avg_latency_ms"] is None and m["avg_prompt_tokens"] is None


def test_exam_load_bundle_hash_validated(tmp_path):
    store = ExamStore(tmp_path / "exams")
    with pytest.raises(ValueError):
        store.load_bundle("../../outside")


def test_ui_no_duplicate_loadmeta_and_jsq_onclick():
    # loadMeta 曾定义两次, 仪表盘「学习方式」被设置版覆盖永远加载中
    assert HTML.count("async function loadMeta()") == 1
    assert HTML.count("async function loadMetaStrategy()") == 1
    assert "loadMetaStrategy(); loadPrompt()" in HTML
    # onclick 参数走 jsq(JSON 编码), 不再裸拼 id/路径
    assert "const jsq =" in HTML
    assert "jsq(x.id)" in HTML and "jsq(fl.path)" in HTML and "jsq(cid)" in HTML
    assert "startsWith('/preview/')" in HTML


def test_benchmark_transient_includes_empty_response():
    from learning_harness.evaluation.benchmark_runner import PROVIDER_TRANSIENT
    assert "MODEL_EMPTY_RESPONSE" in PROVIDER_TRANSIENT
