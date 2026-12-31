# -*- coding: utf-8 -*-
"""ctlplane v0.2 适配层: standard 档 + 广告能力, spawn=False 离线测。"""
import json
import threading
import urllib.error
import urllib.request

import pytest

from learning_harness.ctlplane import (CAPABILITIES, CtlplaneServer,
                                       ctlplane_exit_code)


@pytest.fixture()
def server(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    srv = CtlplaneServer(tmp_path / "data", workspace=str(ws),
                         spawn=False)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.httpd.shutdown()


def call(srv, method, path, body=None, token=True, headers=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{srv.port}{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"X-Ctlplane-Token": srv.token} if token else {}),
                 **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def test_heartbeat_capabilities_and_auth(server):
    code, hb = call(server, "GET", "/api/heartbeat")
    assert code == 200 and hb["alive"] is True
    assert hb["protocol_version"] == "0.2"
    assert hb["capabilities"] == CAPABILITIES
    assert "auth.scopes" in hb["capabilities"]
    assert "tasks.parallel" in hb["capabilities"]
    assert hb["max_concurrency"] == 3 and hb["running_count"] == 0
    assert "sessions" not in hb["capabilities"]   # 不冒充未实现能力
    code, body = call(server, "GET", "/api/heartbeat", token=False)
    assert code == 401 and body["code"] == "E_AUTH"
    code, body = call(server, "GET", "/api/nope")
    assert code == 404 and body["code"] == "E_NOT_FOUND"
    code, body = call(server, "GET", "/api/task/nope")
    assert code == 404 and body["code"] == "E_NOT_FOUND"


def test_version_negotiation(server):
    code, _ = call(server, "GET", "/api/heartbeat",
                   headers={"X-Ctlplane-Protocol-Version": "0.2"})
    assert code == 200
    code, body = call(server, "GET", "/api/heartbeat",
                      headers={"X-Ctlplane-Protocol-Version": "9.0"})
    assert code == 400 and body["code"] == "E_VERSION_UNSUPPORTED"


def test_submit_poll_cancel_idempotent_group(server):
    code, sub = call(server, "POST", "/api/task",
                     {"prompt": "reply ok", "idempotency_key": "k-1",
                      "task_group_id": "grp-1", "session_id": "s-1"})
    assert code == 200 and sub["state"] == "queued"
    assert isinstance(sub["queue_pos"], int)
    assert sub["session_id"] == "s-1"
    tid = sub["task_id"]
    code, dup = call(server, "POST", "/api/task",
                     {"prompt": "reply ok", "idempotency_key": "k-1"})
    assert code == 200 and dup["task_id"] == tid      # 幂等去重
    code, st = call(server, "GET", f"/api/task/{tid}")
    assert st["task_id"] == tid and st["terminal"] is False
    code, grp = call(server, "GET", "/api/task-groups/grp-1")
    assert code == 200 and grp["count"] == 1
    code, body = call(server, "GET", "/api/task-groups/nope")
    assert code == 404 and body["code"] == "E_NOT_FOUND"
    code, lst = call(server, "GET", "/api/tasks")
    assert tid in json.dumps(lst)
    code, st = call(server, "DELETE", f"/api/task/{tid}")
    assert st["state"] == "cancelled" and st["terminal"] is True
    code, st2 = call(server, "DELETE", f"/api/task/{tid}")
    assert st2["state"] == "cancelled"                # 取消幂等


def test_validation_and_v01_shape(server):
    code, body = call(server, "POST", "/api/task", {"prompt": "  "})
    assert code == 400 and body["code"] == "E_VALIDATION"
    code, body = call(server, "POST", "/api/task",
                      {"prompt": "x", "workdir": "/no/such/dir-xyz"})
    assert code == 400
    code, sub = call(server, "POST", "/api/task",
                     {"prompt": "reply ok (v0.1-shaped)"})
    assert code == 200 and sub["state"] == "queued"   # L11


def test_token_budget_zero_fails_with_budget_exceeded(server):
    code, sub = call(server, "POST", "/api/task",
                     {"prompt": "budget check",
                      "budget": {"token_budget": 0}})
    assert code == 200
    code, st = call(server, "GET", f"/api/task/{sub['task_id']}")
    assert st["state"] == "failed" and st["terminal"] is True
    assert st["exit"]["budget_exceeded"]["kind"] == "token"
    assert st["budget_status"]["token_budget"] == 0


def test_events_seq_since_redaction(server, tmp_path):
    code, sub = call(server, "POST", "/api/task", {"prompt": "x"})
    tid = sub["task_id"]
    ev_path = (server.adapter.queue.task_dir(tid) / "events.jsonl")
    ev_path.write_text(json.dumps({
        "schema": "lh.event/1", "ts": "2026-12-31T00:00:00+00:00",
        "seq": 1, "type": "tool.proposed", "phase": "tool",
        "summary": "key=sk-secretvalue123456",
        "data": {"api_key": "sk-secretvalue123456"}}) + "\n",
        encoding="utf-8")
    call(server, "DELETE", f"/api/task/{tid}")
    code, ev = call(server, "GET", f"/api/events/{tid}?since=0")
    lines = [json.loads(l) for l in ev["events"].split("\n") if l]
    assert [e["seq"] for e in lines] == sorted(e["seq"] for e in lines)
    assert lines[0]["seq"] == 0 and lines[-1]["type"] == "task_end"
    assert "sk-secretvalue123456" not in ev["events"]
    code, ev2 = call(server, "GET", f"/api/events/{tid}?since=2")
    assert all(json.loads(l)["seq"] >= 2
               for l in ev2["events"].split("\n") if l)


def test_artifacts_reported_on_terminal(server, tmp_path):
    (tmp_path / "ws" / "out.txt").write_text("hello", encoding="utf-8")
    code, sub = call(server, "POST", "/api/task",
                     {"prompt": "x", "expected_artifacts": ["out.txt",
                                                           "missing.txt"]})
    tid = sub["task_id"]
    call(server, "DELETE", f"/api/task/{tid}")
    code, st = call(server, "GET", f"/api/task/{tid}")
    assert len(st["artifacts"]) == 1
    assert st["artifacts"][0]["name"] == "out.txt"
    assert st["artifacts"][0]["size"] == 5
    assert len(st["artifacts"][0]["sha256"]) == 64


def test_sse_stream_frames(server):
    code, sub = call(server, "POST", "/api/task", {"prompt": "sse"})
    tid = sub["task_id"]
    call(server, "DELETE", f"/api/task/{tid}")
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.port}/api/events/{tid}/stream?since=0",
        headers={"X-Ctlplane-Token": server.token})
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert "text/event-stream" in resp.headers["Content-Type"]
        raw = resp.read().decode()
    assert "data:" in raw and "task_end" in raw


def test_discovery_document(server):
    doc = json.loads(server.discovery_path.read_text(encoding="utf-8"))
    assert doc["port"] == server.port and doc["token"] == server.token
    assert doc["protocol_version"] == "0.2" and doc["lease_seconds"] == 30
    assert set(doc["tokens"]) == {"read", "submit", "admin"}
    assert len(set(doc["tokens"].values())) == 3     # 三档各一把
    assert doc["tokens"]["admin"] == server.token
    assert doc["max_concurrency"] == 3
    import os
    if os.name != "nt":
        assert oct(server.discovery_path.stat().st_mode)[-3:] == "600"


def _tier(srv, method, path, tier, body=None):
    return call(srv, method, path, body, token=False,
                headers={"X-Ctlplane-Token": srv.tokens[tier]})


def test_scope_tiers_enforced(server):
    # read: 只读, 派活/取消/shutdown 全 403 稳定码
    code, _ = _tier(server, "GET", "/api/heartbeat", "read")
    assert code == 200
    code, body = _tier(server, "POST", "/api/task", "read",
                       {"prompt": "x"})
    assert code == 403 and body["code"] == "E_FORBIDDEN"
    code, body = _tier(server, "POST", "/api/shutdown", "read", {})
    assert code == 403 and body["code"] == "E_FORBIDDEN"
    # submit: 能派活+取消自己的, 不能取消 admin 的, 不能 shutdown
    code, mine = _tier(server, "POST", "/api/task", "submit",
                       {"prompt": "mine"})
    assert code == 200
    code, theirs = call(server, "POST", "/api/task", {"prompt": "admin"})
    code, body = _tier(server, "DELETE",
                       f"/api/task/{theirs['task_id']}", "submit")
    assert code == 403 and body["code"] == "E_FORBIDDEN"
    code, st = _tier(server, "DELETE", f"/api/task/{mine['task_id']}",
                     "submit")
    assert code == 200 and st["state"] == "cancelled"
    code, body = _tier(server, "POST", "/api/shutdown", "submit", {})
    assert code == 403
    # read 能看 submit 的任务状态/事件
    code, _ = _tier(server, "GET", f"/api/task/{mine['task_id']}", "read")
    assert code == 200
    code, _ = _tier(server, "GET", f"/api/events/{mine['task_id']}",
                    "read")
    assert code == 200


def test_parallel_dispatch_fills_slots(server, monkeypatch):
    import os
    monkeypatch.setattr(server.adapter.queue, "_spawn_worker",
                        lambda tid: os.getpid())   # 假 worker: pid 存活
    ids = []
    for i in range(5):
        code, sub = call(server, "POST", "/api/task",
                         {"prompt": f"t{i}"})
        assert sub["queue_pos"] == i + 1            # FIFO 序位
        ids.append(sub["task_id"])
    server.adapter._dispatch_once()
    states = [server.adapter.state_of(server.adapter.queue.get(t))
              for t in ids]
    assert states == ["running"] * 3 + ["queued"] * 2
    code, hb = call(server, "GET", "/api/heartbeat")
    assert hb["running_count"] == 3 and len(hb["current_tasks"]) == 3
    call(server, "DELETE", f"/api/task/{ids[0]}")   # 腾一个工位
    server.adapter._dispatch_once()
    states = [server.adapter.state_of(server.adapter.queue.get(t))
              for t in ids]
    assert states[3] == "running" and states[4] == "queued"


def test_serial_when_concurrency_one(tmp_path, monkeypatch):
    import os
    ws = tmp_path / "ws"; ws.mkdir()
    srv = CtlplaneServer(tmp_path / "d1", workspace=str(ws), spawn=False,
                         max_concurrency=1)
    monkeypatch.setattr(srv.adapter.queue, "_spawn_worker",
                        lambda tid: os.getpid())
    for i in range(3):
        srv.adapter.submit({"prompt": f"s{i}"})
    srv.adapter._dispatch_once()
    running = [t for t in srv.adapter.queue._load()
               if srv.adapter.state_of(t) == "running"]
    assert len(running) == 1                        # 1=串行兼容
    srv.httpd.server_close()


def test_exit_code_mapping():
    assert ctlplane_exit_code("done") == 0
    for state in ("failed", "cancelled", "timeout"):
        assert ctlplane_exit_code(state) == 1
