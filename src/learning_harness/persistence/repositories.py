# -*- coding: utf-8 -*-
"""repositories — Task / Run / Event 关联的 ToolCall / ModelCall / Memory / Proposal /
Approval / Evaluation / RetrievalLog 仓储。SQLite 是运行时状态的权威来源。"""
from __future__ import annotations

import hashlib
import json

from ..core import errors
from ..core.clock import new_id, utc_now
from ..core.enums import RUN_TRANSITIONS, RunStatus
from .database import Database


def _loads(s, default):
    try:
        return json.loads(s) if s else default
    except (TypeError, ValueError):
        return default


def _dumps(v) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


class TaskRepo:
    def __init__(self, db: Database):
        self.db = db

    def create(self, goal: str, constraints: dict | None = None,
               acceptance: dict | None = None, tags: list | None = None) -> str:
        tid = new_id("task")
        self.db.execute(
            "INSERT INTO tasks(id, goal, constraints_json, acceptance_json, tags_json, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (tid, goal, _dumps(constraints or {}), _dumps(acceptance or {}),
             _dumps(tags or []), utc_now()))
        return tid

    def get(self, tid: str) -> dict | None:
        rows = self.db.query("SELECT * FROM tasks WHERE id=?", (tid,))
        return self._row(rows[0]) if rows else None

    def list(self, limit: int = 50) -> list[dict]:
        return [self._row(r) for r in self.db.query(
            "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,))]

    def delete(self, tid: str) -> int:
        """删除任务及其全部运行记录(审计数据一并删除, 由用户显式发起)。"""
        run_ids = [r[0] for r in self.db.query("SELECT id FROM runs WHERE task_id=?", (tid,))]
        with self.db.transaction() as cur:
            for rid in run_ids:
                for table in ("events", "model_calls", "tool_calls", "evaluations",
                              "retrieval_logs", "run_steps"):
                    cur.execute(f"DELETE FROM {table} WHERE run_id=?", (rid,))
                cur.execute("DELETE FROM tool_observations WHERE tool_call_id IN "
                            "(SELECT id FROM tool_calls WHERE run_id=?)", (rid,))
                cur.execute("DELETE FROM runs WHERE id=?", (rid,))
            cur.execute("DELETE FROM tasks WHERE id=?", (tid,))
        return len(run_ids)

    @staticmethod
    def _row(r) -> dict:
        d = dict(r)
        for k in ("constraints_json", "acceptance_json", "tags_json"):
            d[k[:-5]] = _loads(d.pop(k), {} if k != "tags_json" else [])
        return d


class RunRepo:
    TERMINAL = {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}

    def __init__(self, db: Database):
        self.db = db

    def create(self, task_id: str, config_snapshot: dict, max_turns: int) -> str:
        rid = new_id("run")
        self.db.execute(
            "INSERT INTO runs(id, task_id, status, started_at, config_snapshot_json, max_turns) "
            "VALUES(?,?,?,?,?,?)",
            (rid, task_id, RunStatus.QUEUED.value, utc_now(), _dumps(config_snapshot), max_turns))
        return rid

    def set_status(self, rid: str, status: str, end_reason: str | None = None) -> None:
        """RUN-002: 只允许状态机里的合法转移; 终态必须写结束时间与原因。"""
        current = self.get(rid)
        if not current:
            raise errors.DATABASE_ERROR(f"run 不存在: {rid}")
        cur_status = RunStatus(current["status"])
        new_status = RunStatus(status)
        if new_status != cur_status and new_status not in RUN_TRANSITIONS[cur_status]:
            raise errors.RUN_ILLEGAL_TRANSITION(
                f"非法状态转移: {cur_status.value} → {new_status.value}")
        ended = utc_now() if new_status in self.TERMINAL else current.get("ended_at")
        if new_status in self.TERMINAL and not end_reason:
            raise errors.DATABASE_ERROR("进入终态必须提供 end_reason")
        self.db.execute("UPDATE runs SET status=?, ended_at=?, end_reason=? WHERE id=?",
                        (new_status.value, ended, end_reason or current.get("end_reason"), rid))

    def get(self, rid: str) -> dict | None:
        rows = self.db.query("SELECT * FROM runs WHERE id=?", (rid,))
        d = dict(rows[0]) if rows else None
        if d:
            d["config_snapshot"] = _loads(d.pop("config_snapshot_json"), {})
        return d

    def list(self, limit: int = 50, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM runs"
        args: tuple = ()
        if status:
            sql += " WHERE status=?"
            args = (status,)
        sql += " ORDER BY started_at DESC LIMIT ?"
        return [dict(r) for r in self.db.query(sql, args + (limit,))]


class ToolCallRepo:
    """TOOL-006: 记录 意图 → 授权 → 执行 → 结果 全过程(§3.2 问题 C)。"""

    def __init__(self, db: Database):
        self.db = db

    def upsert(self, run_id: str, call_id: str, tool_name: str, args: dict,
               status: str, idempotency_key: str = "") -> str:
        rows = self.db.query("SELECT id FROM tool_calls WHERE run_id=? AND call_id=?",
                             (run_id, call_id))
        if rows:
            self.db.execute("UPDATE tool_calls SET status=? WHERE id=?", (status, rows[0]["id"]))
            return rows[0]["id"]
        tcid = new_id("tc")
        self.db.execute(
            "INSERT INTO tool_calls(id, run_id, call_id, tool_name, args_redacted_json, status, "
            "idempotency_key) VALUES(?,?,?,?,?,?,?)",
            (tcid, run_id, call_id, tool_name, _dumps(args), status, idempotency_key))
        return tcid

    def set_status(self, run_id: str, call_id: str, status: str) -> None:
        self.db.execute("UPDATE tool_calls SET status=? WHERE run_id=? AND call_id=?",
                        (status, run_id, call_id))

    def add_observation(self, run_id: str, call_id: str, result_summary: str) -> None:
        rows = self.db.query("SELECT id FROM tool_calls WHERE run_id=? AND call_id=?",
                             (run_id, call_id))
        if not rows:
            return
        self.db.execute(
            "INSERT INTO tool_observations(id, tool_call_id, result_summary, verification_status) "
            "VALUES(?,?,?,'unverified')", (new_id("obs"), rows[0]["id"], result_summary))

    def list_for_run(self, run_id: str) -> list[dict]:
        out = []
        for r in self.db.query("SELECT * FROM tool_calls WHERE run_id=? ORDER BY rowid", (run_id,)):
            d = dict(r)
            d["args"] = _loads(d.pop("args_redacted_json"), {})
            out.append(d)
        return out

    def mark_in_flight_uncertain(self, run_id: str) -> int:
        """RUN-008: 崩溃时正在执行的工具调用 → uncertain(不重放)。"""
        cur = self.db.conn.execute(
            "UPDATE tool_calls SET status='uncertain' WHERE run_id=? AND status IN "
            "('execution_intended','execution_started')", (run_id,))
        self.db.conn.commit()
        return cur.rowcount


class ModelCallRepo:
    def __init__(self, db: Database):
        self.db = db

    def record(self, run_id: str, model: str, usage: dict, latency_ms: int, status: str) -> None:
        self.db.execute(
            "INSERT INTO model_calls(id, run_id, provider_id, model, usage_json, status, latency_ms) "
            "VALUES(?,?,?,?,?,?,?)",
            (new_id("mc"), run_id, "", model or "", _dumps(usage), status, latency_ms))

    def list_for_run(self, run_id: str) -> list[dict]:
        out = []
        for r in self.db.query("SELECT * FROM model_calls WHERE run_id=? ORDER BY rowid", (run_id,)):
            d = dict(r)
            d["usage"] = _loads(d.pop("usage_json"), {})
            out.append(d)
        return out


class EvaluationRepo:
    def __init__(self, db: Database):
        self.db = db

    def record(self, run_id: str, evaluator_type: str, criteria: dict, result: dict,
               confidence_note: str = "") -> str:
        eid = new_id("eval")
        self.db.execute(
            "INSERT INTO evaluations(id, run_id, evaluator_type, criteria_json, result_json, "
            "confidence_note) VALUES(?,?,?,?,?,?)",
            (eid, run_id, evaluator_type, _dumps(criteria), _dumps(result), confidence_note))
        return eid

    def for_run(self, run_id: str) -> list[dict]:
        out = []
        for r in self.db.query("SELECT * FROM evaluations WHERE run_id=? ORDER BY rowid", (run_id,)):
            d = dict(r)
            d["criteria"] = _loads(d.pop("criteria_json"), {})
            d["result"] = _loads(d.pop("result_json"), {})
            out.append(d)
        return out


class RetrievalLogRepo:
    def __init__(self, db: Database):
        self.db = db

    def log(self, run_id: str, query: str, candidates: list, injected: list,
            ranking_version: str, skipped: list | None = None) -> None:
        self.db.execute(
            "INSERT INTO retrieval_logs(id, run_id, query_hash, candidates_json, "
            "injected_ids_json, ranking_version) VALUES(?,?,?,?,?,?)",
            (new_id("rl"), run_id, hashlib.sha256(query.encode()).hexdigest()[:16],
             _dumps({"candidates": candidates, "skipped": skipped or []}),
             _dumps(injected), ranking_version))


class MemoryRepo:
    FTS_TABLE = "memory_fts_v2"

    def __init__(self, db: Database):
        self.db = db

    # ── 写入(版本化 + FTS 同步) ──
    def upsert_item(self, item_id: str, item_type: str, status: str, title: str, scope: dict,
                    version: int, content: dict, evidence: list,
                    expires_at: str | None = None) -> None:
        now = utc_now()
        version_id = f"mv_{item_id}_{version}"
        with self.db.transaction() as cur:
            exists = cur.execute("SELECT 1 FROM memory_items WHERE id=?", (item_id,)).fetchone()
            if exists:
                cur.execute(
                    "UPDATE memory_items SET item_type=?, status=?, scope_json=?, "
                    "current_version_id=?, title=?, expires_at=? WHERE id=?",
                    (item_type, status, _dumps(scope), version_id, title, expires_at, item_id))
            else:
                cur.execute(
                    "INSERT INTO memory_items(id, item_type, status, scope_json, current_version_id, "
                    "title, expires_at, created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (item_id, item_type, status, _dumps(scope), version_id, title, expires_at, now))
            cur.execute(
                "INSERT OR IGNORE INTO memory_versions(id, memory_item_id, version, content_json, "
                "evidence_json, created_at) VALUES(?,?,?,?,?,?)",
                (version_id, item_id, version, _dumps(content), _dumps(evidence), now))
            try:
                cur.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.FTS_TABLE} USING "
                            "fts5(item_id UNINDEXED, title, content, tokenize='trigram')")
            except Exception:
                cur.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.FTS_TABLE} USING "
                            "fts5(item_id UNINDEXED, title, content)")
            cur.execute(f"DELETE FROM {self.FTS_TABLE} WHERE item_id=?", (item_id,))
            cur.execute(f"INSERT INTO {self.FTS_TABLE}(item_id, title, content) VALUES(?,?,?)",
                        (item_id, title, self._content_text(content)))

    @staticmethod
    def _content_text(content) -> str:
        if isinstance(content, dict):
            return " ".join(str(v) for k, v in content.items()
                            if k in ("content", "title", "summary", "rule"))
        return str(content)

    def set_status(self, item_id: str, status: str) -> None:
        self.db.execute("UPDATE memory_items SET status=? WHERE id=?", (status, item_id))

    def bump_usage(self, item_id: str) -> None:
        self.db.execute("UPDATE memory_items SET usage_count=usage_count+1 WHERE id=?", (item_id,))

    def record_outcome(self, item_id: str, passed: bool) -> None:
        """注入后验收通过 → verified_outcomes+1; 未通过 → regression_count+1。
        两者都只是"注入后结果", 不等于该记忆导致了该结果。"""
        column = "verified_outcomes" if passed else "regression_count"
        self.db.execute(f"UPDATE memory_items SET {column}={column}+1 WHERE id=?",
                        (item_id,))

    def add_support(self, item_id: str, run_id: str) -> int:
        """同一规则被不同运行的证据再次支持 → support+1; ≥3 个独立运行且当前为 E1 → 升为 E2。"""
        rows = self.db.query("SELECT support_runs_json FROM memory_items WHERE id=?", (item_id,))
        if not rows:
            return 0
        runs = _loads(rows[0][0], [])
        if run_id and run_id not in runs:
            runs.append(run_id)
            self.db.execute("UPDATE memory_items SET support_runs_json=? WHERE id=?",
                            (_dumps(runs), item_id))
        return len(runs)

    # ── 读取 ──
    _SELECT = ("SELECT i.*, v.content_json AS _content_json, "
               "v.evidence_json AS _evidence_json FROM memory_items i "
               "LEFT JOIN memory_versions v ON v.id = i.current_version_id")

    def _decorate(self, row) -> dict:
        d = dict(row)
        d["scope"] = _loads(d.pop("scope_json"), {})
        d["support_runs"] = _loads(d.pop("support_runs_json", "[]"), [])
        d.pop("current_version_id", None)
        if "_content_json" in d:  # JOIN 路径: 一次查询带回当前版本(去 N+1)
            d["content"] = _loads(d.pop("_content_json"), {})
            d["evidence"] = _loads(d.pop("_evidence_json"), [])
        else:
            d["content"], d["evidence"] = {}, []
        return d

    def get(self, item_id: str) -> dict | None:
        rows = self.db.query(self._SELECT + " WHERE i.id=?", (item_id,))
        return self._decorate(rows[0]) if rows else None

    def list_items(self, status: str | None = None, item_type: str | None = None,
                   limit: int | None = None) -> list[dict]:
        q, args = self._SELECT + " WHERE 1=1", []
        if status:
            q += " AND i.status=?"
            args.append(status)
        if item_type:
            q += " AND i.item_type=?"
            args.append(item_type)
        q += " ORDER BY i.created_at DESC, i.rowid DESC"
        if limit is not None:
            q += " LIMIT ?"
            args.append(max(0, int(limit)))
        return [self._decorate(r) for r in self.db.query(q, tuple(args))]

    def versions(self, item_id: str) -> list[dict]:
        out = []
        for r in self.db.query("SELECT * FROM memory_versions WHERE memory_item_id=? "
                               "ORDER BY version", (item_id,)):
            d = dict(r)
            d["content"] = _loads(d.pop("content_json"), {})
            d["evidence"] = _loads(d.pop("evidence_json"), [])
            out.append(d)
        return out

    def current_version(self, item_id: str) -> int:
        return max((v["version"] for v in self.versions(item_id)), default=0)

    def search_fts(self, query: str, limit: int = 20) -> list[dict]:
        """MEM-003: FTS5 检索(trigram 分词, 支持中文子串)。查询过短(<3 字符)时退回 LIKE。"""
        q = (query or "").strip()
        if not q:
            return []
        try:
            self.db.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.FTS_TABLE} USING "
                "fts5(item_id UNINDEXED, title, content, tokenize='trigram')")
        except Exception:
            self.db.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.FTS_TABLE} USING "
                            "fts5(item_id UNINDEXED, title, content)")
        rows: list = []
        if len(q) >= 3:
            match = " ".join('"' + tok.replace('"', "") + '"' for tok in q.split())
            try:
                rows = self.db.query(
                    f"SELECT item_id, title FROM {self.FTS_TABLE} WHERE {self.FTS_TABLE} "
                    "MATCH ? LIMIT ?", (match, limit))
            except Exception:
                rows = []
        if not rows:
            like = f"%{q}%"
            rows = self.db.query(
                "SELECT i.id AS item_id, i.title FROM memory_items i JOIN memory_versions v "
                "ON v.id = i.current_version_id WHERE i.title LIKE ? OR v.content_json LIKE ? "
                "GROUP BY i.id LIMIT ?", (like, like, limit))
        return [dict(r) for r in rows]


class ProposalRepo:
    def __init__(self, db: Database):
        self.db = db

    def create(self, proposal_type: str, payload: dict, source_refs: list,
               run_id: str = "", status: str = "draft") -> str:
        pid = new_id("prop")
        self.db.execute(
            "INSERT INTO learning_proposals(id, proposal_type, status, payload_json, "
            "validation_json, source_refs_json, created_at) VALUES(?,?,?,?,?,?,?)",
            (pid, proposal_type, status, _dumps({**payload, "run_id": run_id}),
             "{}", _dumps(source_refs), utc_now()))
        return pid

    def set_status(self, pid: str, status: str, validation: dict | None = None) -> None:
        if validation is not None:
            self.db.execute("UPDATE learning_proposals SET status=?, validation_json=? WHERE id=?",
                            (status, _dumps(validation), pid))
        else:
            self.db.execute("UPDATE learning_proposals SET status=? WHERE id=?", (status, pid))

    def get(self, pid: str) -> dict | None:
        rows = self.db.query("SELECT * FROM learning_proposals WHERE id=?", (pid,))
        return self._row(rows[0]) if rows else None

    def list(self, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM learning_proposals"
        args: tuple = ()
        if status:
            sql += " WHERE status=?"
            args = (status,)
        return [self._row(r) for r in self.db.query(
            sql + " ORDER BY created_at DESC, rowid DESC", args)]

    @staticmethod
    def _row(r) -> dict:
        d = dict(r)
        d["payload"] = _loads(d.pop("payload_json"), {})
        d["validation"] = _loads(d.pop("validation_json"), {})
        d["source_refs"] = _loads(d.pop("source_refs_json"), [])
        return d


class ApprovalRepo:
    def __init__(self, db: Database):
        self.db = db

    def create(self, target_type: str, target_id: str, decision: str, actor: str = "user",
               scope: dict | None = None, expires_at: str | None = None) -> str:
        aid = new_id("apr")
        self.db.execute(
            "INSERT INTO approvals(id, target_type, target_id, decision, actor, scope_json, "
            "expires_at, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (aid, target_type, target_id, decision, actor, _dumps(scope or {}), expires_at, utc_now()))
        return aid

    def all_for(self, target_id: str) -> list[dict]:
        out = []
        for r in self.db.query("SELECT * FROM approvals WHERE target_id=? ORDER BY rowid", (target_id,)):
            d = dict(r)
            d["scope"] = _loads(d.pop("scope_json"), {})
            out.append(d)
        return out

    def latest_for(self, target_id: str) -> dict | None:
        rows = self.all_for(target_id)
        return rows[-1] if rows else None


class SessionRepo:
    """0.14.0 会话内核: 多轮聊天会话持久化(SQLite), 刷新/重启不丢。"""

    def __init__(self, db: Database):
        self.db = db

    def create(self, title: str = "") -> dict:
        sid = new_id("session")
        now = utc_now()
        self.db.execute(
            "INSERT INTO sessions(id, title, summary, created_at, updated_at) VALUES(?,?,?,?,?)",
            (sid, title[:80], "", now, now))
        return self.get(sid)

    def get(self, sid: str) -> dict | None:
        rows = self.db.query("SELECT * FROM sessions WHERE id=?", (sid,))
        return dict(rows[0]) if rows else None

    def list(self, limit: int = 50) -> list[dict]:
        rows = self.db.query(
            "SELECT s.*, (SELECT COUNT(*) FROM session_messages m WHERE m.session_id=s.id) "
            "AS message_count FROM sessions s ORDER BY s.updated_at DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def rename(self, sid: str, title: str) -> dict | None:
        self.db.execute("UPDATE sessions SET title=?, updated_at=? WHERE id=?",
                        (title[:80], utc_now(), sid))
        return self.get(sid)

    def delete(self, sid: str) -> bool:
        with self.db.transaction() as cur:
            cur.execute("DELETE FROM session_messages WHERE session_id=?", (sid,))
            cur.execute("DELETE FROM sessions WHERE id=?", (sid,))
            return cur.rowcount > 0

    def set_summary(self, sid: str, summary: str) -> None:
        self.db.execute("UPDATE sessions SET summary=?, updated_at=? WHERE id=?",
                        (summary[:8000], utc_now(), sid))

    def add_message(self, sid: str, role: str, content: str,
                    meta: dict | None = None, run_id: str = "") -> dict:
        rows = self.db.query(
            "SELECT COALESCE(MAX(seq),0)+1 AS n FROM session_messages WHERE session_id=?", (sid,))
        seq = rows[0]["n"]
        mid = new_id("msg")
        now = utc_now()
        self.db.execute(
            "INSERT INTO session_messages(id, session_id, seq, role, content, meta_json, run_id, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (mid, sid, seq, role, content, _dumps(meta or {}), run_id, now))
        # 首条用户消息自动作标题
        sess = self.get(sid)
        if sess and not sess.get("title") and role == "user":
            self.db.execute("UPDATE sessions SET title=?, updated_at=? WHERE id=?",
                            (content.strip()[:40], now, sid))
        else:
            self.db.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))
        return {"id": mid, "session_id": sid, "seq": seq, "role": role,
                "content": content, "meta": meta or {}, "run_id": run_id, "created_at": now}

    def messages(self, sid: str, limit: int = 200) -> list[dict]:
        rows = self.db.query(
            "SELECT * FROM session_messages WHERE session_id=? ORDER BY seq DESC LIMIT ?",
            (sid, limit))
        out = []
        for r in reversed(rows):
            d = dict(r)
            d["meta"] = _loads(d.pop("meta_json"), {})
            out.append(d)
        return out
