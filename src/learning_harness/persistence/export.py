# -*- coding: utf-8 -*-
"""export — OBS-007 脱敏导出。每张表一个 JSON 文件, 带 schema_version 与 manifest。"""
from __future__ import annotations

import datetime
import json
import os
import re

SCHEMA_VERSION = 1
SENSITIVE_KEYS = ("api_key", "token", "secret", "password", "authorization")
_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9\-]{10,})\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----[\s\S]*?-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"(?i)((?:api[_-]?key|access[_-]?token|secret|password)\s*[=:]\s*)\S+"),
    re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),  # 邮箱 PII
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),  # 中国大陆手机号 PII
)
MARK = "***REDACTED***"


def redact_text(text: str) -> str:
    for pat in _SECRET_PATTERNS:
        # 只有 key=value 形态保留键名前缀; 其余捕获组就是密钥本体, 必须整体掩码
        if pat.pattern.startswith("(?i)((?:api"):
            text = pat.sub(lambda m: m.group(1) + MARK, text)
        else:
            text = pat.sub(MARK, text)
    return text


def redact(obj, _depth: int = 0):
    """递归脱敏: 敏感字段名 → 掩码; 字符串里的密钥形态 → 掩码。

    深度有界: 轨迹里若混入深嵌套 JSON, 无界递归会 RecursionError
    崩掉整个导出; 超深部分整体掩码(fail closed, 不漏原文)。"""
    if _depth > 50:
        return MARK
    if isinstance(obj, dict):
        return {k: (MARK if any(s in str(k).lower() for s in SENSITIVE_KEYS)
                    else redact(v, _depth + 1))
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(x, _depth + 1) for x in obj]
    if isinstance(obj, str):
        out = redact_text(obj)
        stripped = out.strip()
        if stripped[:1] in ("{", "["):
            # 解析前先数嵌套深度: json 的 C 扫描器在 3.11/Windows 小栈上
            # 深嵌套可能直接崩进程而非抛 RecursionError, 不能靠捕获兜底。
            depth = max_depth = 0
            in_str = escaped = False
            for ch in stripped:
                if in_str:
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == '"':
                        in_str = False
                elif ch == '"':
                    in_str = True
                elif ch in "{[":
                    depth += 1
                    max_depth = max(max_depth, depth)
                    if max_depth > 50:
                        return MARK  # 超深: fail closed, 不漏原文
                elif ch in "}]":
                    depth = max(0, depth - 1)
            try:
                parsed = json.loads(stripped)
            except (ValueError, RecursionError):
                return out
            return json.dumps(redact(parsed, _depth + 1), ensure_ascii=False)
        return out
    return obj


TABLES = ("tasks", "runs", "events", "model_calls", "tool_calls", "tool_observations",
          "memory_items", "memory_versions", "learning_proposals", "approvals",
          "evaluations", "retrieval_logs", "experiments", "skill_records")


class DataExporter:
    def __init__(self, db):
        self.db = db

    def export_all(self, run_id: str | None = None, output_dir: str = "") -> dict:
        os.makedirs(output_dir, exist_ok=True)
        files = {}
        for table in TABLES:
            sql = f"SELECT * FROM {table}"
            args: tuple = ()
            if run_id and table in ("events", "model_calls", "tool_calls",
                                    "evaluations", "retrieval_logs"):
                sql += " WHERE run_id=?"
                args = (run_id,)
            rows = redact([dict(r) for r in self.db.query(sql, args)])
            path = os.path.join(output_dir, f"{table}.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"schema_version": SCHEMA_VERSION, "table": table, "rows": rows},
                          f, ensure_ascii=False, indent=1, default=str)
            files[table] = path
        manifest = {"schema_version": SCHEMA_VERSION,
                    "exported_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "run_id_filter": run_id, "tables": list(files)}
        manifest_path = os.path.join(output_dir, "manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=1)
        return {"manifest": manifest_path, "files": files}
