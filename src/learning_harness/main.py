# -*- coding: utf-8 -*-
"""main — learning-harness 命令行入口。

    learning-harness setup                 第一次使用: 选渠道、填免费 Key
    learning-harness quickstart            5 分钟跑通第一个 verified 任务的路径与示例包
    learning-harness run "你的任务"           执行任务(自动反思, 学习合同自动判定发布/拒绝)
    learning-harness proposals                查看学习候选的自动决定与原因码
    learning-harness approve <id>             (可选人工干预) 手动发布候选为记忆
    learning-harness doctor                   自检

快捷方式: learning-harness -p "你的任务"  等同于 run。
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys
import time
import urllib.error
from pathlib import Path

from . import __version__
from .application.run_service import Harness
from .core import errors
from .core.config import (PRESETS, HarnessConfig, ProviderConfig, api_key_header_safe,
                          keys_path, load_keys_env, sanitize_api_key, write_key_env)
from .core.i18n import resolve_lang, t
from .evaluation.benchmark import BenchmarkDataset
from .evaluation.benchmark_runner import BenchmarkAborted, run_experiment
from .memory.embedding import embedding_status
from .providers.openai_compatible_chat import ChatProvider

OK, BAD, WARN = "✓", "✗", "!"


# ── 通用 ──
def _lang(args) -> str:
    return resolve_lang(getattr(args, "lang", None),
                        getattr(_cfg_cache[0], "language", None) if _cfg_cache[0] else None)


_cfg_cache: list = [None]


def _cfg(args) -> HarnessConfig:
    load_keys_env()   # 每条命令都先装载本机密钥: setup 之后无需用户手动 export
    cfg = HarnessConfig.load(getattr(args, "config", None))
    if getattr(args, "lang", None):
        cfg.language = args.lang
    _cfg_cache[0] = cfg
    if getattr(args, "workspace", None):
        cfg.workspace_root = args.workspace
    if getattr(args, "yolo", False):
        cfg.approval_policy = "yolo"
    return cfg


def _terminal_confirm():
    """交互式确认: 仅在真实终端里启用; 管道/重定向下无法确认 → 一律视为未批准。"""
    def confirm(kind: str, question: str):
        try:
            if kind == "ask_user":
                answer = input(f"\nAgent 提问: {question}\n你的回答(直接回车=稍后再答): ").strip()
                return answer or None
            answer = input(f"\n需要审批: {question}\n允许执行? [y/N] ").strip().lower()
            return answer in ("y", "yes", "是")
        except (EOFError, KeyboardInterrupt):
            return None
    return confirm


def _harness(args) -> Harness:
    h = Harness(_cfg(args))
    h.recover()
    return h


def _load_acceptance(args) -> dict:
    # 验收 JSON 写坏是常见手误: 说人话并给正确例子, 不抛英文
    # JSONDecodeError 给用户(2026-12-29 错误信息审计实测)
    data = {}
    try:
        if getattr(args, "acceptance_file", None):
            data = json.load(open(args.acceptance_file, encoding="utf-8"))
        elif getattr(args, "acceptance", None):
            data = json.loads(args.acceptance)
    except FileNotFoundError:
        _fail(f"验收标准文件不存在: {args.acceptance_file}, 检查一下路径")
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        _fail("验收标准不是合法的 JSON, 检查引号和逗号。"
              '例子: --acceptance \'{"file_contains": {"path": "out.txt", "text": "ok"}}\' '
              f"(解析位置: 第 {getattr(e, 'lineno', '?')} 行"
              f"第 {getattr(e, 'colno', '?')} 列)")
    # 类型先校验: 写错要在跑任务前拦下, 不能等模型跑完几分钟才
    # 抛 ValueError(2026-12-29 实测 checks 格式白跑 175 秒)
    from .evaluation.acceptance import AcceptanceCriteria
    try:
        AcceptanceCriteria(data)
    except ValueError as e:
        _fail(f"验收标准写错了: {e}。例子见 --help 的 --acceptance 说明")
    return data


def _load_skills(directory: str | None) -> list[dict]:
    if not directory:
        return []
    parts = []
    for name in sorted(os.listdir(directory)):
        if name.lower().endswith(".md"):
            text = open(os.path.join(directory, name), encoding="utf-8", errors="replace").read()
            parts.append(f"═══ {name} ═══\n{text[:6000]}")
    if not parts:
        return []
    return [{"role": "user", "content": "[skills] 以下是用户提供的技能说明, 按需参考:\n"
            + "\n\n".join(parts)[:20000]}]


def _fail(message: str, code: int = 1) -> None:
    print(f"{BAD} {message}", file=sys.stderr)
    sys.exit(code)


# ── setup ──
def _write_key(name: str, value: str) -> None:
    write_key_env(name, value)


def cmd_setup(args) -> None:
    print("═══ learning-harness 配置向导 ═══")
    print("默认渠道免费, 密钥只写入本机 keys.env, 不会出现在配置文件或日志里。\n")
    if args.preset:
        preset_id = args.preset
    else:
        ids = list(PRESETS) + ["custom"]
        for i, pid in enumerate(ids, 1):
            if pid == "custom":
                print(f"  {i}) 自定义 OpenAI 兼容接口(thinking 默认 auto, 可加 --thinking disabled/enabled)")
            else:
                print(f"  {i}) " + PRESETS[pid]["label"]
                      + " — " + PRESETS[pid].get("thinking_note", ""))
        choice = input(f"选择 [1-{len(ids)}, 回车=1]: ").strip() or "1"
        preset_id = ids[int(choice) - 1] if choice.isdigit() and 1 <= int(choice) <= len(ids) else "modelscope"

    if preset_id == "custom":
        base_url = args.base_url or input("Base URL(如 https://api.example.com/v1): ").strip()
        model_name = args.model or input("模型名: ").strip()
        env_name = args.env_name or input("存放密钥的环境变量名 [LLM_API_KEY]: ").strip() or "LLM_API_KEY"
        preset = {"label": "自定义", "base_url": base_url, "model_name": model_name,
                  "key_env": env_name, "key_hint": ""}
    else:
        preset = dict(PRESETS[preset_id])
    if not preset.get("base_url") or not preset.get("model_name"):
        _fail("Base URL 和模型名不能为空")
    if args.key_stdin:
        # 按字节读再解码: PowerShell 管道默认 UTF-16LE 带 BOM, 文本模式会把
        # BOM/空字节混进密钥, 之后 Authorization 头直接 UnicodeEncodeError。
        # 读全部而非 readline: UTF-16 的 \n 是 0a 00, 按字节 readline 会截断在奇数长度
        raw = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else b""
        raw = raw.splitlines()[0] if raw and b"\x00" not in raw else raw
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw:
            key = raw.decode("utf-16", errors="replace")
        else:
            key = raw.decode("utf-8-sig", errors="replace")
    elif sys.stdin.isatty():
        print(f"获取地址: {preset['key_hint']}")
        key = getpass.getpass("粘贴 API Key(输入不回显): ")
    else:
        _fail("当前不是交互终端: 请用 `learning-harness setup --preset <渠道> --key-stdin` "
              "并从标准输入传入密钥")
    key = sanitize_api_key(key)
    if not key:
        _fail("没有收到密钥, 未做任何修改")
    if not api_key_header_safe(key):
        _fail("API Key 含有非 ASCII 字符(常见于 Windows 粘贴带入不可见字符或"
              "中文输入法全角字符), 无法放进 Authorization 头。"
              "请只粘贴纯英文数字的 Key 本体, 不要带引号/Bearer 前缀/中文说明")

    workspace = args.workspace or input("\n授权工作区目录(Agent 只能读写这里; 回车=当前目录): ").strip() \
        or os.getcwd()
    os.makedirs(workspace, exist_ok=True)

    _write_key(preset["key_env"], key)
    cfg = HarnessConfig.load(args.config)
    cfg.workspace_root = os.path.abspath(workspace)
    provider = ProviderConfig(id=preset_id, role="executor", base_url=preset["base_url"],
                              model_name=preset["model_name"], api_key_env=preset["key_env"],
                              proxy=preset.get("proxy", "auto"),
                              thinking=getattr(args, "thinking", None)
                              or preset.get("thinking", "auto"),
                              max_tokens=int(preset.get("max_tokens", 2048)))
    cfg.providers = [p for p in cfg.providers if p.id != preset_id] + [provider]
    saved = cfg.save(args.config)
    os.environ[preset["key_env"]] = key
    print(f"\n{OK} 密钥已写入 {keys_path()} (变量名 {preset['key_env']})")
    print(f"{OK} 配置已写入 {saved}")
    print(f"{OK} 工作区: {cfg.workspace_root}")
    from .quickstart import THINKING_NOTES
    print(f"  {THINKING_NOTES.get(provider.thinking, THINKING_NOTES['auto'])}")
    print("下一步: learning-harness quickstart  # 5 分钟跑通第一个 verified 任务\n")
    cmd_doctor(args)



# ── quickstart / mcp-server / conventions ──
def cmd_quickstart(args) -> None:
    """小白路径: 打印 5 分钟跑通第一个 verified 任务的步骤; --write 写示例包。"""
    from .quickstart import quickstart_plan, write_quickstart_pack
    write_dir = args.write or "./lh-quickstart"
    plan = quickstart_plan(write_dir)
    # 无参数也直接写出示例包(已存在不覆盖): 名字叫 quickstart 却只打印
    # 说明、还要再加 --write, 是首跑实测的预期管理卡点。--json 且未给
    # --write 时保持只读, 供机器读取计划。
    result = (write_quickstart_pack(write_dir, force=args.force)
              if args.write or not args.json else None)
    if args.json:
        print(json.dumps({"plan": plan, "written": result},
                         ensure_ascii=False, indent=2))
        return
    print("═══ 5 分钟跑通第一个 verified 任务 ═══")
    for step in plan["steps"]:
        print(f"\n{step['step']}. {step['title']}")
        print(f"   {step['command']}")
        if step.get("note"):
            print(f"   ({step['note']})")
    if result:
        for path in result["written"]:
            print(f"{OK} 已写入 {path}")
        for path in result["skipped"]:
            print(f"{WARN} 已存在未覆盖 {path}(加 --force 才覆盖)")
    else:
        print("\n示例任务包还没写出: 加 --write ./lh-quickstart 写出验收文件。")
    if result and result["written"]:
        print("\n下一步照上面第 4 步的命令跑第一个任务即可。")


def cmd_mcp_server(args) -> None:
    """MCP stdio 服务器: 把记忆检索/学习合同暴露给其它 Agent(见 mcp_server.py)。"""
    from .mcp_server import serve_stdio
    cfg = _cfg(args)
    data_dir = args.data_dir or cfg.resolved_data_dir()
    namespace = args.namespace or cfg.memory_namespace
    print(f"learning-harness MCP server (stdio) · data_dir={data_dir} "
          f"· namespace={namespace}", file=sys.stderr)
    serve_stdio(data_dir=data_dir, namespace=namespace, embedding_kwargs={
        "embedding_mode": cfg.memory_embedding,
        "embedding_model": cfg.memory_embedding_model,
        "embedding_base_url": cfg.memory_embedding_base_url,
        "embedding_timeout_s": cfg.memory_embedding_timeout_s})


def cmd_conventions(args) -> None:
    """团队惯例库导出/导入: 导入默认 dry-run, --confirm 后仍过学习合同进试用。"""
    from .sdk import LearningHarness
    cfg = _cfg(args)
    with LearningHarness(data_dir=cfg.resolved_data_dir(),
                         namespace=cfg.memory_namespace) as lh:
        if args.action == "export":
            lib = lh.export_conventions()
            text = json.dumps(lib, ensure_ascii=False, indent=2) + "\n"
            if args.out:
                with open(args.out, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
                print(f"{OK} 已导出 {len(lib['items'])} 条团队惯例 → {args.out}"
                      "(已脱敏; 导入方从 E1 试用重新开始)")
            else:
                print(text, end="")
            return
        if not args.file:
            _fail("conventions import 需要 --file 惯例库 JSON 文件")
        data = json.load(open(args.file, encoding="utf-8"))
        out = lh.import_conventions(data, confirm=args.confirm)
        for r in out["results"]:
            codes = ",".join(r.get("reason_codes") or [])
            print(f"  [{r['status']}] {r.get('title', '')}"
                  + (f" ({codes})" if codes else ""))
        if not args.confirm:
            print(f"{WARN} dry-run: 共 {out['total']} 条, 未发布任何记忆。"
                  "确认无误后加 --confirm 导入(仍过学习合同, 进 E1 试用)。")
        else:
            admitted = sum(r["status"] == "monitored" for r in out["results"])
            print(f"{OK} 导入完成: {admitted}/{out['total']} 条进入试用记忆, "
                  "其余被合同拒绝(原因码见上)。")


# ── doctor ──
async def _probe(p) -> tuple[dict, dict]:
    cp = ChatProvider(p)
    try:
        return await cp.test_connection(), await cp.probe_chat()
    finally:
        await cp.client.aclose()


def cmd_doctor(args) -> None:
    cfg = _cfg(args)
    loaded = load_keys_env()
    if getattr(args, "offline", False) or getattr(args, "json", False):
        # 离线/JSON 自检: 不发模型探测(不耗额度), 含数据库完整性/
        # 路由健康/上下文阈值/包体积构成(doctor.py)
        from .doctor import doctor_report
        report = doctor_report(cfg, offline=True)
        if getattr(args, "json", False):
            print(json.dumps(report, ensure_ascii=False, indent=1))
        else:
            print("═══ learning-harness doctor(离线) ═══")
            for c in report["checks"]:
                mark = {"ok": OK, "warn": WARN, "bad": BAD}[c["status"]]
                print(f"  {mark} [{c['name']}] {c['detail']}")
            pkg = report["package"]
            top = "、".join(f"{k} {v / 1024:.0f}KiB"
                            for k, v in list(pkg["by_dir"].items())[:5])
            print(f"  包构成: {top}")
            for cand in pkg["slim_candidates"]:
                print(f"  · 瘦身候选: {cand}")
            print("═══", t("doctor_ok" if report["healthy"]
                           else "doctor_bad", _lang(args)), "═══")
        sys.exit(0 if report["healthy"] else 1)
    healthy = True
    print("═══ learning-harness doctor ═══")
    print(f"  版本 {__version__} · Python {sys.version.split()[0]}")
    print(f"  配置文件: {cfg.source_path or '(未找到, 使用默认值 → 先运行 learning-harness setup)'}")
    if loaded:
        print(f"  {OK} 从 keys.env 加载了 {len(loaded)} 个密钥: {', '.join(loaded)}")
    if cfg.load_warning:
        print(f"  {WARN} {cfg.load_warning}")
    if not cfg.providers:
        print(f"  {BAD} 没有配置任何模型")
        sys.exit(1)
    for p in cfg.providers:
        if not p.resolved_api_key:
            healthy = False
            print(f"  {BAD} [{p.id}] 未找到密钥 {p.api_key_env or '(未指定变量名)'}")
            continue
        conn, probe = asyncio.run(_probe(p))
        healthy = healthy and conn["ok"] and probe["ok"]
        print(f"  {OK if conn['ok'] else BAD} [{p.id}] {p.model_name} @ {p.base_url} — "
              f"{conn.get('detail') or conn.get('error_code')} ({conn['latency_ms']} ms)")
        if conn["ok"]:
            print(f"  {OK if probe['ok'] else BAD} [{p.id}] 实际对话测试 — "
                  + (f"可以正常回答 ({probe['latency_ms']} ms)" if probe["ok"] else probe["error"]))
    emb = embedding_status(getattr(cfg, "memory_embedding", "hash"))
    emb_note = emb.get("hint") or (emb.get("last_probe") or {}).get("detail") or "ok"
    effective = emb.get("effective_mode") or emb["mode"]
    print(f"  {OK if effective == emb['mode'] else WARN} 记忆检索方式: "
          f"配置 {emb['mode']} / 实际 {effective} ({emb_note})")
    try:
        from .tools.web import web_channels
        _wc = web_channels()
        _ready = "、".join(c["label"] for c in _wc if c["configured"])
        _keyed = [c for c in _wc if c["key_env"] and c["configured"]]
        print(f"  {OK} 联网渠道: {_ready} (失败自动换源, 单次最多 15 秒)")
        if not _keyed:
            print("  · 还没填搜索 Key: 无 Key 也能联网(Bing 等); "
                  "设置页填 Tavily 免费 Key(tavily.com, 每月 1000 次)更稳")
    except Exception:
        pass
    workspace = cfg.resolved_workspace()
    try:
        os.makedirs(workspace, exist_ok=True)
        probe = os.path.join(workspace, ".lh-write-probe")
        open(probe, "w").close()
        os.remove(probe)
        print(f"  {OK} 工作区可读写: {workspace}")
    except OSError as e:
        healthy = False
        print(f"  {BAD} 工作区不可写: {workspace} ({e})")
    if cfg.freehand_exe:
        present = os.path.isfile(cfg.freehand_exe)
        print(f"  {OK if present else WARN} freehand-rs: {cfg.freehand_exe}"
              + ("" if present else " (文件不存在, 委托工具不可用)"))
    else:
        print("  · freehand-rs 未配置(可选; 配置后可把编码任务委托给它)")
    try:
        h = Harness(cfg)
        pending = len(h.proposals.list(status="pending_review"))
        active = len(h.memory.list_items(status="active"))
        trial = len(h.memory.list_items(status="monitored"))
        print(f"  {OK} 数据目录: {h.data_dir} (学习模式 {cfg.learning_mode} · "
              f"试用记忆 {trial} · active 记忆 {active} · 待审 {pending})")
        h.close()
    except Exception as e:
        healthy = False
        print(f"  {BAD} 数据目录不可用: {type(e).__name__}: {e}")
        if "database" in str(e).lower() or "malformed" in str(e).lower():
            # 坏库恢复指引(2026-12-30 故障扩样: 此前只报英文错误无出路)
            print("    记忆库文件可能损坏。恢复办法: 先把数据目录里的 "
                  "harness.db 改名留底(不要删), 再运行任意命令会自动建新库;"
                  "有备份时用 learning-harness restore 恢复旧记忆。")
    try:
        from .core.logsys import logs_dir, recent_errors
        print(f"  日志位置: {logs_dir()} (出错时把日志发给 Muse 排查; "
              "网页「日志」页可一键导出)")
        errs = recent_errors(3)
        if errs:
            print(f"  {WARN} 最近出错 {len(errs)} 条:")
            for e in errs:
                print(f"    · {e.get('time','')} [{e.get('stage_label','')}] "
                      f"{e.get('message','')}")
        else:
            print(f"  {OK} 最近没有出错记录")
        if cfg.load_warning:
            print(f"  {WARN} {cfg.load_warning}")
    except Exception:
        pass
    try:
        from .doctor import package_size_report
        pkg = package_size_report()
        print(f"  {OK} 上下文保鲜: 软摘要 "
              f"{getattr(cfg, 'context_soft_ratio', 0.70):.0%} / 硬压缩 "
              f"{getattr(cfg, 'context_hard_ratio', 0.85):.0%}(错误行保留) · "
              f"包文件 {pkg['total_bytes'] / 1024:.0f} KiB"
              "(doctor --offline 看构成与瘦身候选)")
    except Exception:
        pass
    print("═══", t("doctor_ok" if healthy else "doctor_bad", _lang(args)), "═══")
    sys.exit(0 if healthy else 1)


# ── run ──
SKIPPED_NAMES = {"scope_mismatch": "适用范围不符", "expired": "已过期", "budget": "超出注入预算",
                 "not_in_fts_results": "检索未命中", "low_relevance": "相关性不足",
                 "top_k": "超出条数上限", "trial_expired": "试用期到期",
                 "trial_exhausted": "试用注入次数耗尽", "not_injectable": "状态不可注入"}


def _skipped_note(out: dict) -> str:
    """记忆库里有经验却一条没注入时, 必须说清原因, 否则用户会以为学习没生效。"""
    skipped = out.get("memory_skipped") or {}
    if not skipped:
        return ""
    parts = ", ".join(f"{SKIPPED_NAMES.get(k, k)} {v} 条" for k, v in sorted(skipped.items()))
    note = f"  [未注入: {parts}]"
    if "scope_mismatch" in skipped:
        note += "\n  提示: 这些经验限定了适用范围。用 --task-type <类型> 声明任务类型, 或在目标描述里写清相关工具/关键词。"
    return note


def _print_run(out: dict) -> None:
    # passed=None 有两种含义: 无验收标准, 或 error 状态不奖惩记忆
    # (2026-12-29 实测: 文件已写对、检查全过却显示「未提供验收标准」)。
    # 显示以 checks 为准, 不拿 passed 猜。
    checks = out.get("checks") or []
    if checks and all(c["passed"] for c in checks):
        verdict = "verified_success (确定性验收通过)"
    elif checks:
        verdict = "unverified (验收未通过)"
    else:
        verdict = "unverified (未提供验收标准 → 仅为模型自述)"
    print("\n" + "─" * 56)
    print(f"运行 {out['run_id']} · 状态 {out['status']} · 验收 {verdict}")
    print(f"轮数 {out['turns']} · 工具调用 {out['tool_calls']} · 模型调用 {out['model_calls']} · "
          f"耗时 {out['latency_ms'] / 1000:.1f}s · 注入记忆 {len(out['memory_injected'])} 条"
          + _skipped_note(out))
    for c in out["checks"]:
        print(f"  {OK if c['passed'] else BAD} {c['name']}: {c['detail']}")
    if out["artifacts"]:
        print("产物: " + ", ".join(out["artifacts"]))
    if out.get("error_code"):
        print(f"错误: {out['error_code']}")
    print("─" * 56)
    from .terminal import strip_terminal_controls
    print(strip_terminal_controls(out["reply"] or out.get("question") or ""))
    refl = out.get("reflection") or {}
    if refl.get("triggered"):
        props = refl.get("proposals", [])
        published = [p for p in props if p["status"] == "monitored"]
        rejected = [p for p in props if p["status"] in ("rejected", "validation_failed")]
        pending = [p for p in props if p["status"] == "pending_review"]
        print("─" * 56)
        summary = f"反思: learning_value={refl.get('learning_value')}"
        if published:
            summary += f" · {len(published)} 条经验已按学习合同进入试用期(无需审批)"
        if rejected:
            summary += f" · {len(rejected)} 条被合同自动拒绝"
        if pending:
            summary += f" · {len(pending)} 条学习候选待审(review 模式)"
        if not props:
            summary += " · 没有产生可登记的候选"
        print(summary)
        for p in props:
            codes = ",".join(p.get("reason_codes") or [])
            print(f"  · [{p['status']}] {p.get('title', '')}" + (f" ({codes})" if codes else ""))
            why = "; ".join(p.get("problems") or []) or p.get("reason") or ""
            if why and p["status"] in ("rejected", "validation_failed"):
                print(f"    原因: {why}")
        if refl.get("error"):
            print(f"  反思未完成: {refl['error']}")
            if not published and not pending:
                # 首跑实测(0.20.0): 反思超时/空响应/schema 失败时只有上面一行小字,
                # 陌生人会误以为已经学会。必须明确说没学到+怎么办。
                print("⚠ 这次没有学到东西: 任务做完了, 但经验总结失败, 没有留下学习记录。")
                print("  怎么办: 直接重跑同一任务通常就能学到; 若反复失败, 换一个免费渠道"
                      "(learning-harness setup) 或稍后再试(免费模型限速/超时常见)。")
        if published:
            print("下一步: learning-harness proposals 查看自动决定 · learning-harness memory 查看试用记忆")
        elif pending:
            print("下一步: learning-harness proposals  →  learning-harness approve <id>")
    elif refl.get("reason_label") or refl.get("reason"):
        print(f"这次没学到东西: {refl.get('reason_label') or '这次没有总结经验'}")
    if out["status"] == "waiting_user":
        print(f'下一步: learning-harness resume {out["run_id"]} --answer "你的回答"')
    print("─" * 56)


def cmd_run(args) -> None:
    skills = _load_skills(getattr(args, "skills", None))
    h = _harness(args)
    # A2: 交互终端且非 --json 时, 流式回显模型增量输出
    h.cfg.stream_terminal = bool(getattr(args, "stream", True)) and sys.stderr.isatty() \
        and not getattr(args, "json", False)
    # 阶段行不要求 tty: 管道/日志里也能看到进展(stderr 不污染 stdout 结果)
    h.cfg.progress_terminal = not getattr(args, "json", False)
    confirm = _terminal_confirm() if sys.stdin.isatty() else None
    try:
        out = asyncio.run(h.execute(args.goal, _load_acceptance(args), getattr(args, "task_type", None),
                                    use_memory=not args.no_memory, learn=args.learn,
                                    confirm_fn=confirm, extra_messages=skills))
    finally:
        h.close()
    ut = (out.get("usage_total") or {}) if isinstance(out, dict) else {}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    else:
        _print_run(out)
        if ut.get("total_tokens"):
            print(f"tokens: {ut.get('prompt_tokens', 0)} in / {ut.get('completion_tokens', 0)} out"
                  f" · 合计 {ut.get('total_tokens', 0)}")
    sys.exit(0 if out["status"] == "done" else 1)


def cmd_resume(args) -> None:
    answer = args.answer
    if not answer and sys.stdin.isatty():
        answer = input("你的回答: ").strip()
    if not answer:
        _fail("请用 --answer 提供回答")
    h = _harness(args)
    try:
        out = asyncio.run(h.resume(args.run_id, answer,
                                   confirm_fn=_terminal_confirm() if sys.stdin.isatty() else None))
    finally:
        h.close()
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    else:
        _print_run(out)
    sys.exit(0 if out["status"] == "done" else 1)


# ── ctl 控制契约(借 freehand-rs ctl): 单 JSON stdout + 稳定退出码 ──
def _ctl_queue(args):
    from .control import ControlQueue
    data_dir = getattr(args, "data_dir", None)
    if not data_dir:
        data_dir = _cfg(args).resolved_data_dir()
    return ControlQueue(data_dir)


def _ctl_print(obj, code: int) -> None:
    # ensure_ascii: ctl JSON 契约须在 Windows cp1252 管道下也可被父进程解码
    print(json.dumps(obj, ensure_ascii=True, default=str))
    sys.exit(code)


def cmd_ctl(args) -> None:
    """ctl submit/status/list/cancel/wait/events: 供其他 Agent/脚本可靠驱动。
    stdout 恒为单个 JSON; 退出码 0完成 1失败 2用法/不存在 3取消/中断 4等待超时。"""
    from .control import (EXIT_OK, EXIT_USAGE, EXIT_WAIT_TIMEOUT,
                          ControlError, exit_code_for)
    try:
        q = _ctl_queue(args)
        action = args.ctl_cmd
        if action == "submit":
            cfg = _cfg(args)
            task = q.submit(
                args.goal, acceptance=_load_acceptance(args),
                workspace=getattr(args, "workspace", None) or cfg.workspace_root,
                timeout_s=args.timeout or cfg.run_timeout_s,
                learn=args.learn,
                config_path=getattr(args, "config", None) or "")
            _ctl_print(q.public(task), EXIT_OK)
        elif action == "status":
            task = q.get(args.task_id)
            _ctl_print(q.public(task, with_result=True,
                                with_events=args.events),
                       exit_code_for(task["status"])
                       if task["status"] in ("done", "failed", "cancelled",
                                             "interrupted", "waiting_user")
                       else EXIT_OK)
        elif action == "list":
            _ctl_print({"tasks": [q.public(t) for t in q.list(args.limit)]},
                       EXIT_OK)
        elif action == "stats":
            from .harness.task_ledger import summarize
            _ctl_print(summarize(q.data_dir), EXIT_OK)
        elif action == "cancel":
            task = q.cancel(args.task_id)
            _ctl_print(q.public(task), exit_code_for(task["status"]))
        elif action == "events":
            task = q.get(args.task_id)
            if getattr(args, "follow", False):
                out = q.follow(args.task_id,
                               after_seq=args.after_seq,
                               timeout_s=args.timeout)
                _ctl_print({"id": task["id"], "status": task["status"],
                            **out}, EXIT_OK)
            _ctl_print({"id": task["id"], "status": task["status"],
                        "events": q.events(args.task_id, limit=args.limit)},
                       EXIT_OK)
        elif action == "wait":
            deadline = time.monotonic() + max(1, args.timeout)
            while True:
                task = q.get(args.task_id)
                if task["status"] in ("done", "failed", "cancelled",
                                      "interrupted", "waiting_user"):
                    _ctl_print(q.public(task, with_result=True),
                               exit_code_for(task["status"]))
                if time.monotonic() >= deadline:
                    _ctl_print({**q.public(task), "wait_timeout": True},
                               EXIT_WAIT_TIMEOUT)
                time.sleep(0.2)
        elif action == "_worker":
            _ctl_worker(args, q)
        else:
            _ctl_print({"error": f"未知 ctl 动作: {action}"}, EXIT_USAGE)
    except ControlError as e:
        _ctl_print({"error": str(e)}, e.exit_code)


def cmd_ctlplane(args) -> None:
    """ctlplane v0.2 适配: serve 起 loopback daemon; 其余为客户端命令。
    stdout 恒单个 JSON; 退出码按 spec §11(0 成功 1 任务失败/取消/超时
    2 daemon 不可达 3 wait 超时 4 用法/未知任务), 与旧 ctl 退出码并存。"""
    from .ctlplane import (CP_EXIT_OK, CP_EXIT_UNREACHABLE, CP_EXIT_USAGE,
                           CP_EXIT_WAIT_TIMEOUT, CtlplaneServer, client_call,
                           ctlplane_exit_code)
    cfg = _cfg(args)
    data_dir = getattr(args, "data_dir", None) or cfg.resolved_data_dir()
    if args.ctlplane_cmd == "serve":
        server = CtlplaneServer(
            data_dir, workspace=getattr(args, "workspace", None)
            or cfg.workspace_root,
            config_path=getattr(args, "config", None) or "",
            port=args.port,
            max_concurrency=getattr(args, "max_concurrency", 3))
        print(json.dumps({"port": server.port,
                          "discovery": str(server.discovery_path),
                          "protocol_version": "0.2",
                          "max_concurrency":
                              server.adapter.max_concurrency},
                         ensure_ascii=True),
              flush=True)
        print("ctlplane daemon 已启动(仅 127.0.0.1), Ctrl+C 停止",
              file=sys.stderr, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            server.shutdown()
        return
    disc_path = Path(data_dir) / "ctlplane-daemon.json"
    try:
        discovery = json.loads(disc_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _ctl_print({"error": "ctlplane daemon 不可达(无 discovery 文档)",
                    "code": "E_UNAVAILABLE"}, CP_EXIT_UNREACHABLE)
    scope = getattr(args, "scope", None) or "admin"
    try:
        if args.ctlplane_cmd == "heartbeat":
            code, obj = client_call(discovery, "GET", "/api/heartbeat",
                                    scope=scope)
            _ctl_print(obj, CP_EXIT_OK if code == 200 else CP_EXIT_USAGE)
        elif args.ctlplane_cmd == "submit":
            body = {"prompt": args.goal}
            if args.timeout:
                body["max_seconds"] = args.timeout
            if args.idempotency_key:
                body["idempotency_key"] = args.idempotency_key
            code, obj = client_call(discovery, "POST", "/api/task", body,
                                    scope=scope)
            if code != 200:
                _ctl_print(obj, CP_EXIT_USAGE)
            if not args.wait:
                _ctl_print(obj, CP_EXIT_OK)
            print(json.dumps(obj, ensure_ascii=True), file=sys.stderr)
            task_id = obj["task_id"]
            deadline = time.monotonic() + max(1, args.wait_timeout)
            while True:
                _, st = client_call(discovery, "GET",
                                    f"/api/task/{task_id}", scope=scope)
                if st.get("terminal"):
                    _ctl_print(st, ctlplane_exit_code(st["state"]))
                if time.monotonic() >= deadline:
                    _ctl_print({**st, "wait_timeout": True},
                               CP_EXIT_WAIT_TIMEOUT)
                time.sleep(0.3)
        elif args.ctlplane_cmd in ("status", "cancel", "events"):
            method = "DELETE" if args.ctlplane_cmd == "cancel" else "GET"
            path = (f"/api/events/{args.task_id}?since=0"
                    if args.ctlplane_cmd == "events"
                    else f"/api/task/{args.task_id}")
            code, obj = client_call(discovery, method, path, scope=scope)
            if code == 404:
                _ctl_print(obj, CP_EXIT_USAGE)
            _ctl_print(obj, ctlplane_exit_code(obj.get("state", ""))
                       if obj.get("terminal") else CP_EXIT_OK)
        elif args.ctlplane_cmd == "wait":
            deadline = time.monotonic() + max(1, args.timeout)
            while True:
                code, st = client_call(discovery, "GET",
                                       f"/api/task/{args.task_id}",
                                       scope=scope)
                if code == 404:
                    _ctl_print(st, CP_EXIT_USAGE)
                if st.get("terminal"):
                    _ctl_print(st, ctlplane_exit_code(st["state"]))
                if time.monotonic() >= deadline:
                    _ctl_print({**st, "wait_timeout": True},
                               CP_EXIT_WAIT_TIMEOUT)
                time.sleep(0.3)
    except (urllib.error.URLError, OSError):
        _ctl_print({"error": "ctlplane daemon 不可达",
                    "code": "E_UNAVAILABLE"}, CP_EXIT_UNREACHABLE)


def _ctl_worker(args, q) -> None:
    """ctl worker 子进程: 跑一个队列任务, 事件落 JSONL, 终态写 result。
    墙钟预算强制; 取消标志协作退出(杀进程树由 cancel 侧负责)。"""
    from .core.events import JsonlEventSink
    task = q.get(args.task_id, reconcile=False)
    if task["status"] == "cancelled":
        return
    if q._update_if(args.task_id, ("queued", "running"),
                    status="running", pid=os.getpid()) is None:
        return                      # 已被取消/终结, 不复活
    cfg_args = argparse.Namespace(
        config=task.get("config_path") or None,
        workspace=task.get("workspace") or None, lang=None, yolo=False)
    h = _harness(cfg_args)
    sink = JsonlEventSink(q.task_dir(args.task_id) / "events.jsonl")
    run_id_holder: dict = {}

    def on_started(rid):
        run_id_holder["run_id"] = rid
        sink.run_id = rid
        q._update_if(args.task_id, ("queued", "running"), run_id=rid)

    async def _run():
        return await asyncio.wait_for(
            h.execute(task["goal"], task.get("acceptance") or {},
                      workspace=task.get("workspace") or None,
                      learn=task.get("learn"), event_sink=sink,
                      on_run_started=on_started,
                      external_cancel_check=lambda: q.cancel_requested(
                          args.task_id)),
            timeout=max(10, int(task.get("timeout_s") or 900)))

    try:
        out = asyncio.run(_run())
        status = {"done": "done", "waiting_user": "waiting_user",
                  "cancelled": "cancelled"}.get(out.get("status"), "failed")
        q.finish(args.task_id, status, out)
    except (asyncio.TimeoutError, TimeoutError):
        q.finish(args.task_id, "failed",
                 {"status": "error", "error_code": "CTL_TIMEOUT",
                  "reply": f"任务超过墙钟预算 {task.get('timeout_s')} 秒, 已停下。",
                  "run_id": run_id_holder.get("run_id", "")})
    except Exception as e:  # worker 终态必须落盘, 不能留 running 僵尸
        q.finish(args.task_id, "failed",
                 {"status": "error",
                  "error_code": getattr(e, "code", "CTL_WORKER_ERROR"),
                  "reply": getattr(e, "message_safe", str(e))[:500],
                  "run_id": run_id_holder.get("run_id", "")})
    finally:
        h.close()


# ── 提案 / 记忆 ──
def cmd_proposals(args) -> None:
    """默认展示最近的学习候选及其自动决定(合同模式下没有待审队列);
    --all 展示全部。review 模式的待审候选同样在这里看。"""
    h = _harness(args)
    try:
        closed = h.expiry.sweep_expired_proposals()
        if closed:
            print(f"已关闭 {len(closed)} 条超期未审理的提案(review 模式遗留)")
        items = h.proposals.list()
        if not args.all:
            items = items[:20]
        if getattr(args, "json", False):
            print(json.dumps(items, ensure_ascii=False, indent=2, default=str))
            return
        lang = _lang(args)
        if not items:
            print(t("proposals_empty", lang))
            return
        for p in items:
            payload = p["payload"]
            validation = p["validation"] or {}
            contract = validation.get("contract") or {}
            conflicts = validation.get("conflicts") or []
            print(f"{p['id']}  [{p['status']}] {p['proposal_type']}  证据 {payload.get('evidence_level', 'E1')}")
            print(f"  {t('title', lang)}: {payload.get('title', '')}")
            print(f"  {t('content', lang)}: {str(payload.get('content', ''))[:300]}")
            print(f"  {t('scope', lang)}: {json.dumps(payload.get('scope', {}), ensure_ascii=False)}")
            print(f"  证据引用: {', '.join(p['source_refs'][:6]) or '(无)'}"
                  f" · 来源运行: {payload.get('run_id', '')}")
            if contract:
                print(f"  {t('contract_decision', lang)}: {contract.get('action', '')} "
                      f"{t('reason_codes', lang)} {','.join(contract.get('reason_codes') or [])}"
                      + (f" — {contract.get('detail', '')}" if contract.get("detail") else ""))
            if payload.get("counterexamples"):
                print(f"  反例: {payload['counterexamples']}")
            if conflicts:
                print(f"  ! 与已有记忆存在潜在冲突: {', '.join(conflicts)}")
            if validation.get("problems"):
                print(f"  校验问题: {validation['problems']}")
            print()
    finally:
        h.close()


def _gov(args, action: str, *extra):
    h = _harness(args)
    try:
        return getattr(h.governance, action)(*extra)
    finally:
        h.close()


def cmd_approve(args) -> None:
    try:
        out = _gov(args, "approve", args.id, "user", args.note or "")
    except errors.HarnessError as e:
        _fail(e.message_safe)
    print((f"{OK} 之前已批准过(幂等, 未重复发布): {out['memory_item_id']}" if out.get("idempotent")
           else f"{OK} 已批准并发布为 active 记忆: {out['memory_item_id']}\n"
                f"  下次运行相关任务时, 它会被检索并注入(作为参考, 不是指令)。"))


def cmd_reject(args) -> None:
    try:
        _gov(args, "reject", args.id, args.reason or "")
    except errors.HarnessError as e:
        _fail(e.message_safe)
    print(f"{OK} 已拒绝 {args.id}")


def cmd_revoke(args) -> None:
    try:
        out = _gov(args, "revoke_proposal", args.id, args.reason or "")
    except errors.HarnessError as e:
        _fail(e.message_safe)
    print(f"{OK} 已撤销批准, 记忆 {out['memory_item_id']} 停止注入(历史版本保留)")


def cmd_memory(args) -> None:
    h = _harness(args)
    try:
        if getattr(args, "timeline", None):
            timeline = h.memory.timeline(args.timeline)
            if timeline is None:
                _fail(f"记忆不存在: {args.timeline}")
            print(json.dumps(timeline, ensure_ascii=False, indent=2,
                             default=str))
            return
        h.expiry.expire_memory()
        items = h.memory.list_items(status=args.status)
        if getattr(args, "json", False):
            print(json.dumps(items, ensure_ascii=False, indent=2, default=str))
            return
        lang = _lang(args)
        if not items:
            print(t("memory_empty", lang) + ("" if args.status else t("memory_empty_hint", lang)))
            return
        for m in items:
            level = m["content"].get("evidence_level", "?")
            print(f"{m['id']}  [{m['status']}] {m['item_type']}  证据 {level}")
            print(f"  {m['title']}")
            print(f"  注入 {m['usage_count']} 次 · 注入后验收通过 {m['verified_outcomes']} 次 · "
                  f"独立支持运行 {len(m['support_runs'])} 个")
            if m.get("valid_from") or m.get("valid_until"):
                print(f"  生效 {str(m.get('valid_from') or '')[:19]}"
                      f" · 失效 {str(m.get('valid_until') or '长期有效')[:19]}")
            if m.get("superseded_by"):
                print(f"  已被 {m['superseded_by']} 取代")
            skill = (m.get("content") or {}).get("skill") or {}
            if skill.get("steps"):
                from .learning.skill_evolution import retention
                strength = m.get("strength") or {}
                print(f"  技能 v{skill.get('version', 1)}"
                      f" · {skill.get('layer', '')}"
                      + (f" · 强度保留率 {retention(strength)}"
                         if strength else ""))
            if m.get("expires_at"):
                print(f"  试用观察期至 {m['expires_at']}")
            print()
    finally:
        h.close()


def cmd_rollback(args) -> None:
    try:
        out = _gov(args, "rollback_memory", args.id, args.reason or "")
    except errors.HarnessError as e:
        _fail(e.message_safe)
    print(f"{OK} 已回滚 {args.id} (新版本 v{out['new_version']}, 旧版本保留, 停止注入)")


def cmd_retire(args) -> None:
    try:
        _gov(args, "retire_memory", args.id)
    except errors.HarnessError as e:
        _fail(e.message_safe)
    print(f"{OK} 已退役 {args.id} (停止注入, 内容保留)")


def cmd_forget(args) -> None:
    """主动遗忘: 显式失效一条记忆(可审计, restore 可恢复); --stale 清扫衰减记忆。"""
    h = _harness(args)
    try:
        if getattr(args, "stale", False):
            actions = h.governance.sweep_stale()
            print(json.dumps(actions, ensure_ascii=False, indent=2))
            return
        if not args.id:
            _fail("需要记忆 id, 或用 --stale 清扫")
        out = h.governance.forget_memory(args.id, args.reason or "")
        print(f"{OK} 已失效 {args.id} (原状态 {out['previous_status']}, "
              f"停止注入, 可用 restore 恢复)")
    except errors.HarnessError as e:
        _fail(e.message_safe)
    finally:
        h.close()


def cmd_restore_memory(args) -> None:
    try:
        out = _gov(args, "restore_memory", args.id)
    except errors.HarnessError as e:
        _fail(e.message_safe)
    print(f"{OK} 已恢复 {args.id} -> {out['status']}")


def cmd_abstract(args) -> None:
    """合并抽象: 聚类具体记忆归纳通用规则候选, 经合同准入; --supersede 取代成员。"""
    from .learning.abstraction import abstract_candidates
    from .learning.proposals import ProposalService
    h = _harness(args)
    try:
        groups = abstract_candidates(h.memory.list_items(),
                                     supersede=args.supersede)
        results = []
        for group in groups:
            cand = group["candidate"]
            svc = ProposalService(
                h.proposals, h.memory,
                valid_refs=set(cand["evidence_refs"]),
                registered_tools=[], governance=h.governance)
            out, = svc.submit(
                {"observations": [], "proposals": [cand]}, "abstraction",
                context={"passed": True, "outcome": "verified_success",
                         "task_type": (cand["scope"].get("task_types")
                                       or [""])[0],
                         "namespace": cand["scope"].get("namespace",
                                                       "default")})
            entry = {"title": cand["title"], "status": out["status"],
                     "member_ids": group["member_ids"],
                     "relations": group["relations"]}
            if args.supersede and out["status"] == "monitored":
                for rel in group["relations"]:
                    if rel["relation"] == "supersedes":
                        h.memory.mark_superseded(rel["target_id"], out["memory_item_id"])
                        h.approvals.create(
                            "memory", rel["target_id"], "superseded",
                            "contract",
                            scope={"reason": "被归纳通用规则取代",
                                   "reason_code":
                                       "CONTRACT_ABSTRACTION_SUPERSEDES",
                                   "by_proposal": out["id"]})
            results.append(entry)
        print(json.dumps(results, ensure_ascii=False, indent=2))
    finally:
        h.close()


def cmd_promote(args) -> None:
    if getattr(args, "suggest", False):
        h = _harness(args)
        try:
            cands = [m for m in (h.memory.list_items(status="active") or [])
                     if m.get("evidence_level") == "E1"
                     and (m.get("verified_outcomes") or 0) >= 3]
            if not cands:
                print("(暂无可晋级的记忆: 需要 active E1 且 verified_outcomes >= 3)")
            for m in cands:
                print(f"{m['id']}  验证 {m['verified_outcomes']} 次 · {m.get('title', '')[:60]}")
                print(f"  -> learning-harness promote {m['id']} --to E2")
        finally:
            h.close()
        return
    evidence = {"experiment_id": args.experiment} if args.experiment else {}
    try:
        out = _gov(args, "promote_evidence", args.id, args.to, evidence)
    except errors.HarnessError as e:
        _fail(e.message_safe)
    print(f"{OK} {args.id} 证据等级提升为 {out['evidence_level']} (版本 v{out['new_version']})")


# ── 技能闭环(E3): 批准的 skill 型记忆 → 技能文件(可被 --skills 注入) ──
def cmd_skills_sync(args) -> None:
    """把可注入的 skill 型记忆(试用或正式)导出为技能文件, 可被 --skills 注入。"""
    h = _harness(args)
    try:
        items = (h.memory.list_items(status="active", item_type="skill")
                 + h.memory.list_items(status="monitored", item_type="skill"))
        made = 0
        os.makedirs(args.dir, exist_ok=True)
        for m in items:
            body = (m.get("content") or {}).get("content") or ""
            skill = (m.get("content") or {}).get("skill") or {}
            if skill:
                steps = "\n".join(
                    f"{i}. {st.get('tool', '')} {json.dumps(st.get('args', {}), ensure_ascii=False)}"
                    for i, st in enumerate(skill.get("steps", []), 1))
                body = f"# {m['title']}\n\n{body}\n\n## 步骤\n{steps}\n"
            if not body.strip():
                continue
            fn = os.path.join(args.dir, f"skill-{m['id']}.md")
            with open(fn, "w", encoding="utf-8", newline="\n") as f:
                f.write(body if body.endswith("\n") else body + "\n")
            made += 1
        print(f"skills sync: {made} 个技能文件已写入 {args.dir}")
    finally:
        h.close()


# ── 运行记录 ──
def cmd_tune(args) -> None:
    """合同自调参(M5): 默认只建议; --apply 受限应用并审计; --rollback 恢复。"""
    from .governance.tuning import BOUNDS, propose_tuning
    from .memory.advanced import health_metrics
    cfg = _cfg(args)
    current = {k: getattr(cfg, k) for k in BOUNDS}
    h = _harness(args)
    try:
        if args.rollback:
            history = [a for a in h.approvals.all_for("contract")
                       if a["decision"] == "tuned"]
            if not history:
                _fail("没有可回滚的调参记录")
            previous = (history[-1].get("scope") or {}).get("previous") or {}
            for k, v in previous.items():
                if k in BOUNDS:
                    setattr(cfg, k, int(v))
            cfg.save(getattr(cfg, "_source_path", None))
            h.approvals.create("contract", "contract", "tune_rollback",
                               "contract",
                               scope={"reason_code": "CONTRACT_TUNE_ROLLBACK",
                                      "restored": previous})
            print(json.dumps({"rolled_back_to": previous},
                             ensure_ascii=False, indent=2))
            return
        approvals = []
        for p in h.proposals.list():
            approvals.extend(h.approvals.all_for(p["id"]))
        for m in h.memory.list_items():
            approvals.extend(h.approvals.all_for(m["id"]))
        health = health_metrics(h.proposals.list(), h.memory.list_items(),
                                approvals)
        proposal = propose_tuning(health, current)
        if args.apply and proposal["changes"]:
            for k, v in proposal["proposed"].items():
                setattr(cfg, k, int(v))
            cfg.save(getattr(cfg, "_source_path", None))
            h.approvals.create(
                "contract", "contract", "tuned", "contract",
                scope={"reason_code": "CONTRACT_TUNED",
                       "changes": proposal["changes"],
                       "previous": proposal["current"],
                       "rationale": proposal["rationale"]})
            proposal["applied"] = True
        print(json.dumps(proposal, ensure_ascii=False, indent=2))
    finally:
        h.close()


def cmd_meta(args) -> None:
    """元策略(ALMA 融合): 优化学习方式 —— 归因→候选→配对对照→胜出才生效。

    status 看现行策略与档案; propose 只提候选不生效; run 跑完整闭环
    (--model 让配置的模型做一次元反思建议, 仍限幅+对照把关);
    archive 看设计档案; rollback 回到上一次采纳前的策略。"""
    from .learning.meta_strategy import (MetaArchive, archive_path,
                                         collect_signals, propose_candidate,
                                         run_meta_cycle, strategy_from_config,
                                         apply_strategy_to_config)
    from .memory.advanced import health_metrics
    cfg = _cfg(args)
    h = _harness(args)
    try:
        archive = MetaArchive(archive_path(h.data_dir))
        current = strategy_from_config(cfg)
        if args.meta_cmd == "status":
            print(json.dumps({"strategy": current,
                              "evolution": archive.evolution()},
                             ensure_ascii=False, indent=2))
            return
        if args.meta_cmd == "archive":
            print(json.dumps(archive.list(), ensure_ascii=False, indent=2))
            return
        if args.meta_cmd == "rollback":
            adopted = archive.last_adopted()
            if not adopted:
                _fail("没有可回滚的策略采纳记录")
            previous = adopted.get("previous_params") or {}
            eff = apply_strategy_to_config(cfg, previous)
            cfg.save(getattr(cfg, "_source_path", None))
            archive.add({"params": eff, "changes": {"rollback": True},
                         "rationale": ["手动回滚到上一次采纳前策略"],
                         "parent_id": adopted["id"]},
                        None, {"action": "rollback",
                               "reason_code": "META_ROLLBACK_REGRESSION"},
                        current)
            print(json.dumps({"rolled_back_to": eff},
                             ensure_ascii=False, indent=2))
            return
        approvals = []
        for p in h.proposals.list():
            approvals.extend(h.approvals.all_for(p["id"]))
        for m in h.memory.list_items():
            approvals.extend(h.approvals.all_for(m["id"]))
        health = health_metrics(h.proposals.list(), h.memory.list_items(),
                                approvals)
        suggestion = None
        if getattr(args, "model", False):
            suggestion = asyncio.run(_meta_model_suggestion(cfg, health, current))
        if args.meta_cmd == "propose":
            signals = collect_signals(health, None, h.memory.list_items())
            cand = propose_candidate(current, signals,
                                     model_suggestion=suggestion)
            print(json.dumps({"current": current, "candidate": cand},
                             ensure_ascii=False, indent=2))
            return
        result = run_meta_cycle(
            cfg, h.memory.list_items(), health=health,
            model_suggestion=suggestion, archive=archive,
            save_config=lambda c: c.save(getattr(c, "_source_path", None)))
        ev = result["evaluation"] or {}
        print(json.dumps({
            "decision": result["decision"], "changes": result["candidate"]["changes"],
            "rationale": result["candidate"]["rationale"],
            "evaluation": {k: ev.get(k) for k in
                           ("tasks", "current_hits", "candidate_hits",
                            "wins", "losses", "ties", "cost_ratio", "verdict")},
            "effective": result["effective"]}, ensure_ascii=False, indent=2))
    finally:
        h.close()


async def _meta_model_suggestion(cfg, health: dict, current: dict):
    """可选模型元反思: 一次调用, 输出只解析已知参数并限幅; 失败返回 None。"""
    from .learning.meta_strategy import META_PROMPT, parse_model_suggestion
    p = cfg.reflector()
    if p is None or not p.resolved_api_key:
        return None
    payload = {"current_strategy": current,
               "health": {k: health.get(k) for k in
                          ("proposals_total", "admission_rate", "promotions",
                           "rollbacks", "injection_verified_rate")}}
    try:
        out = await ChatProvider(p).chat(
            [{"role": "user", "content": META_PROMPT + json.dumps(
                payload, ensure_ascii=False)}])
        return parse_model_suggestion(out.get("content") or "")
    except Exception:
        return None



def _prompt_signals(h) -> dict:
    """由确定性验收记录归一提示进化信号(失败越多越该补指导)。"""
    from .learning.context_evolution import signals_from_outcomes
    rows = []
    for r in h.db.query(
            "SELECT result_json FROM evaluations "
            "WHERE evaluator_type='deterministic' ORDER BY rowid DESC "
            "LIMIT 100"):
        try:
            rows.append({"passed": json.loads(r[0] or "{}").get("passed")})
        except ValueError:
            continue
    return signals_from_outcomes(rows)


def _prompt_runner(h):
    """配对对照执行器: 同一任务在隔离工作区真实跑一遍(关记忆/关学习,
    只比提示模板本身); 结果交确定性验收判定。"""
    import uuid as _uuid

    def runner(guidance, task):
        ws = os.path.join(h.data_dir, "prompt-eval",
                          _uuid.uuid4().hex[:12])
        os.makedirs(ws, exist_ok=True)
        out = asyncio.run(h.execute(
            str(task.get("goal") or ""), task.get("acceptance") or {},
            task.get("task_type"), use_memory=False, learn=False,
            workspace=ws, prompt_guidance=guidance, use_graph=False))
        return {**out, "_workspace": ws}
    return runner


def _load_tasks_file(path):
    with open(path, encoding="utf-8-sig") as fh:
        data = json.load(fh)
    tasks = data.get("tasks") if isinstance(data, dict) else data
    if not isinstance(tasks, list) or not tasks:
        _fail("任务集文件需要是 [{goal, acceptance}, ...] 列表")
    return tasks


async def _prompt_model_suggestion(cfg, signals):
    from .learning.context_evolution import (PROMPT_MODEL_PROMPT,
                                             parse_model_suggestion)
    p = cfg.reflector()
    if p is None or not p.resolved_api_key:
        return None
    try:
        out = await ChatProvider(p).chat(
            [{"role": "user", "content": PROMPT_MODEL_PROMPT + json.dumps(
                signals, ensure_ascii=False)}])
        return parse_model_suggestion(out.get("content") or "")
    except Exception:
        return None


def cmd_prompt(args) -> None:
    """提示模板进化(C): 现版与候选同题对照, 胜出才换, 变差自动退回。

    status 看生效版与演进; propose 只提候选不生效; run 跑完整闭环
    (--tasks 任务集 JSON 做配对对照, --candidate-file 指定候选指导,
    --model 让模型反思提指导); archive 看版本档案; rollback 退回上一版;
    recheck 用任务集复测现版, 回归自动回滚。"""
    from .learning.context_evolution import (PromptArchive, archive_path,
                                             check_regression,
                                             propose_candidate,
                                             run_prompt_cycle,
                                             validate_guidance)
    cfg = _cfg(args)
    h = _harness(args)
    try:
        archive = PromptArchive(archive_path(h.data_dir))
        action = args.prompt_cmd
        if action == "status":
            active = archive.active()
            print(json.dumps({
                "active_version": active.get("version"),
                "guidance": archive.active_guidance(),
                "evolution": archive.evolution()},
                ensure_ascii=False, indent=2))
            return
        if action == "archive":
            print(json.dumps(archive.versions(), ensure_ascii=False,
                             indent=2))
            return
        if action == "rollback":
            try:
                entry = archive.rollback()
            except ValueError as e:
                _fail(str(e))
            print(json.dumps({"rolled_back_to_version": entry["version"],
                              "guidance": archive.active_guidance()},
                             ensure_ascii=False, indent=2))
            return
        tasks = _load_tasks_file(args.tasks) if args.tasks else None
        if action == "recheck":
            if not tasks:
                _fail("recheck 需要 --tasks 任务集文件做配对复测")
            result = check_regression(archive, tasks, _prompt_runner(h))
            print(json.dumps(result, ensure_ascii=False, indent=2,
                             default=str))
            return
        candidate = None
        if args.candidate_file:
            with open(args.candidate_file, encoding="utf-8-sig") as fh:
                candidate = fh.read()
        signals = _prompt_signals(h)
        suggestion = None
        if getattr(args, "model", False) and candidate is None:
            suggestion = asyncio.run(_prompt_model_suggestion(cfg, signals))
        if action == "propose":
            if candidate is not None:
                check = validate_guidance(candidate)
                print(json.dumps({"candidate_guidance": check["guidance"],
                                  "validation": check},
                                 ensure_ascii=False, indent=2))
            else:
                cand = propose_candidate(archive.active_guidance(), signals,
                                         model_suggestion=suggestion)
                print(json.dumps({"signals": signals, "candidate": cand},
                                 ensure_ascii=False, indent=2))
            return
        result = run_prompt_cycle(
            archive, candidate_guidance=candidate, signals=signals,
            model_suggestion=suggestion, tasks=tasks,
            runner=_prompt_runner(h) if tasks else None, source="cli")
        ev = result["evaluation"] or {}
        print(json.dumps({
            "decision": result["decision"],
            "rationale": result["rationale"],
            "evaluation": {k: ev.get(k) for k in
                           ("tasks", "current_passed", "candidate_passed",
                            "wins", "losses", "ties", "verdict")},
            "active_version": archive.active().get("version"),
            "guidance": archive.active_guidance()},
            ensure_ascii=False, indent=2))
    finally:
        h.close()


async def _graph_model_suggestion(cfg, graph):
    from .learning.experience_graph import (GRAPH_MODEL_PROMPT,
                                            parse_model_candidates)
    p = cfg.reflector()
    if p is None or not p.resolved_api_key:
        return None
    nodes = [{"id": n["id"], "kind": n["kind"], "title": n["title"],
              "summary": n["summary"][:200], "outcome": n["outcome"]}
             for n in graph.nodes()[:60]]
    try:
        out = await ChatProvider(p).chat(
            [{"role": "user", "content": GRAPH_MODEL_PROMPT + json.dumps(
                nodes, ensure_ascii=False)}])
        return parse_model_candidates(out.get("content") or "")
    except Exception:
        return None


def cmd_graph(args) -> None:
    """经验图(D): 任务/经验/技能的关系图, 跨任务提取可迁移经验。

    show 看图概览与最近关系; extract 提取跨任务经验(证据达标经合同
    准入, --preview 只看不发布, --model 让模型归纳); search 按目标
    做一跳/两跳关系扩展检索(--goal 必填, --hops 1|2)。"""
    from .learning.experience_graph import ExperienceGraph
    from .sdk import LearningHarness
    cfg = _cfg(args)
    h = _harness(args)
    try:
        graph = ExperienceGraph(
            h.db, namespace=getattr(cfg, "memory_namespace", "default"))
        graph.sync_from_db()
        if args.graph_cmd == "show":
            print(json.dumps(graph.report(), ensure_ascii=False, indent=2))
            return
        if args.graph_cmd == "search":
            if not args.goal:
                _fail("search 需要 --goal 目标文本")
            print(json.dumps(graph.search(args.goal, hops=args.hops),
                             ensure_ascii=False, indent=2))
            return
        suggestion = None
        if getattr(args, "model", False):
            suggestion = asyncio.run(_graph_model_suggestion(cfg, graph))
        sdk = LearningHarness(
            data_dir=h.data_dir,
            namespace=getattr(cfg, "memory_namespace", "default"))
        try:
            results = sdk.graph_extract(
                model_suggestion=suggestion,
                publish=not getattr(args, "preview", False))
        finally:
            sdk.close()
        print(json.dumps(results, ensure_ascii=False, indent=2, default=str))
    finally:
        h.close()


async def _evolve_model_suggestion(cfg, health, current):
    """可选模型自改建议: 只解析已知参数与指导条目, 代码建议只记录。"""
    from .learning.archive_evolution import (EVOLUTION_MODEL_PROMPT,
                                             parse_model_suggestion)
    p = cfg.reflector()
    if p is None or not p.resolved_api_key:
        return None
    payload = {"current_genome": current,
               "health": {k: health.get(k) for k in
                          ("proposals_total", "admission_rate", "promotions",
                           "rollbacks", "injection_verified_rate")}}
    try:
        out = await ChatProvider(p).chat(
            [{"role": "user", "content": EVOLUTION_MODEL_PROMPT + json.dumps(
                payload, ensure_ascii=False)}])
        return parse_model_suggestion(out.get("content") or "")
    except Exception:
        return None


def cmd_evolve(args) -> None:
    """受控自改(E): 策略+提示统一档案进化, 配对对照胜出才采纳。

    status 看现行基因组与家谱; propose 只生成变异候选不生效;
    run 跑完整闭环(--tasks 给提示对照任务集, --model 让模型提
    建议, --variants 变异个数, --seed 采样种子); archive 看统一
    档案; lineage 看家谱; rollback 退回上一代生效基因组。
    永不执行模型生成的代码, 只调参数与指导段。"""
    from .learning.archive_evolution import (EvolutionArchive, archive_path,
                                             current_genome, mutate,
                                             rollback_evolution,
                                             run_evolution_cycle)
    from .learning.context_evolution import PromptArchive
    from .learning.context_evolution import archive_path as prompt_path
    from .learning.meta_strategy import collect_signals
    from .memory.advanced import health_metrics
    cfg = _cfg(args)
    h = _harness(args)
    try:
        archive = EvolutionArchive(archive_path(h.data_dir))
        prompt_archive = PromptArchive(prompt_path(h.data_dir))
        action = args.evolve_cmd
        if action == "status":
            print(json.dumps({
                "genome": current_genome(cfg, prompt_archive),
                "lineage": archive.lineage()},
                ensure_ascii=False, indent=2))
            return
        if action == "archive":
            print(json.dumps(archive.entries(), ensure_ascii=False,
                             indent=2))
            return
        if action == "lineage":
            print(json.dumps(archive.lineage(), ensure_ascii=False,
                             indent=2))
            return
        if action == "rollback":
            try:
                result = rollback_evolution(
                    cfg, archive, prompt_archive=prompt_archive,
                    save_config=lambda c: c.save(
                        getattr(c, "_source_path", None)))
            except ValueError as e:
                _fail(str(e))
            print(json.dumps(result, ensure_ascii=False, indent=2,
                             default=str))
            return
        approvals = []
        for p in h.proposals.list():
            approvals.extend(h.approvals.all_for(p["id"]))
        for m in h.memory.list_items():
            approvals.extend(h.approvals.all_for(m["id"]))
        health = health_metrics(h.proposals.list(), h.memory.list_items(),
                                approvals)
        current = current_genome(cfg, prompt_archive)
        suggestion = None
        if getattr(args, "model", False):
            suggestion = asyncio.run(
                _evolve_model_suggestion(cfg, health, current))
        signals = collect_signals(health, None, h.memory.list_items())
        prompt_signals = _prompt_signals(h)
        if action == "propose":
            pool = mutate(current, signals, prompt_signals,
                          model_suggestion=suggestion,
                          variants=args.variants)
            print(json.dumps({"current": current, "variants": pool},
                             ensure_ascii=False, indent=2))
            return
        tasks = _load_tasks_file(args.tasks) if args.tasks else None
        result = run_evolution_cycle(
            cfg, archive, memories=h.memory.list_items(), health=health,
            prompt_signals=prompt_signals, prompt_tasks=tasks,
            prompt_runner=_prompt_runner(h) if tasks else None,
            model_suggestion=suggestion, prompt_archive=prompt_archive,
            save_config=lambda c: c.save(getattr(c, "_source_path", None)),
            variants=args.variants, seed=args.seed)
        print(json.dumps({
            "decision": result["decision"],
            "parent_id": result["parent_id"],
            "variants": [{
                "kind": (v["variant"] or {}).get("kind"),
                "decision": v["decision"],
                "evaluation": {
                    "verdict": (v["evaluation"] or {}).get("verdict"),
                    "fitness": (v["evaluation"] or {}).get("fitness"),
                    "retrieval": {k: ((v["evaluation"] or {})
                                      .get("retrieval") or {}).get(k)
                                  for k in ("tasks", "current_hits",
                                            "candidate_hits", "verdict")},
                    "prompt": {k: ((v["evaluation"] or {})
                                   .get("prompt") or {}).get(k)
                               for k in ("tasks", "current_passed",
                                         "candidate_passed", "verdict")}},
            } for v in result["variants"]],
            "effective": result["effective"]},
            ensure_ascii=False, indent=2))
    finally:
        h.close()


def _sdk_for(args, cfg, h):
    from .sdk import LearningHarness
    return LearningHarness(
        data_dir=h.data_dir,
        namespace=getattr(cfg, "memory_namespace", "default"),
        embedding_mode=getattr(cfg, "memory_embedding", "hash"),
        embedding_model=getattr(cfg, "memory_embedding_model", "BAAI/bge-m3"),
        embedding_base_url=getattr(cfg, "memory_embedding_base_url",
                                   "https://api.siliconflow.cn/v1"),
        embedding_timeout_s=getattr(cfg, "memory_embedding_timeout_s", 10.0))


def cmd_dream(args) -> None:
    """空闲记忆巩固(F): status 看上次整理; run 手动跑一轮
    (--preview 只看候选不发布)。候选仍经学习合同准入。"""
    cfg = _cfg(args)
    h = _harness(args)
    try:
        sdk = _sdk_for(args, cfg, h)
        try:
            if args.dream_cmd == "status":
                print(json.dumps({
                    **sdk.dream_status(),
                    "enabled": getattr(cfg, "dreaming_enabled", True),
                    "interval_hours": getattr(
                        cfg, "dreaming_interval_hours", 24.0),
                    "idle_minutes": getattr(
                        cfg, "dreaming_idle_minutes", 30.0),
                    "embedding": sdk.embedding_status()},
                    ensure_ascii=False, indent=2))
                return
            result = sdk.dream(publish=not args.preview, trigger="manual")
            print(json.dumps(result, ensure_ascii=False, indent=2,
                             default=str))
        finally:
            sdk.close()
    finally:
        h.close()


def cmd_import_doc(args) -> None:
    """文档入记忆图(F): md/txt 切分脱敏, 经合同进 E1 试用并建图。
    --preview 只看切分候选, 不发布不建图。"""
    from .sdk import LearningHarnessError
    cfg = _cfg(args)
    h = _harness(args)
    try:
        sdk = _sdk_for(args, cfg, h)
        try:
            result = sdk.import_document_file(
                args.file, publish=not args.preview)
        except LearningHarnessError as e:
            _fail(str(e))
        finally:
            sdk.close()
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    finally:
        h.close()


def cmd_dashboard(args) -> None:
    """学习仪表盘(M6): 学到什么/生效记忆/避免重复失败/token 趋势。"""
    from .evaluation.dashboard import (build_dashboard, render_html,
                                       runs_with_tokens)
    h = _harness(args)
    try:
        approvals = []
        for p in h.proposals.list():
            approvals.extend(h.approvals.all_for(p["id"]))
        for m in h.memory.list_items():
            approvals.extend(h.approvals.all_for(m["id"]))
        dash = build_dashboard(h.proposals.list(), h.memory.list_items(),
                               approvals, runs_with_tokens(h.db))
    finally:
        h.close()
    if args.html:
        with open(args.html, "w", encoding="utf-8", newline="\n") as f:
            f.write(render_html(dash))
        print(f"{OK} 仪表盘已写入 {args.html}")
    else:
        print(json.dumps(dash, ensure_ascii=False, indent=2, default=str))


def cmd_health(args) -> None:
    """学习健康指标(JSON): 准入率/拒绝原因/晋级回滚/效用分布。"""
    import json as _json
    from .memory.advanced import health_metrics
    h = _harness(args)
    try:
        approvals = []
        for p in h.proposals.list():
            approvals.extend(h.approvals.all_for(p["id"]))
        for m in h.memory.list_items():
            approvals.extend(h.approvals.all_for(m["id"]))
        print(_json.dumps(health_metrics(h.proposals.list(),
                                         h.memory.list_items(), approvals),
                          ensure_ascii=False, indent=2))
    finally:
        h.close()


def cmd_runs(args) -> None:
    h = _harness(args)
    try:
        rows = h.runs.list(limit=max(1, min(int(args.limit), 200)), status=args.status)
        if getattr(args, "json", False):
            print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
            return
        if not rows:
            print(t("no_runs", _lang(args)))
        for r in rows:
            print(f"{r['id']}  [{r['status']}]  {str(r['end_reason'] or '')[:70]}  "
                  f"{str(r['started_at'])[:19]}")
    finally:
        h.close()


def cmd_show(args) -> None:
    h = _harness(args)
    try:
        run = h.runs.get(args.run_id)
        if not run:
            _fail(f"运行不存在: {args.run_id}")
        print(f"运行 {run['id']} · 状态 {run['status']} · {run['end_reason']}")
        print("\n时间线:")
        for ev in h.events.timeline(run["id"]):
            payload = {k: v for k, v in ev["payload"].items()
                       if k in ("tool", "decision", "reason", "status", "code", "learning_value",
                                "n_proposals", "pending_review", "outcome", "attempt", "title",
                                "dropped", "injected", "latency_ms")}
            print(f"  [{ev['seq']:>3}] {ev['event_type']} {json.dumps(payload, ensure_ascii=False, default=str)}")
        calls = h.tool_calls.list_for_run(run["id"])
        if calls:
            print("\n工具调用:")
            for c in calls:
                print(f"  {c['call_id']}  {c['tool_name']}  [{c['status']}]")
        for e in h.evaluations.for_run(run["id"]):
            print(f"\n验收 ({e['evaluator_type']}): {json.dumps(e['result'], ensure_ascii=False, default=str)}")
        pending = [p for p in h.proposals.list() if p["payload"].get("run_id") == run["id"]]
        if pending:
            print("\n本次运行提出的学习候选:")
            for p in pending:
                print(f"  {p['id']} [{p['status']}] {p['payload'].get('title', '')}")
    finally:
        h.close()


def cmd_feedback(args) -> None:
    h = _harness(args)
    try:
        if not h.runs.get(args.run_id):
            _fail(f"运行不存在: {args.run_id}")
        h.evaluations.record(args.run_id, "user", {}, {"user_confirmed": args.verdict == "ok"})
        h.events.append(args.run_id, "evaluation.user_feedback", {"verdict": args.verdict})
    finally:
        h.close()
    print(f"{OK} 已记录你的评价: {args.verdict}")


# ── 实验 ──
def _print_experiment(result: dict) -> None:
    report = result["report"]
    print("\n═══ 配对实验结果 ═══")
    for phase, key in (("无记忆(baseline)", "baseline"), ("有记忆(candidate)", "candidate")):
        m = report[key]
        print(f"  {phase}: 通过 {m['verified']}/{m['total']} · 平均 {m['avg_latency_ms']} ms"
              f" · 平均 prompt tokens {m.get('avg_prompt_tokens')}")
    print(f"  样本量: {report['sample_size']}")
    provider_errors = result.get("provider_errors") or {}
    if provider_errors.get("retried_then_ok"):
        print(f"  模型服务瞬时错误后重跑成功: {provider_errors['retried_then_ok']} 次")
    if not result.get("valid", True):
        print(f"  {BAD} 实验无效: 有 {provider_errors.get('unresolved')} 次运行因模型服务错误未能完成, "
              "下面的结论不可用, 请稍后重跑。")
    print(f"  结论: {report['verdict']}")
    if report.get("negative_cases"):
        print(f"  有记忆时未通过的任务: {', '.join(report['negative_cases'])}")
    for act in result.get("contract_disposition") or []:
        print(f"  合同处置: {act['memory_item_id']} → {act['action']} ({act['reason_code']})")
    print(f"  明细: {result['path']}")


def cmd_exam(args) -> None:
    """失败转考题: from-run 一键转 / list 看考题 / gate 改进门禁。"""
    h = _harness(args)
    try:
        store = h.exam_store()
        if args.exam_cmd == "from-run":
            try:
                exam = store.add_failure(h.make_run_bundle(args.run_id))
            except ValueError as e:
                _fail(str(e))
            print(f"{OK} 已转成考题 {exam['task_id']}(来源运行 {args.run_id})")
            print("下一轮改进必须先过这道考题: learning-harness exam gate --results <结果JSON>")
        elif args.exam_cmd == "list":
            exams = store.list_exams()
            if getattr(args, "json", False):
                print(json.dumps(exams, ensure_ascii=False, indent=2))
            elif not exams:
                print("考题库为空。失败运行可用 exam from-run <run_id> 转成考题。")
            else:
                for e in exams:
                    print(f"{e['task_id']}  来源 {e.get('source_run_id')}  {e['goal'][:60]}")
        elif args.exam_cmd == "gate":
            results = json.load(open(args.results, encoding="utf-8"))
            if isinstance(results, list):
                results = {r["task_id"]: bool(r.get("passed")) for r in results}
            verdict = store.gate(results)
            print(json.dumps(verdict, ensure_ascii=False, indent=2))
            if not verdict["passed"]:
                _fail("考题门禁未过: 缺考或未通过的考题必须先解决, 才能继续改进")
            print(f"{OK} 考题门禁通过({verdict['total']} 道全过), 可以继续改进")
    finally:
        h.close()


def cmd_benchmark(args) -> None:
    cfg = _cfg(args)
    dataset = BenchmarkDataset(json.load(open(args.tasks, encoding="utf-8")))
    base_dir = os.path.join(cfg.resolved_data_dir(), "bench", time.strftime("%Y%m%d-%H%M%S"))
    h = Harness(cfg)
    try:
        active = len(h.memory.list_items(status="active")) + len(h.memory.list_items(status="monitored"))
        print(f"基准任务 {len(dataset)} 个 × 每条件 {args.runs} 次 · 记忆库可注入 {active} 条", flush=True)
        if active == 0:
            print(f"  {WARN} 记忆库为空: 有记忆组将注入 0 条, 结论必然是「无法评估」。"
                  "先跑几个带验收的任务, 让学习合同积累试用记忆。")
        result = asyncio.run(run_experiment(h, dataset, args.runs, base_dir, gap_s=args.gap,
                                            max_retries=args.max_retries,
                                            log=lambda line: print(line, flush=True)))   # 重定向到文件时也逐行可见
    except BenchmarkAborted as e:
        _fail(e.message_safe)
    finally:
        h.close()
    _print_experiment(result)


def cmd_longitudinal(args) -> None:
    """纵向学习曲线: baseline 轮 → candidate 多轮(学习开启) → retention 轮,
    输出 sample efficiency / 遗忘率 / 负迁移率(M2)。--input 只分析已有记录。"""
    from .evaluation.longitudinal import (LongitudinalAborted,
                                          compute_longitudinal,
                                          run_longitudinal)
    if args.input:
        record = json.load(open(args.input, encoding="utf-8"))
        print(json.dumps(compute_longitudinal(record), ensure_ascii=False, indent=2))
        return
    if not args.tasks:
        _fail("longitudinal 需要 --tasks 基准任务文件(或 --input 分析已有记录)")
    cfg = _cfg(args)
    dataset = BenchmarkDataset(json.load(open(args.tasks, encoding="utf-8")))
    seed_dataset = (BenchmarkDataset(json.load(open(args.seed_tasks, encoding="utf-8")))
                    if args.seed_tasks else None)
    distractor_dataset = (BenchmarkDataset(
        json.load(open(args.distractor_tasks, encoding="utf-8")))
        if args.distractor_tasks else None)
    base_dir = os.path.join(cfg.resolved_data_dir(), "bench",
                            time.strftime("%Y%m%d-%H%M%S") + "-longitudinal")
    h = Harness(cfg)
    try:
        active = len(h.memory.list_items(status="active")) \
            + len(h.memory.list_items(status="monitored"))
        print(f"纵向学习曲线: {len(dataset)} 任务 × candidate {args.rounds} 轮"
              f" + baseline/retention 各 1 轮 · 记忆库可注入 {active} 条", flush=True)
        result = asyncio.run(run_longitudinal(
            h, dataset, rounds=args.rounds, base_dir=base_dir, gap_s=args.gap,
            max_retries=args.max_retries,
            log=lambda line: print(line, flush=True),
            seed_dataset=seed_dataset, distractor_dataset=distractor_dataset,
            retention=not args.no_retention))
    except LongitudinalAborted as e:
        _fail(e.message_safe)
    finally:
        h.close()
    metrics = result["metrics"]
    print("\n═══ 纵向学习曲线 ═══")
    for c in metrics["curve"]:
        print(f"  [{c['phase']} r{c['round']}] 通过 {c['passed']}/{c['n']}"
              f" ({(c['pass_rate'] or 0):.0%}) · 平均注入 {c['avg_injected']} 条"
              f" · 平均 prompt tokens {c['avg_prompt_tokens']}")
    se = metrics["sample_efficiency"]
    print(f"  sample efficiency: rounds_to_stable={se['rounds_to_stable']}"
          f" rounds_to_half={se['rounds_to_half']} peak={se['peak_pass_rate']}")
    print(f"  遗忘率: {metrics['forgetting']}")
    print(f"  负迁移(末轮): {metrics['negative_transfer_last_round']}")
    for note in metrics["notes"]:
        print(f"  注: {note}")
    if not result.get("valid", True):
        print(f"  {BAD} 实验无效: 有未恢复的模型服务错误, 结论不可用。")
    print(f"  明细: {result['path']}")


# ── 数据管理 / 服务 ──
def cmd_export(args) -> None:
    h = _harness(args)
    try:
        out = h.export(args.run, args.out)
    finally:
        h.close()
    print(f"{OK} 已脱敏导出 {len(out['files'])} 张表 → {out['manifest']}")


def cmd_backup(args) -> None:
    h = _harness(args)
    try:
        info = h.backup()
    finally:
        h.close()
    print(f"{OK} 备份完成: {info['path']} ({info['size']} bytes, sha256 {info['sha256'][:16]}…)")


def cmd_restore(args) -> None:
    h = _harness(args)
    try:
        out = h.restore(args.file)
    except errors.HarnessError as e:
        _fail(f"恢复被拒绝, 原数据库未改动: {e.message_safe}")
    finally:
        h.close()
    print(f"{OK} 已从 {out['restored_from']} 恢复; 恢复前的库另存为 {out['previous_db_saved_as']}")


def cmd_curriculum(args) -> None:
    """从失败模式自动生成带确定性验收的练习课程(JSON)。"""
    from .learning.curriculum import generate_curriculum
    h = _harness(args)
    try:
        runs = [{"status": r["status"], "end_reason": r.get("end_reason", "")}
                for r in h.runs.list(limit=100)]
        out = generate_curriculum(h.proposals.list(), h.memory.list_items(),
                                  runs, max_tasks=args.max_tasks)
    finally:
        h.close()
    text = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"{OK} {t('curriculum_written', _lang(args))}: {args.out} "
              f"({len(out['tasks'])} tasks)")
    else:
        print(text)


def cmd_transfer(args) -> None:
    """中/远迁移: 概念图/跨字段验证/跨域考题变体/反事实/元学习(JSON)。"""
    from .learning.transfer import (build_concept_graph,
                                    counterfactual_tasks,
                                    cross_domain_variants,
                                    cross_field_validation, rule_schema)
    h = _harness(args)
    try:
        items = h.memory.list_items()
        exams = h.exam_store().list_exams()
    finally:
        h.close()
    rule = args.rule or ""
    out = {"concept_graph": build_concept_graph(items),
           "cross_field": cross_field_validation(rule, []) if rule else None,
           "counterfactual": counterfactual_tasks(rule) if rule else [],
           "rule_schema": rule_schema(rule) if rule else None,
           "cross_domain_variants": [v for e in exams
                                     for v in cross_domain_variants(e)]}
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_understand(args) -> None:
    """理解层: 因果(规则/原因/边界)/自考闭环出题/概念重构判定/不确定性探索。"""
    from .learning.understanding import understand_report
    h = _harness(args)
    try:
        items = h.memory.list_items()
    finally:
        h.close()
    print(json.dumps(understand_report(args.rule or "", items),
                     ensure_ascii=False, indent=2))


def cmd_general(args) -> None:
    """通用学习: 五类学习域(代码风格/写作/排查/流程/数据格式)覆盖、
    跨类型迁移任务、长期保留复习计划(JSON)。"""
    from .learning.general import general_report
    h = _harness(args)
    try:
        items = h.memory.list_items()
    finally:
        h.close()
    print(json.dumps(general_report(args.rule or "", items),
                     ensure_ascii=False, indent=2))


def _open_browser(url: str) -> None:
    """自动打开浏览器; 打不开也不崩溃, 用户可手动复制地址。"""
    try:
        import webbrowser
        webbrowser.open(url)
    except Exception:
        pass


def _free_port(start: int) -> int:
    """端口被占自动往后找(0.13.0), 不让用户对着报错发呆。"""
    import socket
    for port in range(start, start + 100):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


# ── 终端聊天 / 会话 / 项目初始化 / MCP 管理(0.19.0 对标 Claude Code) ──
def cmd_chat(args) -> None:
    from .terminal import run_chat
    h = _harness(args)
    h.cfg.stream_terminal = False
    try:
        run_chat(h, session_id=getattr(args, "session", None),
                 continue_latest=getattr(args, "continue_latest", False),
                 confirm_fn=_terminal_confirm() if sys.stdin.isatty() else None)
    finally:
        h.close()


def cmd_sessions(args) -> None:
    h = _harness(args)
    try:
        rows = h.sessions.list(limit=args.limit)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
            return
        if not rows:
            print("还没有对话。learning-harness chat 开一个。")
            return
        for r in rows:
            print(f"{r['id']}  {r.get('updated_at', '')}  "
                  f"{r.get('message_count', 0)} 条  {r.get('title') or '(无标题)'}")
        print("\n接着聊: learning-harness chat --continue  或  chat --session <id>")
    finally:
        h.close()


def cmd_init(args) -> None:
    """项目初始化: 在工作区生成 AGENTS.md 项目约定模板(不覆盖已有)。"""
    cfg = _cfg(args)
    workspace = cfg.resolved_workspace()
    os.makedirs(workspace, exist_ok=True)
    target = os.path.join(workspace, "AGENTS.md")
    if os.path.exists(target) and not args.force:
        print(f"已有 {target}, 不覆盖。--force 可重写模板。")
        return
    template = """# 项目约定(learning-harness 每次任务自动加载)

## 这个项目是什么
(一句话说清项目目标)

## 约定
- (例: 报表负数金额写括号, 日期用 DD-Mon-YYYY)
- (例: 代码函数名用动词+名词, 错误统一返回 Result)

## 检查标准
- (例: 改完要跑测试并贴出结果)
"""
    with open(target, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(template)
    print(f"{OK} 已生成 {target}")
    print("把项目约定写进去, 以后每次任务它都会先读。学到的经验另走学习合同。")


def cmd_mcp(args) -> None:
    """MCP 扩展管理: list/add/remove/test, 配置存 config.json 的 mcp_servers。"""
    cfg = _cfg(args)
    servers = dict(cfg.mcp_servers or {})
    if args.mcp_cmd == "list":
        if not servers:
            print("还没配置 MCP 服务器。添加: learning-harness mcp add <名字> -- <命令> [参数...]")
            print("例: learning-harness mcp add files -- npx -y @modelcontextprotocol/server-filesystem .")
            return
        for name, sc in sorted(servers.items()):
            print(f"{name}: {sc.get('command', '')} {' '.join(sc.get('args') or [])}")
    elif args.mcp_cmd == "add":
        rest = list(args.rest or [])
        if rest and rest[0] == "--":
            rest = rest[1:]
        if not args.name or not rest:
            _fail("用法: learning-harness mcp add <名字> -- <命令> [参数...]")
        servers[args.name] = {"command": rest[0], "args": rest[1:]}
        cfg.mcp_servers = servers
        cfg.save(getattr(args, "config", None))
        print(f"{OK} 已添加 MCP 服务器 {args.name}(下次任务自动加载其工具)")
        print(f"验证一下: learning-harness mcp test {args.name}")
    elif args.mcp_cmd == "remove":
        if args.name not in servers:
            _fail(f"没有这个 MCP 服务器: {args.name}")
        del servers[args.name]
        cfg.mcp_servers = servers
        cfg.save(getattr(args, "config", None))
        print(f"{OK} 已移除 {args.name}")
    elif args.mcp_cmd == "test":
        sc = servers.get(args.name or "")
        if not sc:
            _fail(f"没有这个 MCP 服务器: {args.name}(先 mcp list 看已配置)")
        from .tools.mcp_client import McpConnection
        try:
            conn = McpConnection(args.name, sc["command"], sc.get("args") or [],
                                 sc.get("env") or {}, cwd=sc.get("cwd"),
                                 timeout_s=int(sc.get("timeout_s") or 30))
        except Exception as e:
            _fail(f"MCP 服务器 {args.name} 连不上: {str(e)[:300]}")
        try:
            names = [t.get("name", "") for t in conn.tools]
            print(f"{OK} {args.name} 连接成功, 提供 {len(names)} 个工具: {', '.join(names)}")
        finally:
            conn.close()



def cmd_serve(args) -> None:
    _utf8_stdio()  # Windows 英文控制台 cp1252 下打印中文提示不能崩
    try:
        import uvicorn
        from .api.app import create_app
    except ImportError:
        _fail("网页界面需要额外依赖: pip install -e \".[serve]\"")
    cfg = _cfg(args)
    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    if port != args.port:
        print(f"端口 {args.port} 被占用, 自动改用 {port}", flush=True)
    print(f"网页界面已启动: {url}", flush=True)
    print("在网页里就能配置模型和 Key, 不用再回这个黑窗口。按 Ctrl+C 停止。", flush=True)
    if cfg.load_warning:
        print(cfg.load_warning, flush=True)
    try:
        from .core.logsys import log_event, logs_dir
        log_event("startup", "INFO", f"网页界面启动 {url}",
                  context={"version": __version__, "logs": str(logs_dir())})
    except Exception:
        pass
    if not getattr(args, "no_open", False):
        import threading
        threading.Timer(0.8, _open_browser, args=(url,)).start()
    try:
        uvicorn.run(create_app(cfg), host="127.0.0.1", port=port, log_level="warning")
    except OSError as exc:
        try:
            from .core.logsys import log_event
            log_event("startup", "ERROR", f"启动失败: {exc}", code="SERVE_FAILED")
        except Exception:
            pass
        _fail(f"网页界面启动失败: {exc}。日志在 ~/.learning-harness/logs/, "
              "可以发给 Muse 排查。")


# ── 解析器 ──
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="配置文件路径(默认 ~/.learning-harness/config.json)")
    common.add_argument("--workspace", help="授权工作区(默认取配置)")
    common.add_argument("--lang", choices=["zh", "en"],
                        help="界面语言 zh|en(默认取配置 language 或环境变量 LEARNING_HARNESS_LANG)")

    parser = argparse.ArgumentParser(
        prog="learning-harness", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="""一个会从任务中学习、由自动学习合同把关的本地 Agent 运行框架(无需人工审批)。
A local agent harness whose learning is governed by an automatic contract — no human approval queue.

第一次使用 / first time:
  learning-harness setup            选渠道、填免费 Key、指定工作区 (pick a provider, paste a free key)
  learning-harness quickstart       5 分钟跑通第一个 verified 任务 (first verified task in 5 minutes)
  learning-harness doctor           自检 (check config / key / model / workspace)
  learning-harness run "你的任务"    执行一个任务 (run a task; it reflects and files learning candidates)
  learning-harness proposals        查看学习候选的自动决定与原因码 (contract decisions + reason codes)
  learning-harness approve <id>     (可选人工干预) 手动发布候选 (manual override only)
  learning-harness memory           查看记忆库 (list what it has learned)

快捷方式 / shortcut:  learning-harness -p "你的任务"   等同于 / same as  run
文档 / docs:  https://github.com/iamsamyiok/learning-harness   (README · tutorial · llms.txt)""")
    parser.add_argument("--version", action="version", version=f"learning-harness {__version__}")
    parser.add_argument("-p", "--prompt", help='快捷方式: 等同于 run, 例如 -p "你的任务"')
    sub = parser.add_subparsers(dest="command")

    def add(name: str, help_text: str, func, **kw):
        sp = sub.add_parser(name, help=help_text, description=help_text, parents=[common], **kw)
        sp.set_defaults(func=func)
        return sp

    sp = add("setup", "配置向导: 选渠道、填免费 Key、指定工作区", cmd_setup)
    sp.add_argument("--preset", choices=sorted(PRESETS) + ["custom"])
    sp.add_argument("--key-stdin", action="store_true", help="从标准输入读密钥(非交互)")
    sp.add_argument("--base-url", help="--preset custom 时的接口地址")
    sp.add_argument("--model", help="--preset custom 时的模型名")
    sp.add_argument("--env-name", help="--preset custom 时存放密钥的变量名")
    sp.add_argument("--thinking", choices=["auto", "disabled", "enabled"],
                    help="思考模式: auto=渠道默认(不发送); disabled=关闭思考"
                         "(思考型模型生成大文件超时/吃满 token 时用); enabled=显式开启")

    sp = add("quickstart", "小白路径: 5 分钟跑通第一个 verified 任务(--write 写示例任务包)",
             cmd_quickstart)
    sp.add_argument("--write", metavar="DIR",
                    help="把示例任务包(验收文件+任务清单)写入 DIR, 不覆盖已有文件")
    sp.add_argument("--force", action="store_true", help="--write 时覆盖已有文件")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出路径与任务包")

    sp = add("mcp-server", "MCP stdio 服务器: 把记忆检索/学习合同暴露给其它 Agent",
             cmd_mcp_server)
    sp.add_argument("--data-dir", help="数据目录(默认取配置)")
    sp.add_argument("--namespace", help="记忆命名空间(默认取配置)")

    sp = add("conventions", "团队惯例库导出/导入(导入默认 dry-run, --confirm 后过合同进试用)",
             cmd_conventions)
    sp.add_argument("action", choices=["export", "import"])
    sp.add_argument("--out", help="export 时写入的文件(默认打印到 stdout)")
    sp.add_argument("--file", help="import 时读取的惯例库 JSON 文件")
    sp.add_argument("--confirm", action="store_true",
                    help="import 时确认发布(仍过学习合同, 只进 E1 试用)")

    sp = add("run", "执行一个任务", cmd_run)
    sp.add_argument("goal")
    sp.add_argument("--acceptance", help='验收标准 JSON, 如 {\"output_contains\": {\"text\": \"ok\"}}')
    sp.add_argument("--acceptance-file", help="验收标准 JSON 文件")
    sp.add_argument("--task-type", help="任务类型(用于记忆 scope 匹配)")
    sp.add_argument("--learn", dest="learn", action="store_true", default=None,
                    help="任务后反思并提出学习候选(默认开启)")
    sp.add_argument("--no-learn", dest="learn", action="store_false", help="任务后不反思")
    sp.add_argument("--no-memory", action="store_true", help="本次不注入任何记忆")
    sp.add_argument("--skills", help="技能目录: 其中 *.md 作为说明注入")
    sp.add_argument("--yolo", action="store_true", help="跳过全部审批(仅建议在隔离环境使用)")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    sp.add_argument("--no-stream", dest="stream", action="store_false",
                        help="关闭流式回显(默认交互终端开启)")

    sp = add("resume", "回答 Agent 的提问并继续", cmd_resume)
    sp.add_argument("run_id")
    sp.add_argument("--answer")
    sp.add_argument("--json", action="store_true")

    sp = add("ctl", "任务控制契约: submit/status/list/cancel/wait/events"
                    "(单 JSON 输出, 稳定退出码, 供其他 Agent/脚本驱动)", cmd_ctl)
    ctl_sub = sp.add_subparsers(dest="ctl_cmd", required=True)
    csp = ctl_sub.add_parser("submit", parents=[common], help="提交任务到后台 worker, 立即返回任务 id")
    csp.add_argument("goal")
    csp.add_argument("--acceptance", help="验收标准 JSON")
    csp.add_argument("--acceptance-file", help="验收标准 JSON 文件")
    csp.add_argument("--timeout", type=int, default=0,
                     help="墙钟预算秒(默认取配置 run_timeout_s)")
    csp.add_argument("--learn", dest="learn", action="store_true", default=None)
    csp.add_argument("--no-learn", dest="learn", action="store_false")
    csp.add_argument("--data-dir", help="数据目录(默认取配置)")
    for _name, _help in (("status", "查任务状态与结果"), ("cancel", "取消任务(杀进程树)"),
                         ("events", "看任务标准化事件流 lh.event/1")):
        csp = ctl_sub.add_parser(_name, parents=[common], help=_help)
        csp.add_argument("task_id")
        csp.add_argument("--data-dir", help="数据目录(默认取配置)")
        if _name == "status":
            csp.add_argument("--events", type=int, default=0,
                             help="附带最近 N 条标准化事件")
        if _name == "events":
            csp.add_argument("--limit", type=int, default=200)
            csp.add_argument("--follow", action="store_true",
                             help="阻塞等新事件(推送语义, 不轮询)")
            csp.add_argument("--after-seq", type=int, default=0)
            csp.add_argument("--timeout", type=float, default=30.0)
    csp = ctl_sub.add_parser("stats", parents=[common],
                             help="真实任务成功率台账统计(按类型/渠道/复杂度)")
    csp.add_argument("--data-dir", help="数据目录(默认取配置)")
    csp = ctl_sub.add_parser("list", parents=[common], help="列最近 ctl 任务")
    csp.add_argument("--limit", type=int, default=20)
    csp.add_argument("--data-dir", help="数据目录(默认取配置)")
    csp = ctl_sub.add_parser("wait", parents=[common], help="等任务到终态(超时退出码 4)")
    csp.add_argument("task_id")
    csp.add_argument("--timeout", type=int, default=300, help="最长等待秒")
    csp.add_argument("--data-dir", help="数据目录(默认取配置)")
    csp = ctl_sub.add_parser("_worker", help=argparse.SUPPRESS)
    csp.add_argument("task_id")
    csp.add_argument("--data-dir", required=True)

    sp = add("ctlplane", "ctlplane v0.2 协议适配: serve 起 loopback daemon,"
             " submit/status/cancel/wait/events/heartbeat 客户端"
             "(单 JSON stdout, 退出码 0/1/2/3/4 按 ctlplane spec §11)",
             cmd_ctlplane)
    cp_sub = sp.add_subparsers(dest="ctlplane_cmd", required=True)
    csp = cp_sub.add_parser("serve", parents=[common],
                            help="起 ctlplane daemon(127.0.0.1, token+discovery)")
    csp.add_argument("--port", type=int, default=0, help="端口(0=自动)")
    csp.add_argument("--max-concurrency", type=int, default=3,
                     help="并行工位数(默认3, 1=串行)")
    csp.add_argument("--data-dir", help="数据目录(默认取配置)")
    csp = cp_sub.add_parser("submit", parents=[common], help="提交任务")
    csp.add_argument("goal")
    csp.add_argument("--timeout", type=int, default=0, help="墙钟预算秒")
    csp.add_argument("--idempotency-key", help="幂等键(重复提交返回原任务)")
    csp.add_argument("--wait", action="store_true", help="等到终态")
    csp.add_argument("--wait-timeout", type=int, default=900)
    csp.add_argument("--scope", choices=("read", "submit", "admin"),
                     default="admin", help="token 档位(默认admin)")
    csp.add_argument("--data-dir", help="数据目录(默认取配置)")
    for _name, _help in (("status", "查任务状态"), ("cancel", "取消任务"),
                         ("events", "看 JSONL 事件流"), ("wait", "等终态")):
        csp = cp_sub.add_parser(_name, parents=[common], help=_help)
        csp.add_argument("task_id")
        csp.add_argument("--scope", choices=("read", "submit", "admin"),
                         default="admin", help="token 档位(默认admin)")
        csp.add_argument("--data-dir", help="数据目录(默认取配置)")
        if _name == "wait":
            csp.add_argument("--timeout", type=int, default=300)
    csp = cp_sub.add_parser("heartbeat", parents=[common], help="daemon 心跳")
    csp.add_argument("--scope", choices=("read", "submit", "admin"),
                     default="admin", help="token 档位(默认admin)")
    csp.add_argument("--data-dir", help="数据目录(默认取配置)")

    sp = add("proposals", "查看学习候选的自动决定与原因码(默认最近 20 条)", cmd_proposals)
    sp.add_argument("--all", action="store_true")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")

    sp = add("approve", "(可选人工干预) 手动发布候选为 active 记忆", cmd_approve)
    sp.add_argument("id")
    sp.add_argument("--note", default="")

    sp = add("reject", "(可选人工干预) 手动拒绝候选", cmd_reject)
    sp.add_argument("id")
    sp.add_argument("--reason", default="")

    sp = add("revoke", "撤销一次批准(记忆停止注入)", cmd_revoke)
    sp.add_argument("id")
    sp.add_argument("--reason", default="")

    sp = add("memory", "查看记忆库(试用 monitored / 正式 active)", cmd_memory)
    sp.add_argument("--status", help="按状态过滤: monitored / active / deprecated / rolled_back")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")
    sp.add_argument("--timeline", metavar="ID",
                    help="查看一条记忆的演变时间线(生效/取代/失效)")

    sp = add("rollback", "回滚一条记忆(保留历史版本)", cmd_rollback)
    sp.add_argument("id")
    sp.add_argument("--reason", default="")

    sp = add("retire", "退役一条记忆", cmd_retire)
    sp.add_argument("id")

    sp = add("promote", "提升记忆的证据等级(E2 需 3 个独立运行支持; E3/E4 需实验编号)", cmd_promote)
    sp.add_argument("--suggest", action="store_true",
                    help="列出可晋级的记忆(active E1 且 verified_outcomes >= 3)")
    sp2 = add("skills", "技能目录管理: sync 把技能记忆导出为技能文件(可被 --skills 注入)",
              cmd_skills_sync)
    sp2.add_argument("dir", help="技能输出目录")
    sp.add_argument("id")
    sp.add_argument("--to", choices=["E2", "E3", "E4"],
                    help="目标等级(用 --suggest 时可省)")
    sp.add_argument("--experiment", help="对照实验编号(E3/E4 必填)")

    sp = add("forget", "主动遗忘: 显式失效一条记忆(可审计/可恢复); --stale 清扫衰减记忆", cmd_forget)
    sp.add_argument("id", nargs="?")
    sp.add_argument("--reason", default="")
    sp.add_argument("--stale", action="store_true", help="清扫衰减到地板且无验证成功的记忆")
    sp = add("restore-memory", "恢复被 forget 失效的记忆", cmd_restore_memory)
    sp.add_argument("id")
    sp = add("abstract", "合并抽象: 聚类记忆归纳通用规则(经合同准入)", cmd_abstract)
    sp.add_argument("--supersede", action="store_true",
                    help="通用规则准入后取代成员记忆(可审计)")

    sp = add("tune", "合同自调参: 建议/受限应用(--apply)/回滚(--rollback), 全审计", cmd_tune)
    sp.add_argument("--apply", action="store_true", help="应用调参建议(钳制在安全边界内)")
    sp.add_argument("--rollback", action="store_true", help="恢复上一次调参前的参数")

    sp = add("meta", "优化学习方式(ALMA 元策略): 归因→候选→配对对照→胜出才生效, 设计档案可查",
             cmd_meta)
    meta_sub = sp.add_subparsers(dest="meta_cmd", required=True)
    meta_sub.add_parser("status", help="现行策略与策略演进")
    mp = meta_sub.add_parser("propose", help="只提策略候选, 不生效")
    mp.add_argument("--model", action="store_true",
                    help="让配置的模型做一次元反思建议(限幅, 仍需对照把关)")
    mp = meta_sub.add_parser("run", help="完整闭环: 候选经配对对照胜出才采纳并入档")
    mp.add_argument("--model", action="store_true",
                    help="让配置的模型做一次元反思建议(限幅, 仍需对照把关)")
    meta_sub.add_parser("archive", help="策略设计档案(全部候选/评估/判定)")
    meta_sub.add_parser("rollback", help="回滚到上一次采纳前的策略")

    sp = add("prompt", "提示模板进化: 候选与现版同题对照, 胜出才生效, 变差退回",
             cmd_prompt)
    sp.add_argument("prompt_cmd",
                    choices=["status", "propose", "run", "archive",
                             "rollback", "recheck"],
                    help="status 看生效版 / propose 提候选 / run 对照闭环 / "
                         "archive 版本档案 / rollback 退回上一版 / "
                         "recheck 复测现版")
    sp.add_argument("--candidate-file", help="候选指导文本文件(UTF-8)")
    sp.add_argument("--tasks", help="配对对照任务集 JSON: [{goal, acceptance}]")
    sp.add_argument("--model", action="store_true",
                    help="让配置的模型反思提指导(仍须过安全扫描与对照)")

    sp = add("graph", "经验图: 任务/经验/技能关系图与跨任务经验提取", cmd_graph)
    sp.add_argument("graph_cmd", choices=["show", "extract", "search"],
                    help="show 图概览 / extract 提取跨任务经验 / "
                         "search 关系扩展检索")
    sp.add_argument("--goal", default="", help="search 的目标文本")
    sp.add_argument("--hops", type=int, default=2, choices=[0, 1, 2],
                    help="关系扩展跳数(默认 2)")
    sp.add_argument("--preview", action="store_true",
                    help="extract 只预览候选, 不发布")
    sp.add_argument("--model", action="store_true",
                    help="让配置的模型归纳跨任务经验(仍须引用图内成员并过合同)")

    sp = add("evolve", "受控自改: 策略+提示统一档案进化, 对照胜出才采纳(不执行模型代码)",
             cmd_evolve)
    sp.add_argument("evolve_cmd",
                    choices=["status", "propose", "run", "archive",
                             "lineage", "rollback"],
                    help="status 现行基因组+家谱 / propose 变异候选 / "
                         "run 对照闭环 / archive 统一档案 / lineage 家谱 / "
                         "rollback 退回上一代")
    sp.add_argument("--tasks", help="提示对照任务集 JSON: [{goal, acceptance}]")
    sp.add_argument("--model", action="store_true",
                    help="让配置的模型提自改建议(限幅+安全扫描+对照把关)")
    sp.add_argument("--variants", type=int, default=3,
                    help="变异候选个数(1-5, 默认 3)")
    sp.add_argument("--seed", type=int, default=None,
                    help="档案采样父代的随机种子(可复现)")

    sp = add("dream", "空闲记忆巩固: 整理跨任务经验与通用规则(经合同准入)",
             cmd_dream)
    sp.add_argument("dream_cmd", choices=["status", "run"],
                    help="status 上次整理状态 / run 手动跑一轮")
    sp.add_argument("--preview", action="store_true",
                    help="run 只看巩固候选, 不发布")

    sp = add("import-doc", "文档入记忆图: md/txt 切分脱敏, 经合同进试用记忆",
             cmd_import_doc)
    sp.add_argument("file", help="要导入的 .md/.markdown/.txt 文件")
    sp.add_argument("--preview", action="store_true",
                    help="只看切分候选, 不发布不建图")

    sp = add("dashboard", "学习仪表盘 JSON(学到什么/生效记忆/避免重复失败/token 趋势)", cmd_dashboard)
    sp.add_argument("--html", help="输出独立 HTML 仪表盘文件")

    add("health", "学习健康指标 JSON(准入率/拒绝原因/晋级回滚/效用分布)", cmd_health)
    sp = add("curriculum", "从失败模式自动生成带验收的练习课程 JSON", cmd_curriculum)
    sp.add_argument("--out", help="输出文件(默认打印到 stdout)")
    sp.add_argument("--max-tasks", type=int, default=8, help="最多生成任务数")
    sp = add("transfer", "中/远迁移工具箱: 概念图/跨字段验证/跨域考题/反事实/元学习", cmd_transfer)
    sp.add_argument("--rule", default="", help="要分析迁移的规则文本")
    sp = add("understand", "理解层: 因果结构/自考题/概念重构/主动求知探索(JSON)", cmd_understand)
    sp.add_argument("--rule", default="", help="要分析理解层结构的规则文本")
    sp = add("general", "通用学习: 五类学习域覆盖/跨类型迁移/长期保留(JSON)", cmd_general)
    sp.add_argument("--rule", default="", help="要分析跨类型迁移的规则文本")
    sp = add("runs", "查看运行记录", cmd_runs)
    sp.add_argument("--status")
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")

    sp = add("show", "查看一次运行的完整轨迹", cmd_show)
    sp.add_argument("run_id")

    sp = add("feedback", "记录你对一次运行结果的评价(ok / bad)", cmd_feedback)
    sp.add_argument("run_id")
    sp.add_argument("verdict", choices=["ok", "bad"])

    sp = add("exam", "失败转考题: 失败运行一键转评估用例, 改进前先过考题门禁", cmd_exam)
    exam_sub = sp.add_subparsers(dest="exam_cmd", required=True)
    esp = exam_sub.add_parser("from-run", help="把一次失败运行转成考题(不可变 Run Bundle)")
    esp.add_argument("run_id")
    esp = exam_sub.add_parser("list", help="列出考题库")
    esp.add_argument("--json", action="store_true", help="以 JSON 输出")
    esp = exam_sub.add_parser("gate", help="改进门禁: 全部考题通过才放行")
    esp.add_argument("--results", required=True, help="评估结果 JSON: {task_id: passed} 或 [{task_id, passed}]")

    sp = add("benchmark", "在有/无记忆两组条件下跑基准任务集(配对实验)", cmd_benchmark)
    sp.add_argument("--tasks", required=True, help="基准任务 JSON 文件")
    sp.add_argument("--runs", type=int, default=1, help="每任务每条件重复次数(结论要 ≥10 个样本)")
    sp.add_argument("--gap", type=float, default=0.0, help="每次运行之间等待的秒数(给免费档限速留余量)")
    sp.add_argument("--max-retries", type=int, default=3,
                    help="模型服务瞬时错误(限速/网络/空响应)时最多重跑几次; 额度或鉴权错误会直接中止")

    sp = add("longitudinal", "纵向学习曲线: 多轮重复同一任务族, 量化 sample efficiency/遗忘率/负迁移率", cmd_longitudinal)
    sp.add_argument("--tasks", help="基准任务 JSON 文件(candidate/baseline/retention 同一任务集)")
    sp.add_argument("--seed-tasks", help="种子任务 JSON 文件(先跑一遍建立记忆, 学习开启)")
    sp.add_argument("--distractor-tasks", help="干扰任务 JSON 文件(retention 轮前跑一遍, 学习关闭)")
    sp.add_argument("--rounds", type=int, default=4, help="candidate 轮数(学习开启, 记忆随轮次演化)")
    sp.add_argument("--gap", type=float, default=0.0, help="每次运行之间等待的秒数")
    sp.add_argument("--max-retries", type=int, default=3,
                    help="模型服务瞬时错误时最多重跑几次; 额度或鉴权错误会直接中止")
    sp.add_argument("--no-retention", action="store_true", help="不跑 retention 复测轮(遗忘率不可测)")
    sp.add_argument("--input", help="只分析已有纵向记录 JSON, 输出指标, 不跑模型")

    sp = add("export", "脱敏导出数据", cmd_export)
    sp.add_argument("--run", help="只导出某次运行")
    sp.add_argument("--out", help="输出目录")

    add("backup", "备份数据库", cmd_backup)
    sp = add("restore", "从备份恢复(损坏的备份会被拒绝)", cmd_restore)
    sp.add_argument("file")

    sp = add("chat", "终端多轮聊天: 会学习的 agent, 会话可恢复(--continue 接着上次)", cmd_chat)
    sp.add_argument("--continue", dest="continue_latest", action="store_true",
                    help="接着最近一次对话")
    sp.add_argument("--session", help="接着指定对话 id(sessions 命令可查)")
    sp = add("sessions", "查看对话列表(终端与网页共用同一会话库)", cmd_sessions)
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")
    sp = add("init", "项目初始化: 生成 AGENTS.md 项目约定模板(每次任务自动加载)", cmd_init)
    sp.add_argument("--force", action="store_true", help="覆盖已有 AGENTS.md")
    sp = add("mcp", "MCP 扩展管理: list/add/remove/test 外部工具服务器", cmd_mcp)
    sp.add_argument("mcp_cmd", choices=["list", "add", "remove", "test"])
    sp.add_argument("name", nargs="?", help="服务器名字(add/remove/test 用)")
    sp.add_argument("rest", nargs=argparse.REMAINDER,
                    help="add 时: -- <命令> [参数...]")

    sp = add("serve", "启动网页界面并自动打开浏览器(仅本机)", cmd_serve)
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--no-open", action="store_true", help="只启动服务, 不自动打开浏览器")

    sp = add("doctor", "自检: 配置 / 密钥 / 模型连通 / 工作区 / 数据目录", cmd_doctor)
    sp.add_argument("--offline", action="store_true",
                    help="离线自检: 不发模型探测(不耗额度), 查配置/密钥存在性/数据库/路由/包体积")
    sp.add_argument("--json", action="store_true",
                    help="自检结果输出单个 JSON(隐含离线, 供脚本消费)")
    return parser


def _utf8_stdio() -> None:
    """Windows 下输出到管道/文件时默认用本地代码页(cp936 / cp1252): 打印 ✓ 或中文会直接崩溃。
    重定向、计划任务、英文版系统都会踩到, 所以程序自己保证 UTF-8, 无法显示的字符用 ? 代替。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            if (stream.encoding or "").replace("-", "").lower() != "utf8":
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> None:
    _utf8_stdio()
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) >= 1 and argv[0] in ("-p", "--prompt"):
        argv = ["run"] + argv[1:]  # -p "任务" → run "任务"
    # 双击 exe 修复(2026-12-13): 无参数 + 交互终端 = 显示欢迎并暂停, 不秒退
    if not argv and sys.stdout.isatty() and sys.stdin.isatty():
        try:
            load_keys_env()
            _cfg0 = HarnessConfig.load()
            if _cfg0.executor() is not None and _cfg0.executor().resolved_api_key:
                _args0 = build_parser().parse_args(["chat"])
                _args0.func(_args0)
                return
        except Exception:
            pass
        print("╔══════════════════════════════════════════════════╗")
        print("║   learning-harness — 学习受合同约束, 全自动准入    ║")
        print("║                                                  ║")
        print("║   第一次使用:  learning-harness setup             ║")
        print("║   跑一个任务:  learning-harness run \"你的任务\"    ║")
        print("║   查看记忆:    learning-harness memory            ║")
        print("║   网页界面:    learning-harness serve             ║")
        print("║   完整帮助:    加 --help 参数            ║")
        print("╚══════════════════════════════════════════════════╝")
        try:
            input("\n按 Enter 键退出…")
        except (EOFError, KeyboardInterrupt):
            pass
        return
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        if sys.stdout.isatty() and sys.stdin.isatty():
            try:
                input("\n按 Enter 键继续…")
            except (EOFError, KeyboardInterrupt):
                pass
        sys.exit(2)
    try:
        args.func(args)
    except errors.HarnessError as e:
        _fail(f"{e.code}: {e.message_safe}")
    except KeyboardInterrupt:
        print("\n已中断。", file=sys.stderr)
        sys.exit(130)
    except Exception as e:  # 未预期错误: 给新手一句人话, 而不是一屏 traceback
        if os.environ.get("LEARNING_HARNESS_DEBUG"):
            raise
        _lang_code = resolve_lang(getattr(args, "lang", None))
        _hint = t('doctor_hint', _lang_code)
        if "database" in str(e).lower() or "malformed" in str(e).lower():
            _hint += ("\n  记忆库文件可能损坏: 把数据目录里的 harness.db "
                      "改名留底(不要删)后重试会自动建新库; 有备份可用 "
                      "learning-harness restore 恢复。")
        _fail(f"{t('unexpected', _lang_code)}({type(e).__name__}): {e}\n"
              f"  {_hint}")


if __name__ == "__main__":
    main()
