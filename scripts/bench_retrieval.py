# -*- coding: utf-8 -*-
"""bench_retrieval — 千级记忆检索的本地确定性性能基准(无网络/无密钥)。

用法: python scripts/bench_retrieval.py [--memories 2000] [--queries 50]
输出 JSON: 插入耗时、检索 p50/p95、注入字符数。数字只代表本机确定性
检索路径, 不代表模型效果。
"""
from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time

from learning_harness.sdk import LearningHarness

TOPICS = ["write file directory", "edit replace duplicate", "parse json csv",
          "count log errors", "run shell script", "search grep code",
          "read config values", "create report summary"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--memories", type=int, default=2000)
    ap.add_argument("--queries", type=int, default=50)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        lh = LearningHarness(data_dir=tmp, namespace="bench")
        t0 = time.perf_counter()
        # 直接批量写入仓储(绕过逐条合同, 只测检索路径); 内容确定性生成
        for i in range(args.memories):
            topic = TOPICS[i % len(TOPICS)]
            lh.memory.upsert_item(
                f"mem_bench_{i}", "rule", "active", f"{topic} rule {i}",
                {"task_types": ["file_task"], "namespace": "bench",
                 "tools": ["workspace.write_file"]},
                1, {"content": f"When you {topic}, verify step {i} first "
                               f"and check the result afterwards.",
                    "evidence_level": "E2"}, [])
        insert_s = time.perf_counter() - t0
        latencies, injected_chars = [], []
        for q in range(args.queries):
            goal = f"please {TOPICS[q % len(TOPICS)]} in the workspace"
            start = time.perf_counter()
            out = lh.search(goal, task_type="file_task")
            latencies.append((time.perf_counter() - start) * 1000)
            injected_chars.append(out["injection_cost_chars"])
        lh.close()
    latencies.sort()
    def pct(p: float) -> float:
        return round(latencies[min(len(latencies) - 1,
                                    int(len(latencies) * p))], 2)
    print(json.dumps({
        "memories": args.memories, "queries": args.queries,
        "insert_seconds": round(insert_s, 3),
        "search_ms_p50": pct(0.50), "search_ms_p95": pct(0.95),
        "search_ms_max": round(latencies[-1], 2),
        "avg_injection_chars": round(statistics.mean(injected_chars), 1),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
