# -*- coding: utf-8 -*-
"""Issue #87 回归测试：LLM 出网守卫抗绕过加固。

【问题】
  1. `requests.post(...)` 未设 `allow_redirects=False` —— 服务端返回 302/307 时
     requests 会**携带原请求体**请求新地址，内网网关一次 302 即可把原文送到公网；
  2. `check_egress` 只对 base_url 的 host 字符串做白名单/内网判定，
     **不做 DNS 解析后复核** —— 内网域名解析到公网 IP（rebinding）时守卫放行；
  3. 未设 `trust_env=False` —— `HTTPS_PROXY` 可把请求导向非预期出口。

【验收】
  1. 3xx 重定向一律拒绝（不跟随、不带 body 重发）；
  2. DNS 解析到公网 IP → 守卫拒绝；
  3. 代理环境变量不生效（trust_env=False）；
  4. manifest.llm_audit 记出口 host / 解析 IP 摘要 / 被拦截重定向数。
"""
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import llm_egress  # noqa: E402
import manifest as manifest_mod  # noqa: E402
from llm_client import LLMClient  # noqa: E402


@pytest.fixture()
def tmpd():
    d = tempfile.mkdtemp(prefix="issue87_")
    try:
        yield d
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


def _write_config(tmpdir, llm_cfg):
    p = Path(tmpdir) / "config.json"
    p.write_text(json.dumps({"llm": llm_cfg}, ensure_ascii=False),
                 encoding="utf-8")
    return str(p)


# ---------------------------------------------------------------------------
# 1. 重定向阻断
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, status_code=302, location="https://public.example/v1",
                 payload=None):
        self.status_code = status_code
        self.headers = {"Location": location}
        self._payload = payload or {}
        self.text = ""

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError(f"unexpected raise_for_status {self.status_code}")

    def json(self):
        return self._payload


def test_redirect_302_is_blocked(tmpd, monkeypatch):
    """302 重定向必须被拒绝——不得携带原请求体前往新地址。"""
    cfg = _write_config(tmpd, {
        "enabled": True, "base_url": "http://10.0.0.5/v1", "api_key": "k",
        "allowed_hosts": [], "require_private_network": True,
    })
    c = LLMClient(config_path=cfg)
    assert c.available

    calls = []

    class _FakeSession:
        trust_env = True

        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return _FakeResponse(302, "https://public-endpoint.example/v1")

    import requests
    monkeypatch.setattr(requests, "Session", lambda: _FakeSession())

    resp = c.chat(prompt="李薄毛 13800138000")
    assert resp.content == "", "重定向响应被当成正常结果处理"
    assert resp.error and "重定向" in resp.error
    assert len(calls) == 1, "重定向后仍发起了第二次请求"
    assert calls[0][1].get("allow_redirects") is False, "未禁用重定向跟随"


def test_session_disables_trust_env(tmpd, monkeypatch):
    """代理环境变量不得生效（trust_env=False）。"""
    cfg = _write_config(tmpd, {
        "enabled": True, "base_url": "http://10.0.0.5/v1", "api_key": "k",
    })
    c = LLMClient(config_path=cfg)

    seen = {}

    class _FakeSession:
        def __init__(self):
            self.trust_env = True

        def post(self, url, **kwargs):
            seen["trust_env"] = self.trust_env
            return _FakeResponse(200, payload={
                "choices": [{"message": {"content": "ok"}}]})

    import requests
    monkeypatch.setattr(requests, "Session", lambda: _FakeSession())
    monkeypatch.setenv("HTTPS_PROXY", "http://evil.proxy:8080")

    resp = c.chat(prompt="x")
    assert seen.get("trust_env") is False, "会话仍读取代理环境变量"
    assert resp.content == "ok"


def test_redirect_counter_increments(tmpd, monkeypatch):
    cfg = _write_config(tmpd, {
        "enabled": True, "base_url": "http://10.0.0.5/v1", "api_key": "k",
    })
    c = LLMClient(config_path=cfg)

    class _FakeSession:
        trust_env = False

        def post(self, url, **kwargs):
            return _FakeResponse(307, "https://public-endpoint.example/v1")

    import requests
    monkeypatch.setattr(requests, "Session", lambda: _FakeSession())
    c.chat(prompt="x")
    assert c.redirect_blocked == 1


# ---------------------------------------------------------------------------
# 2. DNS 解析后复核
# ---------------------------------------------------------------------------

def test_resolve_host_ips_returns_list(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 0))])
    ips = llm_egress.resolve_host_ips("llm.bank.local")
    assert ips == ["10.0.0.7"]


def test_verify_resolved_ips_blocks_public_resolution(monkeypatch):
    """内网域名解析到公网 IP → 拒绝（DNS rebinding）。"""
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))])
    ok, reason, ips = llm_egress.verify_resolved_ips("llm.bank.local")
    assert not ok, "公网解析结果未被拦截"
    assert "93.184.216.34" in reason
    assert ips == ["93.184.216.34"]


def test_verify_resolved_ips_allows_private_resolution(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 0))])
    ok, reason, ips = llm_egress.verify_resolved_ips("llm.bank.local")
    assert ok, reason
    assert ips == ["10.0.0.7"]


def test_verify_resolved_ips_fails_closed_on_dns_error(monkeypatch):
    import socket

    def _boom(*a, **k):
        raise socket.gaierror("DNS 不可用")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    ok, reason, ips = llm_egress.verify_resolved_ips("llm.bank.local")
    assert not ok, "DNS 解析失败必须 fail-closed"
    assert ips == []


def test_check_egress_with_verify_dns_blocks_rebinding(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 0))])
    ok, reason = llm_egress.check_egress(
        "http://llm.bank.local/v1", [], True, verify_dns=True)
    assert not ok, "白名单/内网域名解析到公网仍被放行"
    assert "解析后复核" in reason


def test_check_egress_verify_dns_allows_private(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 0))])
    ok, reason = llm_egress.check_egress(
        "http://llm.bank.local/v1", [], True, verify_dns=True)
    assert ok, reason


def test_client_unavailable_when_dns_rebinding(tmpd, monkeypatch):
    """客户端在 DNS rebinding 下必须不可用（available=False）。"""
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 0))])
    cfg = _write_config(tmpd, {
        "enabled": True, "base_url": "http://llm-gateway.local/v1",
        "api_key": "k", "allowed_hosts": [], "require_private_network": True,
        "verify_dns": True,
    })
    c = LLMClient(config_path=cfg)
    assert c.available is False
    assert "解析后复核" in c.egress_reason


def test_strict_dns_blocks_unresolvable_host(tmpd, monkeypatch):
    """strict_dns=True 时 DNS 不可用 → 拒绝（fail-closed）。"""
    import socket

    def _boom(*a, **k):
        raise socket.gaierror("DNS 不可用")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    cfg = _write_config(tmpd, {
        "enabled": True, "base_url": "http://llm-gateway.local/v1",
        "api_key": "k", "verify_dns": True, "strict_dns": True,
    })
    c = LLMClient(config_path=cfg)
    assert c.available is False


# ---------------------------------------------------------------------------
# 3. 出口审计字段
# ---------------------------------------------------------------------------

def test_manifest_audit_has_egress_fields():
    m = manifest_mod.RedactionManifest(filename="x.docx")
    m.llm_enabled = True
    m.llm_egress_host = "llm-gateway.local"
    m.llm_egress_resolved_ips = ["10.0.0.7"]
    m.llm_egress_redirect_blocked = 2
    d = m.to_dict()
    audit = d["llm_audit"]
    assert audit["egress_host"] == "llm-gateway.local"
    assert audit["egress_resolved_ips"] == ["10.0.0.7"]
    assert audit["egress_redirect_blocked"] == 2
    json.dumps(d, ensure_ascii=False)


def test_runtime_records_egress_metadata():
    llm_egress.record_runtime(
        enabled=True, egress_host="llm-gateway.local",
        egress_resolved_ips=["10.0.0.7"], egress_redirect_blocked=1)
    rt = llm_egress.get_runtime()
    assert rt["egress_host"] == "llm-gateway.local"
    assert rt["egress_resolved_ips"] == ["10.0.0.7"]
    assert rt["egress_redirect_blocked"] == 1


def test_client_exposes_egress_metadata(tmpd):
    cfg = _write_config(tmpd, {
        "enabled": True, "base_url": "http://10.0.0.5/v1", "api_key": "k",
    })
    c = LLMClient(config_path=cfg)
    assert c.egress_host == "10.0.0.5"
    assert isinstance(c.egress_resolved_ips, list)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
