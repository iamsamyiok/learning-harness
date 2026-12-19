# -*- coding: utf-8 -*-
"""Windows setup header 回归: 粘贴/管道带入的不可见字符不能进 Authorization 头。

2026-12-19 用户报告 Windows setup 出现 header 问题。复现: BOM 字节被
cp1252 控制台解码成 ï»¿ 混进密钥, setup 写入 keys.env 后 doctor 探测
构造 Authorization 头时 UnicodeEncodeError 崩溃。
"""
import asyncio
import os

import pytest

from learning_harness.core import errors
from learning_harness.core.config import (ProviderConfig, api_key_header_safe,
                                          load_keys_env, sanitize_api_key)
from learning_harness.providers.openai_compatible_chat import ChatProvider


@pytest.mark.parametrize("dirty", [
    "\ufeffsk-abc123",                 # UTF-8 BOM
    "\u00ef\u00bb\u00bfsk-abc123",     # BOM 被 cp1252 解码
    "sk-\u200babc123",                 # 零宽字符
    "  sk-abc123 \r\n",                # 首尾空白/CRLF
    '"sk-abc123"', "'sk-abc123'",      # 引号包装
    "Bearer sk-abc123",                # Bearer 前缀
    "sk-abc 123",                      # 中间空格(粘贴断行)
])
def test_sanitize_strips_paste_wrappers(dirty):
    assert sanitize_api_key(dirty) == "sk-abc123"
    assert api_key_header_safe(dirty)


@pytest.mark.parametrize("bad", ["sk-密钥", "ｓｋ-abc", "sk-abc中文说明"])
def test_non_ascii_key_not_header_safe(bad):
    assert not api_key_header_safe(bad)


def test_provider_headers_sanitized():
    p = ProviderConfig(base_url="https://example.com/v1", model_name="m",
                       api_key="\ufeffsk-abc123")
    assert ChatProvider(p)._headers()["Authorization"] == "Bearer sk-abc123"


def test_provider_headers_bad_key_friendly_error():
    p = ProviderConfig(base_url="https://example.com/v1", model_name="m",
                       api_key="sk-密钥")
    with pytest.raises(errors.HarnessError) as ei:
        ChatProvider(p)._headers()
    assert ei.value.code == "MODEL_AUTH_ERROR"
    assert "Authorization" in ei.value.message_safe


def test_doctor_probes_do_not_crash_on_bad_key():
    p = ProviderConfig(base_url="https://example.com/v1", model_name="m",
                       api_key="sk-密钥")
    cp = ChatProvider(p)
    conn = asyncio.run(cp.test_connection())
    probe = asyncio.run(cp.probe_chat())
    assert conn["ok"] is False and conn["error_code"] == "MODEL_AUTH_ERROR"
    assert probe["ok"] is False and "Authorization" in probe["error"]


def test_keys_env_bom_and_dirty_value(tmp_path, monkeypatch):
    # 记事本保存: UTF-8 BOM + 值带引号/Bearer
    keys = tmp_path / "keys.env"
    keys.write_bytes(b'\xef\xbb\xbfARK_API_KEY="Bearer sk-abc123"\n')
    monkeypatch.setenv("LEARNING_HARNESS_KEYS", str(keys))
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    try:
        assert load_keys_env() == ["ARK_API_KEY"]
        assert os.environ["ARK_API_KEY"] == "sk-abc123"
    finally:
        os.environ.pop("ARK_API_KEY", None)
