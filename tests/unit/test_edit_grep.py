# -*- coding: utf-8 -*-
"""workspace.edit / workspace.grep 测试: 唯一性闸/审批语义/grep 跳二进制与上限。"""
import os

import pytest

from learning_harness.tools.workspace import ToolError, edit_file, grep_files
from learning_harness.tools.registry import ToolRegistry
from learning_harness.harness.policy_engine import PolicyEngine


def _write(tmp_path, name, content):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def test_edit_requires_existing_file(tmp_path):
    with pytest.raises(ToolError, match="未找到|不存在|must"):
        edit_file(str(tmp_path), {"path": "nope.txt", "old_string": "a", "new_string": "b"})


def test_edit_old_not_found(tmp_path):
    _write(tmp_path, "f.txt", "hello world")
    with pytest.raises(ToolError, match="未找到"):
        edit_file(str(tmp_path), {"path": "f.txt", "old_string": "xyz", "new_string": "b"})


def test_edit_not_unique_rejected(tmp_path):
    _write(tmp_path, "f.txt", "a b a b a")
    with pytest.raises(ToolError, match="不是唯一匹配"):
        edit_file(str(tmp_path), {"path": "f.txt", "old_string": "a", "new_string": "z"})
    assert (tmp_path / "f.txt").read_text(encoding="utf-8") == "a b a b a"  # 文件未动


def test_edit_replaces_once(tmp_path):
    _write(tmp_path, "f.txt", "alpha beta\ngamma alpha")
    out = edit_file(str(tmp_path), {"path": "f.txt", "old_string": "gamma alpha",
                                    "new_string": "Γ α"})
    assert "1 处替换" in out
    assert (tmp_path / "f.txt").read_text(encoding="utf-8") == "alpha beta\nΓ α"


def test_edit_empty_old_rejected(tmp_path):
    _write(tmp_path, "f.txt", "x")
    with pytest.raises(ToolError, match="old_string 不能为空"):
        edit_file(str(tmp_path), {"path": "f.txt", "old_string": "", "new_string": "y"})


def test_edit_approval_semantics(tmp_path):
    """0.14.1 信任区: 区内修改已存在文件默认放行(改前备份)。"""
    _write(tmp_path, "f.txt", "content")
    reg = ToolRegistry(str(tmp_path))
    meta = {t["name"]: {"approval": t["approval"]} for t in reg.specs()}
    pe = PolicyEngine(str(tmp_path), "dangerous", tool_meta=meta)
    d = pe.decide("workspace.edit", {"path": "f.txt", "old_string": "c", "new_string": "C"})
    assert d.decision == "allow"
    pe2 = PolicyEngine(str(tmp_path), "yolo", tool_meta=meta)
    assert pe2.decide("workspace.edit", {"path": "f.txt", "old_string": "c",
                                         "new_string": "C"}).decision == "allow"


def test_grep_basic(tmp_path):
    _write(tmp_path, "a.md", "first line\n搜索目标在这里\nthird")
    out = grep_files(str(tmp_path), {"pattern": "搜索目标"})
    assert "a.md:2:" in out and "搜索目标在这里" in out


def test_grep_skips_binary_and_dirs(tmp_path):
    (tmp_path / "bin.dat").write_bytes("搜索目标\x00binary".encode("utf-8"))
    d = tmp_path / "node_modules"; d.mkdir()
    (d / "x.txt").write_text("搜索目标", encoding="utf-8")
    out = grep_files(str(tmp_path), {"pattern": "搜索目标"})
    assert "bin.dat" not in out and "node_modules" not in out
    assert "无匹配" in out                                # 只剩二进制和被跳过的目录


def test_grep_glob_filter_and_cap(tmp_path):
    for i in range(5):
        _write(tmp_path, f"n{i}.md", "命中行")
    _write(tmp_path, "skip.log", "命中行")
    out = grep_files(str(tmp_path), {"pattern": "命中行", "glob": "*.md", "max_results": 3})
    assert out.count("命中行") == 3 and "已达上限" in out
    assert ".log" not in out


def test_grep_bad_regex(tmp_path):
    with pytest.raises(ToolError, match="正则不合法"):
        grep_files(str(tmp_path), {"pattern": "(unclosed"})


def test_gbk_file_read_edit_grep_same_encoding(tmp_path):
    """Windows 中文 GBK 文件(Excel 导出 CSV): 能读必须能编能搜, 且保留原编码。"""
    from learning_harness.tools.workspace import read_file
    p = tmp_path / "客户.csv"
    p.write_bytes("姓名,金额\n张三,100\n".encode("gbk"))
    assert "张三" in read_file(str(tmp_path), {"path": "客户.csv"})
    assert "客户.csv:2:" in grep_files(str(tmp_path), {"pattern": "张三"})
    out = edit_file(str(tmp_path), {"path": "客户.csv",
                                    "old_string": "张三", "new_string": "王五"})
    assert "1 处替换" in out and "gb18030" in out
    # 写回仍是 GBK 字节, Excel 打开不乱码
    assert p.read_bytes().decode("gbk") == "姓名,金额\n王五,100\n"


def test_crlf_file_edit_with_lf_old_string(tmp_path):
    """Windows CRLF 文件: 模型用 \\n 写 old_string 也应匹配, 写回保留 CRLF。"""
    p = tmp_path / "win.txt"
    p.write_bytes(b"line1\r\nline2\r\n")
    out = edit_file(str(tmp_path), {"path": "win.txt",
                                    "old_string": "line1\nline2",
                                    "new_string": "first\nsecond"})
    assert "CRLF" in out
    assert p.read_bytes() == b"first\r\nsecond\r\n"


def test_utf16_file_read_edit_grep(tmp_path):
    """记事本旧「Unicode」(UTF-16 BOM): 不乱码、不被 grep 当二进制跳过。"""
    from learning_harness.tools.workspace import read_file
    p = tmp_path / "u.txt"
    p.write_bytes("中文报表\n第二行".encode("utf-16"))
    assert "中文报表" in read_file(str(tmp_path), {"path": "u.txt"})
    assert "u.txt:1:" in grep_files(str(tmp_path), {"pattern": "报表"})
    edit_file(str(tmp_path), {"path": "u.txt",
                              "old_string": "第二行", "new_string": "第三行"})
    assert p.read_bytes().decode("utf-16") == "中文报表\n第三行"


def test_grep_catastrophic_regex_rejected_fast(tmp_path):
    """2026-12-30 探针: (a+)+$ 搜 a*60+b 挂死 >60s; 执行器超时只是
    弃权, daemon 线程持 GIL 继续烧 CPU。嵌套量词/重叠分支的量化组
    必须在编译前拒绝, 正常正则不受影响。"""
    import time
    _write(tmp_path, "b.txt", "a" * 60 + "b\nhello world\n")
    for pat in (r"(a+)+$", r"(a*)*b", r"(\w+\s?)*$", r"(a|aa)+$",
                r"([a-zA-Z]+)*$"):
        t = time.time()
        with pytest.raises(ToolError, match="灾难性回溯|嵌套量词"):
            grep_files(str(tmp_path), {"pattern": pat})
        assert time.time() - t < 2
    for pat in (r"hello", r"(foo|bar)+", r"(\d{4})-(\d{2})", r"a+b*",
                r"(ab)+c", r"h.llo\s\w+"):
        grep_files(str(tmp_path), {"pattern": pat})  # 不抛即通过


def test_acceptance_output_regex_catastrophic_rejected(tmp_path):
    """验收 output_regex 同样不得执行灾难性回溯正则(回复文本可触发)。"""
    from learning_harness.evaluation.acceptance import AcceptanceCriteria
    ac = AcceptanceCriteria({"output_regex": {"pattern": r"(a+)+$"}})
    out = ac.evaluate({"reply": "a" * 60 + "b"}, str(tmp_path))
    assert out["passed"] is False
    assert "灾难性回溯" in out["checks"][0]["detail"]


def test_read_binary_rejected_and_big_file_capped(tmp_path):
    """2026-12-30 探针: 二进制 read 把控制字符灌进上下文; read/grep
    全量 read_bytes, 大文件可 OOM 拖死。"""
    from learning_harness.tools.workspace import read_file
    (tmp_path / "bin.dat").write_bytes(bytes(range(256)) * 40)
    with pytest.raises(ToolError, match="二进制"):
        read_file(str(tmp_path), {"path": "bin.dat"})
    (tmp_path / "big.txt").write_text("x" * 300_000 + "\nneedle\n")
    out = read_file(str(tmp_path), {"path": "big.txt"})
    assert "已截断" in out and len(out) < 21_000
    with open(tmp_path / "huge.log", "wb") as fh:
        fh.seek(9 * 1024 * 1024)
        fh.write(b"needle\n")
    out = grep_files(str(tmp_path), {"pattern": "needle"})
    assert "跳过 1 个 >8MB" in out and "huge.log" not in out.split("[跳过")[0]
