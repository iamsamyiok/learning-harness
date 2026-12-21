# -*- coding: utf-8 -*-
"""Windows 模拟测试(无真机): cp1252/cp936 编码、路径空格#、CRLF 换行。"""
from pathlib import Path

from learning_harness.tools.workspace import write_file, read_file


def test_chinese_content_roundtrip_utf8(tmp_path):
    write_file(str(tmp_path), {"path": "报告.md", "content": "负金额 (980.5)\n第二行"})
    out = read_file(str(tmp_path), {"path": "报告.md"})
    assert "(980.5)" in out


def test_path_with_space_and_hash(tmp_path):
    d = tmp_path / "my folder #1"
    d.mkdir()
    write_file(str(d), {"path": "a b.txt", "content": "hello"})
    assert (d / "a b.txt").read_text(encoding="utf-8") == "hello"


def test_crlf_input_normalized_read(tmp_path):
    p = tmp_path / "win.txt"
    p.write_bytes("第一行\r\n第二行\r\n".encode("utf-8"))
    out = read_file(str(tmp_path), {"path": "win.txt"})
    assert "第一行" in out and "第二行" in out


def test_cp936_bytes_decoded(tmp_path):
    p = tmp_path / "gbk.txt"
    p.write_bytes("中文报表".encode("gbk"))
    out = read_file(str(tmp_path), {"path": "gbk.txt"})
    assert "中文" in out or "报表" in out


def test_atomic_write_survives_locked_target(tmp_path, monkeypatch):
    """Windows 回归: replace 目标被杀毒/索引占用抛 PermissionError,
    原子写应退避重试而不是直接失败; tmp 不留垃圾。"""
    import types

    import learning_harness.core.fsutil as fsutil
    real_replace = fsutil.os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] < 4:
            raise PermissionError("file in use")
        return real_replace(src, dst)

    monkeypatch.setattr(fsutil, "os", types.SimpleNamespace(
        replace=flaky, path=fsutil.os.path, getpid=fsutil.os.getpid))
    target = tmp_path / "config.json"
    fsutil.atomic_write_text(target, '{"a": 1}')
    assert target.read_text(encoding="utf-8") == '{"a": 1}'
    assert calls["n"] == 4
    assert not list(tmp_path.glob("*.lh-tmp"))


def test_config_save_unique_tmp_no_collision(tmp_path):
    """config 保存走唯一 tmp: 同目录残留旧 .tmp 也不互相覆盖/抢锁。"""
    from learning_harness.core.config import HarnessConfig
    stale = tmp_path / "config.json.tmp"
    stale.write_text("stale", encoding="utf-8")
    cfg = HarnessConfig(workspace_root=str(tmp_path))
    cfg.save(str(tmp_path / "config.json"))
    cfg.save(str(tmp_path / "config.json"))   # 连存两次不撞
    assert stale.read_text(encoding="utf-8") == "stale"
    assert not list(tmp_path.glob("*.lh-tmp"))
