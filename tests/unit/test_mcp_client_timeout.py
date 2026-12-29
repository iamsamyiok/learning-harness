# -*- coding: utf-8 -*-
"""MCP 客户端真超时(2026-12-30 探针): 服务器不输出时 readline 阻塞
让 deadline 形同虚设, initialize 永久挂死。修复后读线程+队列真超时,
超时断开后续快速失败, 初始化失败不漏子进程。"""
import sys
import time

import pytest

from learning_harness.tools.mcp_client import McpConnection

HANG = "import sys,time\nfor line in sys.stdin:\n    time.sleep(3600)\n"
OK = (
    "import sys,json\n"
    "for line in sys.stdin:\n"
    "    r=json.loads(line)\n"
    "    res={'tools':[]} if r['method']=='tools/list' else {}\n"
    "    print(json.dumps({'jsonrpc':'2.0','id':r['id'],'result':res}),flush=True)\n"
)


def test_hanging_server_times_out_for_real(tmp_path):
    script = tmp_path / "hang.py"
    script.write_text(HANG, encoding="utf-8")
    t = time.monotonic()
    with pytest.raises(RuntimeError, match="超时"):
        McpConnection("hang", sys.executable, [str(script)], timeout_s=1)
    assert time.monotonic() - t < 8  # 旧实现永久阻塞


def test_mcp_server_malformed_messages_do_not_crash(tmp_path):
    # params 非 dict / 消息为数组曾 AttributeError 杀掉整个 stdio 服务
    import io
    import json

    from learning_harness.mcp_server import serve_stdio
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": [1, 2]}),
        json.dumps([{"jsonrpc": "2.0", "id": 2, "method": "ping"}]),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}}),
    ]
    out = io.BytesIO()
    serve_stdio(data_dir=str(tmp_path),
                stdin=io.BytesIO(("\n".join(lines) + "\n").encode()),
                stdout=out)
    resps = [json.loads(x) for x in out.getvalue().decode().splitlines()]
    assert resps[0]["error"]["code"] == -32602
    assert resps[1]["error"]["code"] == -32600
    assert resps[2]["result"] == {}  # 服务还活着


def test_normal_server_still_works(tmp_path):
    script = tmp_path / "ok.py"
    script.write_text(OK, encoding="utf-8")
    conn = McpConnection("ok", sys.executable, [str(script)], timeout_s=5)
    assert conn.tools == []
    conn.close()
    assert conn.proc.returncode is not None
