# memory/vector.py — MEM-009 可插拔向量检索(降级回退 FTS5)
from __future__ import annotations

import json
from typing import Protocol


class EmbeddingProvider(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class VectorRetriever:
    """可插拔向量检索。需提供 EmbeddingProvider; 失败回退 FTS5。
    引入前必须有检索基准集证明比 FTS5 带来增益(v5 规范 §8.1)。"""

    def __init__(self, db, embedding: EmbeddingProvider | None = None, fts_fallback=None):
        self.db = db
        self.embedding = embedding
        self.fts_fallback = fts_fallback
        self._cache: dict[str, list[float]] = {}

    async def search(self, query: str, limit: int = 20) -> list[dict]:
        if not self.embedding:
            return self._fts_fallback_search(query, limit)
        try:
            qvec = (await self.embedding.embed([query]))[0]
            scored = []
            for item_id, vec in self._cache.items():
                sim = self._cosine(qvec, vec)
                scored.append((item_id, sim))
            scored.sort(key=lambda x: -x[1])
            return [{"item_id": iid, "score": round(s, 3)} for iid, s in scored[:limit] if s > 0.3]
        except Exception:
            return self._fts_fallback_search(query, limit)

    def _fts_fallback_search(self, query: str, limit: int) -> list[dict]:
        if self.fts_fallback:
            return self.fts_fallback.search(query, limit)
        return []

    @staticmethod
    def _cosine(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        na = sum(x * x for x in a) ** 0.5
        nb = sum(x * x for x in b) ** 0.5
        if na == 0 or nb == 0:
            return 0.0
        return dot / (na * nb)
