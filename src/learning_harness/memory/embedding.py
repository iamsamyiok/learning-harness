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
from .retriever import CONCEPTS, concept_tokens

# 512 维(旧 256): 概念表扩充后特征更多, 升维降低哈希碰撞互相抵消。
_DIM = 512

# 停用字/词: 几乎每条记忆与查询都含, 只稀释主题信号(旧版全部计 1 分,
# 模板句"这是用户偏好, 回复时按这个规矩来"就能把真主题挤出 top-5)。
# 概念词豁免: "不进位/从大到小"含停用字但本身是主题词, 照常计分。
_STOP_CHARS = set("的了是在和与及或把被让给对从到就也都还又再很更最这那哪么怎什"
                  "吗呢吧啊我你他她它不没别个时")
_STOP_TOKENS = {
    "怎么", "什么", "怎样", "如何", "为什么", "这是", "这个", "那个", "还有",
    "用户", "偏好", "规矩", "惯例", "回复", "时候", "可以", "需要", "应该",
    "进行", "使用", "按照", "一个", "一下", "the", "and", "for", "with",
    "that", "this", "when", "use", "using", "only", "always",
}
_CONCEPT_TERMS = frozenset(
    w for en, zh in CONCEPTS.values() for w in (*en, *zh))
_WORD = re.compile(r"[a-z0-9]+")
_CJK_CHUNK = re.compile(r"[\u4e00-\u9fff]+")


def _stem(word: str) -> str:
    """英文轻量词干: formatting/formatted→format 类对齐, 不引第三方库。"""
    for suffix in ("ing", "edly", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[:-len(suffix)]
    return word


def _weighted_features(text: str) -> dict[str, float]:
    """加权特征(差距项2): 概念×3 主导同义对齐, 词项/bigram×1,
    概念表面词×0.5 给精确命中加成, 单字×0.2, 字 3/4-gram 降到
    0.25/0.15(旧版每条 n-gram 与主题词同权, 长文本噪声淹没主题);
    停用词不计分; 重复出现亚线性加权(1+0.25·ln(1+额外次数))。"""
    text = (text or "").lower()
    feats: dict[str, float] = {}

    def add(feat: str, weight: float) -> None:
        feats[feat] = feats.get(feat, 0.0) + weight

    counts: dict[str, int] = {}
    for word in _WORD.findall(text):
        counts[_stem(word)] = counts.get(_stem(word), 0) + 1
    for chunk in _CJK_CHUNK.findall(text):
        if len(chunk) == 1:
            counts[chunk] = counts.get(chunk, 0) + 1
        else:
            for i in range(len(chunk) - 1):
                bigram = chunk[i:i + 2]
                counts[bigram] = counts.get(bigram, 0) + 1
        for ch in chunk:  # 单字低权: 辣/钱等单字主题不至于零信号
            if ch not in _STOP_CHARS:
                add(f"char:{ch}", 0.2)
    for token, count in counts.items():
        if token in _STOP_TOKENS:
            continue
        if (len(token) == 2 and token not in _CONCEPT_TERMS
                and any(c in _STOP_CHARS for c in token)):
            continue  # 含停用字的跨词 bigram 多为噪声(这是/件最/么时)
        weight = 0.3 if token.isdigit() else 1.0
        add(token, weight * (1.0 + 0.25 * math.log(count)))
    # 概念特征: 同义改写(欠款/赤字/薪水→money/salary)靠概念对齐
    for cid in concept_tokens(text):
        add(f"concept:{cid}", 3.0)
    for term in _CONCEPT_TERMS:
        if len(term) >= 2 and term in text:
            add(f"term:{term}", 0.5)
    compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text)
    for n, weight in ((3, 0.25), (4, 0.15)):
        seen = {compact[i:i + n] for i in range(max(0, len(compact) - n + 1))}
        for gram in seen:
            add(f"gram{n}:{gram}", weight)
    return feats


def _features(text: str) -> list[str]:
    return list(_weighted_features(text))


@lru_cache(maxsize=4096)
def _hash_embed_cached(text: str, dim: int) -> tuple:
    vec = [0.0] * dim
    for feat, weight in _weighted_features(text).items():
        digest = hashlib.sha256(feat.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[idx] += sign * weight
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


def recall_at_k(cases: list[tuple[str, int]], documents: list[str],
                k: int = 5) -> float:
    """同义改写评测: cases=[(查询, 目标文档下标)], 返回目标进 top-k 的比例。

    数据集与改进前基线见 tests/unit/test_mature_embedding.py。"""
    if not cases:
        return 0.0
    hits = 0
    for query, target in cases:
        scores = embedding_scores(query, documents)
        order = sorted(range(len(documents)), key=lambda i: -scores[i])
        hits += target in order[:k]
    return round(hits / len(cases), 3)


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
_SEMANTIC_LAST: dict = {"ok": None, "detail": "not probed",
                        "fallback_used": False}


def semantic_installed() -> bool:
    """fastembed 是否已安装(只查规格不导入, 不触发模型下载)。"""
    import importlib.util
    try:
        return importlib.util.find_spec("fastembed") is not None
    except (ImportError, ValueError):
        return False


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
    """真语义余弦相似度(0~1); 模型不可用时回退哈希信号并记录状态。"""
    if not documents:
        return []
    injected = model is not None
    model = model if injected else _load_semantic_model()
    if model is None:
        _SEMANTIC_LAST.update(
            ok=False, fallback_used=True,
            detail="fastembed 未安装" if not semantic_installed()
            else "本地语义模型加载失败")
        return embedding_scores(query, documents)
    try:
        vecs = [list(map(float, v)) for v in model.embed([query, *documents])]
    except Exception as e:
        _SEMANTIC_LAST.update(ok=False, fallback_used=True,
                              detail=f"语义推理失败({type(e).__name__})")
        return embedding_scores(query, documents)
    scores = _vec_scores(vecs, len(documents))
    if scores is None:
        _SEMANTIC_LAST.update(ok=False, fallback_used=True,
                              detail="语义向量形状不对")
        return embedding_scores(query, documents)
    _SEMANTIC_LAST.update(ok=True, fallback_used=False,
                          detail=f"ok dim={len(vecs[0])}")
    return scores


def semantic_probe(model=None) -> dict:
    """探活本地语义通道: 真跑一次小嵌入, 报可用性/维度/回退。

    model 可注入(测试); 不注入时走真实加载(首次会下载模型缓存)。
    探活失败不抛错, 结论供 doctor/界面人话展示。"""
    injected = model is not None
    model = model if injected else _load_semantic_model()
    if model is None:
        detail = ("fastembed 未安装, 装上可选依赖后可用: "
                  "pip install \"learning-harness[semantic]\""
                  if not semantic_installed()
                  else "本地语义模型加载失败(网络/缓存问题), 已回退哈希")
        _SEMANTIC_LAST.update(ok=False, fallback_used=True, detail=detail)
        return {"ok": False, "model": _SEMANTIC_MODEL, "dim": None,
                "fallback": "hash", "detail": detail}
    try:
        vecs = [list(map(float, v)) for v in model.embed(["语义探活"])]
        if not vecs or not vecs[0] or not all(
                math.isfinite(x) for x in vecs[0]):
            raise ValueError("bad vector")
    except Exception as e:
        detail = f"语义推理失败({type(e).__name__}), 已回退哈希"
        _SEMANTIC_LAST.update(ok=False, fallback_used=True, detail=detail)
        return {"ok": False, "model": _SEMANTIC_MODEL, "dim": None,
                "fallback": "hash", "detail": detail}
    _SEMANTIC_LAST.update(ok=True, fallback_used=False,
                          detail=f"ok dim={len(vecs[0])}")
    return {"ok": True, "model": _SEMANTIC_MODEL, "dim": len(vecs[0]),
            "fallback": "hash",
            "detail": f"本地语义模型可用(维度 {len(vecs[0])})"}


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
# 远程嵌入 key 环境变量(任一即可): 通用 EMBEDDING_API_KEY 优先,
# 其次硅基流动/Cloudflare 各自惯用名。2026-12-29 实测 Cloudflare
# Workers AI bge-m3(OpenAI 兼容 /ai/v1/embeddings)中文召回 19/20,
# base_url=https://api.cloudflare.com/client/v4/accounts/<account_id>/ai/v1
# model=@cf/baai/bge-m3, memory_embedding="cloudflare"。
EMBEDDING_API_KEY_ENVS = ("EMBEDDING_API_KEY", "SILICONFLOW_API_KEY",
                          "CLOUDFLARE_API_TOKEN")


def _remote_embedding_api_key() -> str:
    for env in EMBEDDING_API_KEY_ENVS:
        key = sanitize_api_key(os.environ.get(env, ""))
        if key:
            return key
    return ""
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
    api_key = _remote_embedding_api_key()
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


def embedding_status(mode: str = "hash", probe: bool = False) -> dict:
    """嵌入通道状态(doctor/health/界面用): 不回显 key, 只报可用性、
    实际生效通道(effective_mode)与回退原因, 人话 hint 可直接展示。

    probe=True 时真探活一次(semantic 首次探活会下载模型缓存,
    siliconflow 会发一次小请求); 默认只报已知状态, 不产生副作用。"""
    mode = (mode or "hash").lower()
    if mode in ("siliconflow", "cloudflare", "remote"):
        has_key = bool(_remote_embedding_api_key())
        last = dict(_SF_LAST)
        effective = mode if has_key and last.get("ok") is not False \
            else "hash"
        return {"mode": mode, "effective_mode": effective,
                "key_configured": has_key, "last_probe": last,
                "fallback": "hash",
                "hint": "" if effective == mode else
                ("未配置远程嵌入 key(EMBEDDING_API_KEY 等), 实际使用本地哈希"
                 if not has_key else
                 f"远程嵌入上次调用失败({last.get('detail')}), 实际回退本地哈希")}
    if mode == "semantic":
        installed = semantic_installed()
        probe_result = semantic_probe() if probe else None
        last = dict(_SEMANTIC_LAST)
        usable = installed and not _semantic_failed \
            and last.get("ok") is not False
        effective = "semantic" if usable else "hash"
        if not installed:
            hint = ("本地语义模型未安装, 实际使用本地哈希; "
                    "安装: pip install \"learning-harness[semantic]\"")
        elif _semantic_failed or last.get("ok") is False:
            hint = f"本地语义不可用({last.get('detail')}), 实际回退本地哈希"
        elif _semantic_model is None and not probe:
            hint = "本地语义模型已安装, 首次检索时加载(可能下载模型缓存)"
        else:
            hint = ""
        return {"mode": mode, "effective_mode": effective,
                "model": _SEMANTIC_MODEL, "installed": installed,
                "loaded": _semantic_model is not None,
                "failed": _semantic_failed, "last_probe": last,
                "probe": probe_result, "fallback": "hash", "hint": hint}
    if mode == "off":
        return {"mode": mode, "effective_mode": "off", "fallback": "none",
                "hint": "向量信号已关闭, 只用关键词/类型/时近排序"}
    return {"mode": "hash", "effective_mode": "hash", "fallback": "none",
            "hint": "本地哈希向量(特征哈希, 非神经语义; 真语义可选 semantic/siliconflow/cloudflare)"}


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
