# -*- coding: utf-8 -*-
"""doctor — 增强自检(freehand 清单⑤): 离线/JSON 自检 + 包体积报告。

旧 doctor 每次都真发模型探测(耗额度、离线必红), 且只报连通性。
增强: --offline 不发任何网络请求(配置/密钥存在性/工作区/数据目录/
数据库完整性/记忆计数/路由健康/上下文阈值/包体积), --json 单 JSON
供脚本消费。包体积只报告实测构成与可砍候选, 不砍功能面:
wheel 主体是代码本身, 砍模块=砍功能; 真正可砍的是 sdist 里的
benchmarks/docs(运行时不用)与 exe 里的重型可选依赖, 由用户拍板。
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def package_size_report() -> dict:
    """已安装包文件构成: 总量/按子目录/最大文件/__pycache__ 占比。"""
    root = Path(__file__).resolve().parent
    by_dir: dict[str, int] = {}
    files: list[tuple[int, str]] = []
    total = 0
    pycache = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        total += size
        rel = path.relative_to(root)
        key = rel.parts[0] if len(rel.parts) > 1 else "(root)"
        by_dir[key] = by_dir.get(key, 0) + size
        if "__pycache__" in rel.parts or path.suffix == ".pyc":
            pycache += size
        files.append((size, str(rel)))
    files.sort(reverse=True)
    return {
        "package_dir": str(root),
        "total_bytes": total,
        "pycache_bytes": pycache,
        "by_dir": dict(sorted(by_dir.items(),
                              key=lambda kv: -kv[1])),
        "largest_files": [{"path": p, "bytes": s} for s, p in files[:10]],
        "slim_candidates": [
            "wheel 主体是代码+界面, 砍模块即砍功能, 不建议",
            "sdist 的 benchmarks/docs 运行时不用, 可移出 MANIFEST "
            "瘦身源码包(不影响 wheel/exe, 影响源码可复现性)",
            "exe 体积大头是 Python+fastapi/uvicorn/pydantic 运行时; "
            "把 serve 改可选依赖可瘦身但默认网页界面不再开箱可用",
            "__pycache__ 不进 wheel/sdist(global-exclude), "
            "本地占用可用 doctor 报告核对后手动清",
        ],
    }


def _check(name: str, ok: bool, detail: str, warn: bool = False) -> dict:
    """warn=True 表示该项不通过也只警告不判 unhealthy(如无配置文件
    用默认值、数据库尚未创建)。"""
    return {"name": name,
            "status": "ok" if ok else "warn" if warn else "bad",
            "detail": detail}


def doctor_report(cfg, *, offline: bool = True) -> dict:
    """离线自检报告(不发网络请求)。healthy=False 当且仅当有 bad。"""
    from . import __version__
    checks: list[dict] = []
    checks.append(_check("version", True,
                         f"learning-harness {__version__} · "
                         f"Python {sys.version.split()[0]}"))
    checks.append(_check(
        "config", bool(cfg.source_path),
        cfg.source_path or "未找到配置文件, 使用默认值(先运行 setup)",
        warn=not cfg.source_path))
    if getattr(cfg, "load_warning", ""):
        checks.append(_check("config_warning", False, cfg.load_warning))
    if not cfg.providers:
        checks.append(_check("providers", False, "没有配置任何模型"))
    for p in cfg.providers:
        has_key = bool(p.resolved_api_key)
        checks.append(_check(
            f"provider:{p.id}", has_key,
            f"{p.model_name} @ {p.base_url} · "
            + ("密钥已配置(离线未验证连通)" if has_key
               else f"未找到密钥 {p.api_key_env or '(未指定变量名)'}")))
    checks.append(_check(
        "failover", True,
        f"{len(cfg.providers)} 个渠道 · 故障转移 "
        f"{'开' if cfg.failover else '关'} · 路由自学习 "
        f"{'开' if getattr(cfg, 'route_learning', True) else '关'}"))
    checks.append(_check(
        "context", True,
        f"上限 {cfg.context_limit_tokens} tokens · 软摘要 "
        f"{getattr(cfg, 'context_soft_ratio', 0.70):.0%} · 硬压缩 "
        f"{getattr(cfg, 'context_hard_ratio', 0.85):.0%}(错误行保留)"))
    workspace = cfg.resolved_workspace()
    try:
        os.makedirs(workspace, exist_ok=True)
        probe = os.path.join(workspace, ".lh-write-probe")
        open(probe, "w").close()
        os.remove(probe)
        free = shutil.disk_usage(workspace).free
        checks.append(_check("workspace", True,
                             f"可读写 {workspace} · 可用空间 "
                             f"{free // (1024 * 1024)} MiB"))
    except OSError as e:
        checks.append(_check("workspace", False, f"不可写 {workspace}: {e}"))
    data_dir = cfg.resolved_data_dir()
    db_path = os.path.join(data_dir, "harness.db")
    if os.path.isfile(db_path):
        try:
            import sqlite3
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                integrity = conn.execute(
                    "PRAGMA quick_check").fetchone()[0]
                counts = {}
                for status in ("active", "monitored"):
                    counts[status] = conn.execute(
                        "SELECT COUNT(*) FROM memory_items "
                        "WHERE status=?", (status,)).fetchone()[0]
            finally:
                conn.close()
            checks.append(_check(
                "database", integrity == "ok",
                f"{db_path} · quick_check={integrity} · "
                f"active 记忆 {counts['active']} · "
                f"试用记忆 {counts['monitored']}"))
        except Exception as e:
            checks.append(_check(
                "database", False,
                f"{db_path} 不可用: {type(e).__name__}: {e}; 恢复办法: "
                "把 harness.db 改名留底后运行任意命令自动建新库, "
                "或用 restore 恢复备份"))
    else:
        checks.append(_check("database", True,
                             f"{db_path} 尚不存在, 首次运行自动创建",
                             warn=True))
    route_stats = os.path.join(data_dir, "route-stats.json")
    if os.path.isfile(route_stats):
        try:
            import json
            data = json.loads(Path(route_stats).read_text(
                encoding="utf-8"))
            channels = data if isinstance(data, dict) else {}
            summary = "、".join(
                f"{cid} 成功 {v.get('successes', 0)}/"
                f"{v.get('attempts', 0)}"
                for cid, v in list(channels.items())[:6]
                if isinstance(v, dict)) or "无记录"
            # 渠道健康警告: 成功率<40%(样本>=5)或连续失败>=3 的渠道
            # 标 warn, 提醒降级链在靠兜底撑(成本隐性自检)
            sick = [cid for cid, v in channels.items()
                    if isinstance(v, dict) and (
                        int(v.get("consecutive_failures") or 0) >= 3
                        or (int(v.get("attempts") or 0) >= 5
                            and int(v.get("successes") or 0)
                            / max(1, int(v.get("attempts") or 0)) < 0.4))]
            checks.append(_check(
                "route_stats", not sick,
                summary + (f" · 不健康渠道: {'、'.join(sick)}"
                           "(已自动降级/熔断, 检查额度与 Key)"
                           if sick else ""),
                warn=bool(sick)))
        except Exception as e:
            checks.append(_check("route_stats", False,
                                 f"route-stats.json 损坏: {e}"))
    pkg = package_size_report()
    checks.append(_check(
        "package", True,
        f"包文件共 {pkg['total_bytes'] / 1024:.0f} KiB"
        f"(其中 __pycache__ {pkg['pycache_bytes'] / 1024:.0f} KiB, "
        "不进分发包)"))
    healthy = all(c["status"] != "bad" for c in checks)
    return {"healthy": healthy, "offline": offline,
            "checks": checks, "package": pkg}
