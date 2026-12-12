# event_store.py — 追加式事件权威时间线(v5 §20.2): seq 唯一/事务原子/哈希防篡改
from __future__ import annotations

import hashlib
import json

from .database import Database
from ..core.clock import utc_now, new_id


class EventStore:
    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _hash(payload_json: str) -> str:
        return hashlib.sha256(payload_json.encode()).hexdigest()[:16]

    def append(self, run_id: str, event_type: str, payload: dict) -> dict:
        with self.db._lock:
            cur = self.db.conn.cursor()
            row = cur.execute("SELECT COALESCE(MAX(seq),0)+1 AS next FROM events WHERE run_id=?", (run_id,)).fetchone()
            seq = row["next"]
            payload_json = json.dumps(payload, ensure_ascii=False, default=str)
            ev = {"id": new_id("evt"), "run_id": run_id, "seq": seq, "event_type": event_type,
                  "payload_json": payload_json, "payload_hash": self._hash(payload_json),
                  "created_at": utc_now()}
            cur.execute(
                "INSERT INTO events(id, run_id, seq, event_type, payload_json, payload_hash, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (ev["id"], ev["run_id"], ev["seq"], ev["event_type"], ev["payload_json"],
                 ev["payload_hash"], ev["created_at"]))
            self.db.conn.commit()
            return ev

    def timeline(self, run_id: str, limit: int = 500, offset: int = 0) -> list[dict]:
        rows = self.db.query(
            "SELECT * FROM events WHERE run_id=? ORDER BY seq LIMIT ? OFFSET ?",
            (run_id, limit, offset))
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d.pop("payload_json"))
            out.append(d)
        return out
