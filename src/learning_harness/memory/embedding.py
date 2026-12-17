# -*- coding: utf-8 -*-
"""embedding — 本地确定性哈希 embedding(无依赖、无网络、无密钥)。

诚实定位: 这是特征哈希(feature hashing)词项/字符 n-gram 向量, 不是神经
语义模型; 它对同义改写的泛化远弱于真 embedding。价值在于: 零成本给混合
检索一个可复现的向量信号, 接口与可选神经 provider 相同, 将来有检索基准
证明增益后可替换。默认开启可关(memory_embedding="off")。
"""
from __future__ import annotations

import hashlib
import math
import re
from functools import lru_cache

from .retriever import tokens

_DIM = 256


def _features(text: str) -> list[str]:
    text = (text or "").lower()
    feats = list(tokens(text))
    compact = re.sub(r"\s+", "", text)
    for n in (3, 4):
        feats.extend(compact[i:i + n] for i in range(max(0, len(compact) - n + 1)))
    return feats


@lru_cache(maxsize=4096)
def _hash_embed_cached(text: str, dim: int) -> tuple:
    vec = [0.0] * dim
    for feat in _features(text):
        digest = hashlib.sha256(feat.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        return tuple(vec)
    return tuple(v / norm for v in vec)


def hash_embed(text: str, dim: int = _DIM) -> list[float]:
    """特征哈希向量(L2 归一化)。同一文本恒得同一向量, 跨进程稳定; 带缓存。"""
    return list(_hash_embed_cached(text or "", dim))


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def embedding_scores(query: str, documents: list[str]) -> list[float]:
    """query 与每篇文档的余弦相似度, 截断到 0~1。"""
    q = hash_embed(query)
    return [round(max(0.0, min(1.0, cosine(q, hash_embed(d)))), 3)
            for d in documents]


class HashEmbeddingProvider:
    """与 VectorRetriever 的 EmbeddingProvider 协议兼容的本地 provider。"""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [hash_embed(t) for t in texts]
