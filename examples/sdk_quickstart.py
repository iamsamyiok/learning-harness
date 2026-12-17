"""SDK quickstart: learn -> search -> health. No API key or network needed.

Run: python examples/sdk_quickstart.py
"""
import sys as _sys
for _stream in (_sys.stdout, _sys.stderr):  # Windows cp1252 控制台打印中文不崩溃
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import tempfile

from learning_harness.sdk import LearningHarness

with tempfile.TemporaryDirectory() as tmp:
    with LearningHarness(data_dir=tmp, namespace="demo",
                         registered_tools=["workspace.write_file",
                                           "workspace.list_files"]) as lh:
        decision = lh.learn_candidate(
            {"type": "rule", "title": "Check the directory before writing",
             "content": "List the directory with workspace.list_files before "
                        "workspace.write_file creates a file there",
             "scope": {"task_types": ["file_task"],
                       "tools": ["workspace.write_file"]},
             "evidence_refs": ["step_1"], "evidence_level": "E1"},
            passed=True, valid_refs={"step_1"}, task_type="file_task")
        print("contract decision:", decision[0]["status"],
              decision[0].get("reason_codes"))
        hits = lh.search("create a file in the notes directory",
                         task_type="file_task")
        print("injected:", [h["title"] for h in hits["injected"]])
        print("health:", lh.health()["admission_rate"])
