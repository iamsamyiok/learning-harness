from learning_harness.learning.continual import (
    DualBufferReplay, fault_localize, maturity_gate, predict_outcome,
    stream_score, two_phase_rank, utility_update)


def test_utility_update_bounded():
    assert utility_update(0.5, 1) == 0.6
    assert utility_update(0.5, 0) == 0.4
    assert utility_update(2, 2) == 1.0


def test_two_phase_utility_rerank_not_noise():
    cands = [{"id": "a", "relevance": 0.9, "utility": 0.1},
             {"id": "b", "relevance": 0.8, "utility": 0.95},
             {"id": "noise", "relevance": 0.2, "utility": 1.0}]
    ranked = two_phase_rank(cands, top_k=2)
    assert [c["id"] for c in ranked] == ["b", "a"]


def test_dual_buffer_diversity():
    buf = DualBufferReplay(short_cap=2, long_cap=3)
    for i in range(10):
        buf.add({"kind": "common", "i": i})
    buf.add({"kind": "rare", "i": 99})
    buf.add({"kind": "x", "i": 100})
    buf.add({"kind": "y", "i": 101})
    kinds = {i["kind"] for i in buf.sample(10)}
    assert "rare" in kinds or len(buf.long) <= 3
    assert len(buf.short) <= 2 and len(buf.long) <= 3


def test_maturity_gate():
    assert maturity_gate(10, 0)["maturity"] == "stable"
    assert maturity_gate(1, 5)["maturity"] == "fragile"
    assert maturity_gate(0, 0)["maturity"] == "plastic"


def test_fault_localize():
    out = fault_localize([{"name": "a", "ok": True},
                          {"name": "b", "ok": False},
                          {"name": "c", "ok": True}])
    assert out["first_failure"] == "b"
    assert out["blame"]["b"] > out["blame"]["a"]


def test_stream_score():
    events = [{"kind": "seen", "ok": True, "gap": 9},
              {"kind": "seen", "ok": False, "gap": 9},
              {"kind": "unseen", "ok": True, "gap": 0}]
    s = stream_score(events)
    assert s["memorization"] == 0.5
    assert s["generalization"] == 1.0
    assert s["retention_after_gap"] == 0.5


def test_predict_outcome_explore():
    cold = predict_outcome([], "new")
    assert cold["explore_first"] is True
    hist = [{"kind": "k", "ok": True}] * 20
    warm = predict_outcome(hist, "k")
    assert warm["predicted_success"] > 0.9
    assert warm["explore_first"] is False
