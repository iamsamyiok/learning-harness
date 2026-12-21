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
