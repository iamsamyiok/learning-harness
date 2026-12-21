# -*- coding: utf-8 -*-
"""界面卡加载中/正在启动回归(2026-12-21 用户截图)。

根因: 过程折叠 summary 的 ontoggle 属性引号写错, 整段前端脚本
SyntaxError, 时钟/状态/会话初始化全不执行, 顶部永远
「加载中… --:--:-- 正在启动…」。修复 + 初始化不阻塞:
时钟本地先行、请求短超时、轮询防堆积、失败自愈重试、看门狗兜底。
"""
import re
import shutil
import subprocess
import time
from pathlib import Path

HTML = (Path(__file__).resolve().parents[2]
        / "src/learning_harness/ui/static/index.html").read_text(encoding="utf-8")
SCRIPTS = re.findall(r"<script>(.*?)</script>", HTML, re.S)


def test_ui_scripts_parse():
    """每段脚本都必须能解析——一段语法错误 = 整个界面卡死。"""
    assert len(SCRIPTS) >= 2  # 看门狗独立块 + 主脚本
    node = shutil.which("node")
    if node:
        for i, code in enumerate(SCRIPTS):
            # 显式 utf-8 字节: Windows cp1252 下 text=True 编中文脚本会崩
            r = subprocess.run([node, "--check", "-"],
                               input=code.encode("utf-8"),
                               capture_output=True, timeout=30)
            assert r.returncode == 0, (
                f"script[{i}] 语法错误: "
                f"{r.stderr.decode('utf-8', 'replace')}")
    # 无 node 时至少拦住这次的元凶写法
    assert "this.open?1:''" not in HTML


def test_clock_local_first_and_watchdog():
    # 时钟不依赖接口: 看门狗块与主脚本都立即 tick
    assert "window.__lhReady = false" in SCRIPTS[0]
    assert "tick(); setInterval(tick, 1000)" in SCRIPTS[0]
    assert "启动超时" in SCRIPTS[0]  # 卡住给人话, 不永远正在启动
    assert "tickClock(); setInterval(tickClock, 1000)" in HTML
    assert "a.server_clock" not in HTML  # 活动流不覆盖本地时钟
    assert "window.__lhReady = true" in HTML


def test_init_requests_short_timeout_no_pileup():
    # 初始化请求短超时不重试拖死; 活动轮询防堆积不占满连接
    assert "get('/api/settings', 4000, 0)" in HTML
    assert "get('/api/sessions?limit=30', 4000, 0)" in HTML
    assert "get('/api/activity', 2500, 0)" in HTML
    assert "_pollBusy" in HTML
    assert "30000" not in HTML  # 旧的 30 秒 x2 挂起已去掉
    # 失败自愈: 自动重试 + 人话提示界面先可用
    assert "setTimeout(loadMeta, 3000)" in HTML
    assert "可先打字" in HTML


def test_serve_cold_start_interactive_fast(tmp_path, monkeypatch):
    """冷启动: 首页与初始化接口秒回, 界面可交互不等后台状态。"""
    monkeypatch.setenv("LEARNING_HARNESS_NO_SCHEDULER", "1")
    monkeypatch.setenv("LEARNING_HARNESS_NO_UPDATE_CHECK", "1")
    from fastapi.testclient import TestClient

    from learning_harness.api.app import create_app
    from learning_harness.core.config import HarnessConfig

    t0 = time.time()
    with TestClient(create_app(HarnessConfig(),
                               data_dir=str(tmp_path))) as c:
        home = c.get("/")
        assert home.status_code == 200 and "想让它做什么" in home.text
        for url in ("/api/activity", "/api/settings", "/api/sessions?limit=30"):
            r = c.get(url)
            assert r.status_code == 200, url
    assert time.time() - t0 < 5  # 冷启动到可交互 <5 秒(本地实测远小于此)
