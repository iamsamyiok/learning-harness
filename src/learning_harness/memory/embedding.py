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


# --- 真语义嵌入(可选依赖 fastembed, 本地 ONNX 推理) ---
# memory_embedding="semantic" 时启用: 模型首次使用下载并缓存到本地,
# 之后纯本地运行、无网络无密钥。依赖缺失或模型不可用时 fail-closed
# 回退哈希信号, 绝不让检索因嵌入失败而崩溃或误注入。
_SEMANTIC_MODEL = "BAAI/bge-small-zh-v1.5"
_semantic_model = None
_semantic_failed = False


def _load_semantic_model():
    global _semantic_model, _semantic_failed
    if _semantic_model is not None or _semantic_failed:
        return _semantic_model
    try:
        from fastembed import TextEmbedding
        _semantic_model = TextEmbedding(model_name=_SEMANTIC_MODEL)
    except Exception:
        _semantic_failed = True
        _semantic_model = None
    return _semantic_model


def semantic_scores(query: str, documents: list[str],
                    model=None) -> list[float]:
    """真语义余弦相似度(0~1); 模型不可用时回退哈希信号。"""
    model = model if model is not None else _load_semantic_model()
    if model is None:
        return embedding_scores(query, documents)
    try:
        vecs = [list(map(float, v)) for v in model.embed([query, *documents])]
    except Exception:
        return embedding_scores(query, documents)
    q = vecs[0]
    qn = math.sqrt(sum(x * x for x in q)) or 1.0
    out = []
    for v in vecs[1:]:
        vn = math.sqrt(sum(x * x for x in v)) or 1.0
        cos = sum(a * b for a, b in zip(q, v)) / (qn * vn)
        out.append(round(max(0.0, min(1.0, cos)), 3))
    return out


class SemanticEmbeddingProvider:
    """本地语义 provider; 依赖缺失时回退哈希向量。"""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        model = _load_semantic_model()
        if model is None:
            return [hash_embed(t) for t in texts]
        try:
            return [list(map(float, v)) for v in model.embed(texts)]
        except Exception:
            return [hash_embed(t) for t in texts]
