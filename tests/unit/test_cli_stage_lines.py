# -*- coding: utf-8 -*-
"""CLI 长任务人话阶段行: stream_terminal 时阶段+已用时间打到 stderr, 同文案去重。"""
from types import SimpleNamespace

from learning_harness.application.run_service import RunRecorder


class _Events:
    def append(self, *a): pass


class _Calls:
    def upsert(self, *a): pass
    def set_status(self, *a): pass
    def add_observation(self, *a): pass


def _recorder(stream=True):
    h = SimpleNamespace(cfg=SimpleNamespace(stream_terminal=stream),
                        events=_Events(), tool_calls=_Calls(),
                        model_calls=SimpleNamespace(record=lambda *a: None))
    return RunRecorder(h, "run_test")


def test_stage_lines_with_elapsed_and_dedupe(capsys):
    r = _recorder()
    r("run.started", {})
    r("tool.proposed", {"tool": "workspace.write_file",
                        "args": {"path": "a.txt"}, "call_key": "k1"})
    r("tool.proposed", {"tool": "workspace.write_file",
                        "args": {"path": "a.txt"}, "call_key": "k1"})
    err = capsys.readouterr().err
    assert "[已用 0 秒]" in err
    assert err.count("正在写文件") == 1


def test_no_stage_lines_when_stream_off(capsys):
    r = _recorder(stream=False)
    r("run.started", {})
    assert capsys.readouterr().err == ""


def test_stage_lines_with_progress_only_no_stream(capsys):
    # 非 tty 管道: 流式关但阶段行开, 长任务不再空白等待; delta 不回显。
    h = SimpleNamespace(
        cfg=SimpleNamespace(stream_terminal=False, progress_terminal=True),
        events=_Events(), tool_calls=_Calls(),
        model_calls=SimpleNamespace(record=lambda *a: None))
    r = RunRecorder(h, "run_test")
    r("model.delta", {"text": "增量文本"})
    r("tool.proposed", {"tool": "workspace.write_file",
                        "args": {"path": "a.txt"}, "call_key": "k1"})
    err = capsys.readouterr().err
    assert "正在写文件" in err
    assert "增量文本" not in err


def test_heartbeat_during_long_silence(capsys):
    """单次模型调用长沉默: 心跳报已用时间, 不让用户以为卡死。"""
    import time
    h = SimpleNamespace(
        cfg=SimpleNamespace(stream_terminal=False, progress_terminal=True,
                            heartbeat_s=0.1),
        events=_Events(), tool_calls=_Calls(),
        model_calls=SimpleNamespace(record=lambda *a: None))
    r = RunRecorder(h, "run_test")
    r("run.started", {})
    time.sleep(0.35)
    err = capsys.readouterr().err
    assert "还在进行中" in err
