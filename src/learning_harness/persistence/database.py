# -*- coding: utf-8 -*-
"""database — SQLite 持久化: WAL、外键、版本化迁移、备份/恢复连接管理(§20)。"""
from __future__ import annotations

import os
import sqlite3
import threading
import time


MIGRATIONS = [
    "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);",
    """CREATE TABLE IF NOT EXISTS tasks (
        id TEXT PRIMARY KEY, goal TEXT NOT NULL, constraints_json TEXT DEFAULT '{}',
        acceptance_json TEXT DEFAULT '{}', tags_json TEXT DEFAULT '[]', created_at TEXT NOT NULL);""",
    """CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
        status TEXT NOT NULL, started_at TEXT, ended_at TEXT, end_reason TEXT,
        config_snapshot_json TEXT DEFAULT '{}', max_turns INTEGER);""",
    """CREATE TABLE IF NOT EXISTS run_steps (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
        seq INTEGER NOT NULL, step_type TEXT, status TEXT, started_at TEXT, ended_at TEXT,
        UNIQUE(run_id, seq));""",
    """CREATE TABLE IF NOT EXISTS events (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL, seq INTEGER NOT NULL,
        event_type TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}',
        payload_hash TEXT, created_at TEXT NOT NULL, UNIQUE(run_id, seq));""",
    """CREATE TABLE IF NOT EXISTS model_calls (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL, step_id TEXT, provider_id TEXT, model TEXT,
        request_summary TEXT, response_summary TEXT, usage_json TEXT DEFAULT '{}',
        status TEXT, latency_ms INTEGER);""",
    """CREATE TABLE IF NOT EXISTS tool_calls (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL, step_id TEXT, call_id TEXT,
        tool_name TEXT NOT NULL, args_redacted_json TEXT DEFAULT '{}',
        status TEXT NOT NULL, idempotency_key TEXT);""",
    """CREATE TABLE IF NOT EXISTS tool_observations (
        id TEXT PRIMARY KEY, tool_call_id TEXT NOT NULL, result_summary TEXT, result_ref TEXT,
        error_code TEXT, verification_status TEXT DEFAULT 'unverified');""",
    """CREATE TABLE IF NOT EXISTS experiences (
        id TEXT PRIMARY KEY, run_id TEXT, summary TEXT, outcome TEXT,
        scope_json TEXT DEFAULT '{}', created_at TEXT NOT NULL);""",
    """CREATE TABLE IF NOT EXISTS memory_items (
        id TEXT PRIMARY KEY, item_type TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft',
        scope_json TEXT DEFAULT '{}', current_version_id TEXT, title TEXT,
        usage_count INTEGER DEFAULT 0, verified_outcomes INTEGER DEFAULT 0,
        regression_count INTEGER DEFAULT 0, created_at TEXT NOT NULL);""",
    """CREATE TABLE IF NOT EXISTS memory_versions (
        id TEXT PRIMARY KEY, memory_item_id TEXT NOT NULL REFERENCES memory_items(id),
        version INTEGER NOT NULL, content_json TEXT NOT NULL, evidence_json TEXT DEFAULT '[]',
        created_at TEXT NOT NULL, UNIQUE(memory_item_id, version));""",
    """CREATE TABLE IF NOT EXISTS learning_proposals (
        id TEXT PRIMARY KEY, proposal_type TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft',
        payload_json TEXT NOT NULL, validation_json TEXT DEFAULT '{}',
        source_refs_json TEXT DEFAULT '[]', created_at TEXT NOT NULL);""",
    """CREATE TABLE IF NOT EXISTS approvals (
        id TEXT PRIMARY KEY, target_type TEXT NOT NULL, target_id TEXT NOT NULL,
        decision TEXT NOT NULL, actor TEXT DEFAULT 'user', scope_json TEXT DEFAULT '{}',
        expires_at TEXT, created_at TEXT NOT NULL);""",
    """CREATE TABLE IF NOT EXISTS evaluations (
        id TEXT PRIMARY KEY, run_id TEXT, evaluator_type TEXT, criteria_json TEXT DEFAULT '{}',
        result_json TEXT DEFAULT '{}', confidence_note TEXT);""",
    """CREATE TABLE IF NOT EXISTS retrieval_logs (
        id TEXT PRIMARY KEY, run_id TEXT, query_hash TEXT, candidates_json TEXT DEFAULT '[]',
        injected_ids_json TEXT DEFAULT '[]', ranking_version TEXT);""",
    """CREATE TABLE IF NOT EXISTS experiments (
        id TEXT PRIMARY KEY, hypothesis TEXT, baseline_config TEXT, candidate_config TEXT,
        dataset_version TEXT, result_json TEXT DEFAULT '{}');""",
    "CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, seq);",
    "CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id);",
    "CREATE INDEX IF NOT EXISTS idx_memory_status ON memory_items(status, item_type);",
    "CREATE INDEX IF NOT EXISTS idx_tool_calls_run ON tool_calls(run_id, call_id);",
    "CREATE INDEX IF NOT EXISTS idx_memory_status_created ON memory_items(status, created_at);",
    "CREATE INDEX IF NOT EXISTS idx_proposals_status_created ON learning_proposals(status, created_at);",
    "CREATE INDEX IF NOT EXISTS idx_approvals_target ON approvals(target_id);",
    "CREATE INDEX IF NOT EXISTS idx_retrieval_run ON retrieval_logs(run_id);",
    "CREATE INDEX IF NOT EXISTS idx_evaluations_run ON evaluations(run_id);",
    "CREATE INDEX IF NOT EXISTS idx_memory_versions_item ON memory_versions(memory_item_id, version);",
    "CREATE INDEX IF NOT EXISTS idx_runs_status_started ON runs(status, started_at);",
    "CREATE INDEX IF NOT EXISTS idx_experiences_run ON experiences(run_id);",
    # 0.14.0 会话内核: 多轮聊天会话与消息(刷新不丢), 文件版本记录(可回滚)
    """CREATE TABLE IF NOT EXISTS sessions (
        id TEXT PRIMARY KEY, title TEXT DEFAULT '', summary TEXT DEFAULT '',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL);""",
    """CREATE TABLE IF NOT EXISTS session_messages (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
        seq INTEGER NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL DEFAULT '',
        meta_json TEXT DEFAULT '{}', run_id TEXT DEFAULT '', created_at TEXT NOT NULL,
        UNIQUE(session_id, seq));""",
    "CREATE INDEX IF NOT EXISTS idx_session_messages ON session_messages(session_id, seq);",
    """CREATE TABLE IF NOT EXISTS file_versions (
        id TEXT PRIMARY KEY, workspace TEXT NOT NULL, rel_path TEXT NOT NULL,
        backup_path TEXT NOT NULL, run_id TEXT DEFAULT '', created_at TEXT NOT NULL);""",
    # 吸收批次 B: 技能演示/教训分层记录(成功存演示, 失败存教训)
    """CREATE TABLE IF NOT EXISTS skill_records (
        id TEXT PRIMARY KEY, memory_item_id TEXT NOT NULL,
        kind TEXT NOT NULL, layer TEXT NOT NULL DEFAULT 'general',
        payload_json TEXT NOT NULL DEFAULT '{}', run_id TEXT DEFAULT '',
        created_at TEXT NOT NULL);""",
    "CREATE INDEX IF NOT EXISTS idx_skill_records_item "
    "ON skill_records(memory_item_id, kind, created_at);",
    # 吸收批次 D 经验图: 节点(任务/经验/技能) + 关系边, 与记忆同库同备份
    """CREATE TABLE IF NOT EXISTS graph_nodes (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, ref_id TEXT NOT NULL,
        namespace TEXT NOT NULL DEFAULT 'default', title TEXT DEFAULT '',
        summary TEXT DEFAULT '', outcome TEXT DEFAULT '',
        payload_json TEXT DEFAULT '{}', created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL, UNIQUE(kind, ref_id, namespace));""",
    """CREATE TABLE IF NOT EXISTS graph_edges (
        id TEXT PRIMARY KEY, src_id TEXT NOT NULL, dst_id TEXT NOT NULL,
        relation TEXT NOT NULL, namespace TEXT NOT NULL DEFAULT 'default',
        weight REAL DEFAULT 1.0, evidence_json TEXT DEFAULT '{}',
        reason_code TEXT DEFAULT '', created_at TEXT NOT NULL,
        UNIQUE(src_id, dst_id, relation));""",
    "CREATE INDEX IF NOT EXISTS idx_graph_nodes_kind "
    "ON graph_nodes(namespace, kind);",
    "CREATE INDEX IF NOT EXISTS idx_graph_edges_src "
    "ON graph_edges(namespace, src_id);",
    "CREATE INDEX IF NOT EXISTS idx_graph_edges_dst "
    "ON graph_edges(namespace, dst_id);",
]

SCHEMA_VERSION = len(MIGRATIONS)  # 迁移条数即 schema 版本; 只追加, 永不改旧条目

# 给旧库补列(幂等): 记忆生命周期需要 expires_at / review_after / support 信息;
# 吸收批次 A 时序图谱: valid_from/valid_until/superseded_by/supersedes;
# 吸收批次 B 技能进化: strength_json(艾宾浩斯强度)。旧库打开即补齐, 不丢数据。
EXTRA_COLUMNS = {
    "memory_items": {
        "expires_at": "TEXT",
        "review_after": "TEXT",
        "support_runs_json": "TEXT DEFAULT '[]'",
        "valid_from": "TEXT",
        "valid_until": "TEXT",
        "superseded_by": "TEXT",
        "supersedes_json": "TEXT DEFAULT '[]'",
        "strength_json": "TEXT DEFAULT '{}'",
        "last_used_at": "TEXT",
    },
}


class Database:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        try:
            self._configure()
            self.migrate()
        except sqlite3.DatabaseError as e:
            self.conn.close()  # 迁移失败不泄漏连接(Windows 下会锁住文件)
            raise RuntimeError(
                f"数据库文件损坏或不是有效的数据库: {path}({e})。"
                "可先把该文件改名保留, 再用 backup 恢复最近备份;"
                "没有备份时改名后重启会新建空库(旧记忆在改名文件里)。") from e
        except Exception:
            self.conn.close()
            raise

    def _configure(self) -> None:
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        # 并发写入(多进程 CLI/API)时等待而非立刻 database is locked
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA synchronous=NORMAL")

    def migrate(self) -> None:
        with self._lock:
            cur = self.conn.cursor()
            cur.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
            applied = {r[0] for r in cur.execute("SELECT version FROM schema_migrations").fetchall()}
            if applied and max(applied) > len(MIGRATIONS):
                raise RuntimeError(
                    f"数据库 schema 版本 {max(applied)} 高于本程序支持的 "
                    f"{len(MIGRATIONS)}: 请升级 learning-harness, 不要用旧版打开新库")
            for version, sql in enumerate(MIGRATIONS, start=1):
                if version in applied:
                    continue
                cur.execute(sql)
                cur.execute("INSERT INTO schema_migrations(version, applied_at) "
                            "VALUES(?, datetime('now'))", (version,))
            self.conn.commit()
            for table, cols in EXTRA_COLUMNS.items():
                existing = {r[1] for r in cur.execute(f"PRAGMA table_info({table})").fetchall()}
                for col, decl in cols.items():
                    if col not in existing:
                        cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            # 时序回填: 旧记忆以创建时刻为生效时刻(valid_from), 幂等
            cur.execute("UPDATE memory_items SET valid_from=created_at "
                        "WHERE valid_from IS NULL")
            self.conn.commit()

    def _with_lock_retry(self, fn):
        """Windows 文件锁/多进程并发: database is locked 时退避重试(有界)。

        busy_timeout 已覆盖多数等待; 这里再兜一层短暂锁竞争, 不无限重试。"""
        for attempt in range(6):
            try:
                return fn()
            except sqlite3.OperationalError as e:
                if "locked" not in str(e).lower() or attempt == 5:
                    raise
                time.sleep(0.05 * (attempt + 1))

    def query(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._with_lock_retry(
                lambda: self.conn.execute(sql, args).fetchall())

    def execute(self, sql: str, args: tuple = ()) -> None:
        with self._lock:
            def _run():
                self.conn.execute(sql, args)
                self.conn.commit()
            self._with_lock_retry(_run)

    def transaction(self):
        """显式事务: with db.transaction() as cur: ... (出错自动回滚)。"""
        return _Tx(self)

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def reopen(self) -> None:
        with self._lock:
            self.conn = sqlite3.connect(self.path, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row
            try:
                self._configure()
                self.migrate()  # 恢复旧备份后自动补齐新迁移
            except Exception:
                self.conn.close()
                raise

    def integrity_ok(self) -> bool:
        with self._lock:
            row = self.conn.execute("PRAGMA quick_check").fetchone()
            return bool(row) and row[0] == "ok"


class _Tx:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self) -> sqlite3.Cursor:
        self.db._lock.acquire()
        self.cur = self.db.conn.cursor()
        self.cur.execute("BEGIN")
        return self.cur

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.db.conn.commit()
            else:
                self.db.conn.rollback()
        finally:
            self.db._lock.release()
        return False
