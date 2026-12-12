# -*- coding: utf-8 -*-
"""replay — OBS-008 轨迹回放: 只读取事件重建时间线, 绝不重新执行任何工具。"""
from __future__ import annotations

import json


class TrajectoryReplay:
    def __init__(self, db):
        self.db = db

    def replay(self, run_id: str) -> dict:
        rows = self.db.query("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,))
        steps = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
            steps.append(d)
        calls = [dict(r) for r in self.db.query(
            "SELECT call_id, tool_name, status, args_redacted_json FROM tool_calls "
            "WHERE run_id=? ORDER BY rowid", (run_id,))]
        for c in calls:
            c["args"] = json.loads(c.pop("args_redacted_json") or "{}")
        return {"run_id": run_id, "steps": steps, "tool_calls": calls,
                "note": "只读重建; 未重新执行任何工具"}
