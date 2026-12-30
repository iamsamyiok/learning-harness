# -*- coding: utf-8 -*-
"""第76轮探针回归: sdk/quickstart/onboarding 畸形输入不崩不越界。"""
import os

import pytest

from learning_harness.onboarding import (humanize_connection_result,
                                         onboarding_status)
from learning_harness.quickstart import write_quickstart_pack
from learning_harness.sdk import LearningHarness, LearningHarnessError


def test_quickstart_dangling_symlink_not_followed(tmp_path):
    pack = tmp_path / "pack"
    pack.mkdir()
    outside = tmp_path / "outside.txt"
    os.symlink(outside, pack / "QUICKSTART.md")
    out = write_quickstart_pack(str(pack))
    assert not outside.exists()  # 悬空软链不写到目录外
    assert str(pack / "QUICKSTART.md") in out["skipped"]
    # force 也不跟随已有软链覆盖目标
    victim = tmp_path / "victim.txt"
    victim.write_text("IMPORTANT", encoding="utf-8")
    (pack / "QUICKSTART.md").unlink()
    os.symlink(victim, pack / "QUICKSTART.md")
    write_quickstart_pack(str(pack), force=True)
    assert victim.read_text(encoding="utf-8") == "IMPORTANT"


def test_quickstart_dir_is_file_and_partial_target(tmp_path):
    f = tmp_path / "afile"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        write_quickstart_pack(str(f))
    pack = tmp_path / "pack"
    (pack / "quickstart-tasks.json").mkdir(parents=True)
    out = write_quickstart_pack(str(pack), force=True)  # 不半路崩
    assert len(out["written"]) == 2 and len(out["skipped"]) == 1


def test_onboarding_malformed_inputs_do_not_crash(tmp_path):
    assert humanize_connection_result(
        {"ok": True, "latency_ms": float("inf")})["latency_ms"] is None
    assert humanize_connection_result(
        {"ok": False, "latency_ms": float("nan"),
         "error": "x"})["latency_ms"] is None
    st = onboarding_status({"providers": {"role": "executor"},
                            "workspace_root": str(tmp_path)})
    assert st["total_steps"] == 3
    st = onboarding_status({"providers": "abc",
                            "workspace_root": str(tmp_path)})
    assert st["ready"] is False


def test_sdk_param_validation_and_use_after_close(tmp_path):
    f = tmp_path / "afile"
    f.write_text("x", encoding="utf-8")
    for kwargs in ({"data_dir": str(f)},
                   {"data_dir": str(tmp_path / "a"), "top_k": "abc"},
                   {"data_dir": str(tmp_path / "b"), "top_k": 1.5},
                   {"data_dir": str(tmp_path / "c"), "min_relevance": "x"},
                   {"data_dir": str(tmp_path / "d"),
                    "embedding_timeout_s": -5},
                   {"data_dir": str(tmp_path / "e"),
                    "core_budget_chars": -1},
                   {"data_dir": str(tmp_path / "g"),
                    "namespace": "a\x1b[2Jb"}):
        with pytest.raises(LearningHarnessError):
            LearningHarness(**kwargs)
    lh = LearningHarness(data_dir=str(tmp_path / "main"))
    with pytest.raises(LearningHarnessError):
        lh.search(None)
    with pytest.raises(LearningHarnessError):
        lh.decisions(limit="x")
    lh.close()
    lh.close()  # 幂等
    with pytest.raises(LearningHarnessError):
        lh.health()
