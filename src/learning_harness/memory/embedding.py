# -*- coding: utf-8 -*-
"""embedding — 混合检索的向量信号: 本地哈希(默认)/本地语义/硅基流动远程。

诚实定位: 默认哈希是特征哈希(feature hashing)词项/字符 n-gram 向量,
不是神经语义模型; 它对同义改写的泛化远弱于真 embedding。价值在于:
零成本给混合检索一个可复现的向量信号。真语义有两条可选路径:
memory_embedding="semantic"(fastembed 本地 ONNX)与
memory_embedding="siliconflow"(硅基流动远程 API, 默认 BAAI/bge-m3);
两者不可用时都 fail-closed 回退哈希信号, 检索不崩、不误注入。
默认开启可关(memory_embedding="off")。
"""
from __future__ import annotations

import hashlib
import math
import os
import re
from functools import lru_cache

from ..core.config import api_key_header_safe, sanitize_api_key
from .retriever import concept_tokens, tokens

_DIM = 256


def _features(text: str) -> list[str]:
    text = (text or "").lower()
    feats = list(tokens(text))
    # 概念特征加权: 同义改写(欠款/赤字→money)靠概念对齐, 补哈希词项盲区
    for cid in concept_tokens(text):
        feats.extend([f"concept:{cid}"] * 3)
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


def _vec_scores(vecs: list[list[float]], count: int) -> list[float] | None:
    """[query, *docs] 向量 → 余弦分数(0~1); 形状不对返回 None(调用方回退)。"""
    if len(vecs) != count + 1 or not vecs or not vecs[0]:
        return None
    dim = len(vecs[0])
    if any(len(v) != dim or not all(math.isfinite(x) for x in v) for v in vecs):
        return None
    q = vecs[0]
    qn = math.sqrt(sum(x * x for x in q)) or 1.0
    out = []
    for v in vecs[1:]:
        vn = math.sqrt(sum(x * x for x in v)) or 1.0
        cos = sum(a * b for a, b in zip(q, v)) / (qn * vn)
        out.append(round(max(0.0, min(1.0, cos)), 3))
    return out


def semantic_scores(query: str, documents: list[str],
                    model=None) -> list[float]:
    """真语义余弦相似度(0~1); 模型不可用时回退哈希信号。"""
    if not documents:
        return []
    model = model if model is not None else _load_semantic_model()
    if model is None:
        return embedding_scores(query, documents)
    try:
        vecs = [list(map(float, v)) for v in model.embed([query, *documents])]
    except Exception:
        return embedding_scores(query, documents)
    scores = _vec_scores(vecs, len(documents))
    return scores if scores is not None else embedding_scores(query, documents)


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


# --- 硅基流动远程语义嵌入(memory_embedding="siliconflow") ---
# POST {base_url}/embeddings(OpenAI 兼容形状), 默认
# https://api.siliconflow.cn/v1/embeddings + BAAI/bge-m3。
# 密钥纪律: key 只从环境变量 SILICONFLOW_API_KEY 读取(CLI 会先把
# keys.env 装入环境), 绝不进 config.json、不进日志/异常/返回值。
# 无 key / 超时 / HTTP 错误 / 响应形状不对 → 一律回退本地哈希信号,
# 检索照常进行(fail-closed), 不抛错、不误注入。
SILICONFLOW_API_KEY_ENV = "SILICONFLOW_API_KEY"
SILICONFLOW_DEFAULT_MODEL = "BAAI/bge-m3"
SILICONFLOW_DEFAULT_BASE_URL = "https://api.siliconflow.cn/v1"
SILICONFLOW_DEFAULT_TIMEOUT_S = 10.0
_SF_CACHE: dict = {}
_SF_LAST: dict = {"ok": None, "detail": "not probed"}


def siliconflow_endpoint(base_url: str | None = None) -> str:
    """base_url 可写到 /v1 或写全 /v1/embeddings, 两种都归一为完整端点。"""
    u = (base_url or SILICONFLOW_DEFAULT_BASE_URL).strip().rstrip("/")
    if not u:
        u = SILICONFLOW_DEFAULT_BASE_URL
    return u if u.endswith("/embeddings") else u + "/embeddings"


def siliconflow_embed(texts: list[str],
                      model: str = SILICONFLOW_DEFAULT_MODEL,
                      base_url: str | None = None,
                      timeout_s: float = SILICONFLOW_DEFAULT_TIMEOUT_S,
                      ) -> list[list[float]] | None:
    """批量取远程向量; 任何失败返回 None(调用方回退哈希), 不抛错。

    一次请求带全部文本。瞬时网络/5xx 重试一次, 401/403 不重试(重连
    有效 key 才有意义)。成功结果进程内缓存, 同批文本不重复花额度。
    异常一律吞掉且只记状态码类别: httpx 异常可能带请求头, key 不进日志。
    """
    if not texts:
        return []
    cache_key = (model, base_url or "", tuple(texts))
    if cache_key in _SF_CACHE:
        return [list(v) for v in _SF_CACHE[cache_key]]
    api_key = sanitize_api_key(os.environ.get(SILICONFLOW_API_KEY_ENV, ""))
    if not api_key or not api_key_header_safe(api_key):
        _SF_LAST.update(ok=False, detail="no usable key")
        return None
    vecs = None
    for attempt in range(2):
        try:
            import httpx
            resp = httpx.post(
                siliconflow_endpoint(base_url),
                json={"model": model or SILICONFLOW_DEFAULT_MODEL,
                      "input": [t or "" for t in texts],
                      "encoding_format": "float"},
                headers={"Authorization": f"Bearer {api_key}",
                         "Content-Type": "application/json"},
                timeout=max(0.1, float(timeout_s or SILICONFLOW_DEFAULT_TIMEOUT_S)),
            )
            if resp.status_code in (401, 403):
                _SF_LAST.update(ok=False, detail=f"auth rejected HTTP {resp.status_code}")
                return None
            if resp.status_code >= 500 and attempt == 0:
                continue
            resp.raise_for_status()
            data = resp.json().get("data")
            if not isinstance(data, list) or len(data) != len(texts):
                _SF_LAST.update(ok=False, detail="bad response shape")
                return None
            ordered = sorted(data, key=lambda d: d.get("index", 0)
                             if isinstance(d, dict) else 0)
            vecs = [[float(x) for x in d["embedding"]] for d in ordered]
            break
        except Exception as e:
            if attempt == 0 and type(e).__name__ in (
                    "ConnectError", "ConnectTimeout", "ReadTimeout", "PoolTimeout"):
                continue
            _SF_LAST.update(ok=False, detail=type(e).__name__)
            return None
    if not vecs or not vecs[0]:
        return None
    dim = len(vecs[0])
    if any(len(v) != dim or not all(math.isfinite(x) for x in v) for v in vecs):
        _SF_LAST.update(ok=False, detail="bad vector shape")
        return None
    if len(_SF_CACHE) > 512:
        _SF_CACHE.clear()
    _SF_CACHE[cache_key] = [list(v) for v in vecs]
    _SF_LAST.update(ok=True, detail=f"ok dim={dim}")
    return vecs


def embedding_status(mode: str = "hash") -> dict:
    """嵌入通道状态(doctor/health 用): 不回显 key, 只报可用性与回退。"""
    mode = (mode or "hash").lower()
    if mode == "siliconflow":
        has_key = bool(sanitize_api_key(os.environ.get(SILICONFLOW_API_KEY_ENV, "")))
        return {"mode": mode, "key_configured": has_key,
                "last_probe": dict(_SF_LAST),
                "fallback": "hash",
                "hint": "" if has_key else "未配置 SILICONFLOW_API_KEY, 实际使用本地哈希"}
    if mode == "semantic":
        return {"mode": mode, "model": _SEMANTIC_MODEL,
                "loaded": _semantic_model is not None,
                "failed": _semantic_failed, "fallback": "hash"}
    return {"mode": mode, "fallback": "none" if mode == "hash" else "hash"}


def siliconflow_scores(query: str, documents: list[str],
                       model: str = SILICONFLOW_DEFAULT_MODEL,
                       base_url: str | None = None,
                       timeout_s: float = SILICONFLOW_DEFAULT_TIMEOUT_S,
                       ) -> list[float]:
    """硅基流动语义余弦相似度(0~1); API 不可用时回退哈希信号。"""
    if not documents:
        return []
    vecs = siliconflow_embed([query, *documents], model=model,
                             base_url=base_url, timeout_s=timeout_s)
    scores = _vec_scores(vecs, len(documents)) if vecs else None
    return scores if scores is not None else embedding_scores(query, documents)


class SiliconFlowEmbeddingProvider:
    """硅基流动远程 provider; 无 key/API 不可用时回退哈希向量。"""

    def __init__(self, model: str = SILICONFLOW_DEFAULT_MODEL,
                 base_url: str | None = None,
                 timeout_s: float = SILICONFLOW_DEFAULT_TIMEOUT_S):
        self.model = model or SILICONFLOW_DEFAULT_MODEL
        self.base_url = base_url
        self.timeout_s = timeout_s

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vecs = siliconflow_embed(texts, model=self.model,
                                 base_url=self.base_url,
                                 timeout_s=self.timeout_s)
        return vecs if vecs is not None else [hash_embed(t) for t in texts]
