#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# llm_egress.py - LLM 出网端点守卫（内网投产合规）
# ---------------------------------------------------------------------------
#
# 【背景】
#   本技能包是 Agent 技能包，LLM 调用能力由 Agent 侧承载。但仓库内仍存在
#   脚本级 LLM 客户端（llm_client.py / redact_llm.py），若配置不当会把
#   **未脱敏原文**直发公网模型端点——这在银行内网投产口径下不可接受。
#
# 【守卫口径】
#   1. base_url 必须显式配置（**无公网默认值**）；
#   2. 端点 host 必须命中 allowed_hosts 白名单，**或**为内网地址
#      （私网 IP / localhost / .local / .internal / .lan / .corp 等）；
#   3. 两者都不满足 → 判定拒绝，调用方降级为纯规则检测，绝不发起请求；
#   4. 拒绝原因**不回显任何文档原文**，仅回显端点与规则名。
#
# 【配置】（config.json 的 llm 段）
#   {
#     "llm": {
#       "enabled": false,              # 总开关，默认关闭
#       "provider": "openai-compatible",
#       "model": "",
#       "base_url": "",                # 必填，无默认值
#       "api_key": "",
#       "allowed_hosts": [],           # 显式白名单（精确或 .domain 后缀）
#       "require_private_network": true,  # 仅允许内网地址
#       "timeout": 120,
#       "max_retries": 3
#     }
#   }
# ---------------------------------------------------------------------------

from __future__ import annotations

import ipaddress
from typing import List, Optional, Tuple
from urllib.parse import urlparse

# 内网主机名后缀（企业内网常见的内部域名约定）
INTERNAL_SUFFIXES = (
    ".local",
    ".internal",
    ".intranet",
    ".lan",
    ".corp",
    ".intra",
)

# 内网主机名（精确匹配）
INTERNAL_HOSTNAMES = frozenset({
    "localhost",
    "localhost.localdomain",
    "host.docker.internal",
})

# 允许的 URL scheme
ALLOWED_SCHEMES = frozenset({"http", "https"})


def normalize_host(base_url: str) -> str:
    """从 URL 提取 host（去端口、小写）。无法解析时返回空串。"""
    if not base_url or not isinstance(base_url, str):
        return ""
    try:
        host = urlparse(base_url.strip()).hostname or ""
    except Exception:
        return ""
    return host.strip().lower()


def is_private_host(host: str) -> bool:
    """判断 host 是否为内网地址。

    判定范围：
      · IPv4 私网段 10/8、172.16/12、192.168/16、127/8、169.254/16
      · IPv6 回环 ::1 与唯一本地地址 fc00::/7、链路本地 fe80::/10
      · 内网主机名（localhost / *.local / *.internal / *.lan / *.corp …）
    """
    if not host:
        return False
    h = host.strip().lower()

    if h in INTERNAL_HOSTNAMES:
        return True
    if any(h.endswith(sfx) for sfx in INTERNAL_SUFFIXES):
        return True

    # 去掉 IPv6 的方括号
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]

    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False

    if ip.version == 4:
        return bool(
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_unspecified
        )
    # IPv6
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
    )


def _host_matches(host: str, allowed: List[str]) -> bool:
    """host 是否命中白名单（精确匹配或 .domain 后缀匹配）。"""
    for entry in allowed or []:
        if not entry:
            continue
        e = str(entry).strip().lower().lstrip(".")
        if not e:
            continue
        if host == e:
            return True
        # 后缀匹配：example.com 命中 llm.example.com
        if host.endswith("." + e):
            return True
    return False


# ---------------------------------------------------------------------------
# 解析后复核（Issue #87）
# ---------------------------------------------------------------------------
# 【问题】
#   历史实现只对 base_url 的 **host 字符串** 做白名单/内网判定，
#   不做 DNS 解析后的复核：内网域名被解析到公网 IP
#   （DNS rebinding / 记录被改）时守卫照样放行，请求直发公网。
#
# 【口径】
#   1. `resolve_host_ips(host)` 用 getaddrinfo 解析出全部 IP；
#   2. `verify_resolved_ips(host)` 要求**所有**解析结果均为内网地址，
#      任一为公网即拒绝；
#   3. 解析失败（DNS 不可用）→ 按「拒绝」处理（fail-closed），
#      除非该 host 本身就是字面 IP（无需解析）；
#   4. 解析结果摘要（IP 列表，不含文档内容）记入 manifest.llm_audit，
#      便于审计确认"最终出口"。

def resolve_host_ips(host: str) -> List[str]:
    """解析 host 的全部 IP 地址（失败返回空列表）。"""
    if not host:
        return []
    import socket
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except Exception:
        return []
    ips: List[str] = []
    for info in infos:
        try:
            ip = info[4][0]
        except Exception:
            continue
        if ip and ip not in ips:
            ips.append(ip)
    return ips


def verify_resolved_ips(host: str) -> Tuple[bool, str, List[str]]:
    """DNS 解析后复核：所有解析结果均须为内网地址。

    返回 `(是否放行, 原因, 解析出的 IP 列表)`。
    字面 IP 直接按 `is_private_host` 判定（无需解析）。
    """
    if not host:
        return False, "缺少 host，无法复核解析结果", []
    h = host.strip().lower().lstrip("[").rstrip("]")
    # 字面 IP：无需 DNS，直接判定
    try:
        ipaddress.ip_address(h)
        if is_private_host(h):
            return True, f"字面内网 IP 放行：{h}", [h]
        return False, f"字面公网 IP 拒绝：{h}", [h]
    except ValueError:
        pass

    ips = resolve_host_ips(h)
    if not ips:
        # fail-closed：解析失败不得放行
        return False, f"DNS 解析失败，按拒绝处理：{h}", []
    public = [ip for ip in ips if not is_private_host(ip)]
    if public:
        return False, (
            f"DNS 解析后复核不通过：{h} → 公网地址 "
            f"{', '.join(public[:3])}{'...' if len(public) > 3 else ''}"
        ), ips
    return True, f"DNS 解析后复核通过：{h} → 全部为内网地址", ips


def resolve_and_verify(base_url: str,
                       allowed_hosts: Optional[List[str]] = None,
                       require_private_network: bool = True,
                       strict: bool = False) -> Tuple[bool, str, List[str]]:
    """**解析后复核**入口（Issue #87）。

    在 `check_egress`（字符串/白名单判定）之上追加一道 DNS 解析复核：
      · 解析成功且全部 IP 为内网 → 放行；
      · 解析成功但含公网 IP → **拒绝**（DNS rebinding / 记录被改）；
      · 解析失败（离线/无 DNS）：
          · `strict=True` → 拒绝（fail-closed，适合生产内网投产）；
          · `strict=False` → 放行但标注"未做解析后复核"（离线开发可用）。

    返回 `(是否放行, 原因, 解析出的 IP 列表)`。
    """
    host = normalize_host(base_url)
    if not host:
        return False, "缺少 host，无法复核解析结果", []
    # 字面 IP 无需 DNS
    try:
        ipaddress.ip_address(host.strip("[]"))
        ok, reason, ips = verify_resolved_ips(host)
        return ok, reason, ips
    except ValueError:
        pass

    ips = resolve_host_ips(host)
    if not ips:
        if strict:
            return False, f"DNS 解析失败，按拒绝处理：{host}", []
        return True, f"DNS 解析不可用（离线环境），未做解析后复核：{host}", []
    public = [ip for ip in ips if not is_private_host(ip)]
    if public:
        return False, (
            f"DNS 解析后复核不通过：{host} → 公网地址 "
            f"{', '.join(public[:3])}{'...' if len(public) > 3 else ''}"
        ), ips
    return True, f"DNS 解析后复核通过：{host} → 全部为内网地址", ips


def check_egress(base_url: str,
                 allowed_hosts: Optional[List[str]] = None,
                 require_private_network: bool = True,
                 verify_dns: bool = False,
                 strict_dns: bool = False) -> Tuple[bool, str]:
    """出网端点校验。

    返回 (是否放行, 原因)。原因串只含端点与规则名，不含任何文档内容。

    【Issue #87】`verify_dns=True` 时追加 **DNS 解析后复核**：
    内网域名被解析到公网 IP（DNS rebinding / 记录被改）时拒绝放行。
    默认关闭是为了不破坏离线环境的既有内网端点放行口径
    （`llm-gateway.local` 等无 DNS 记录的内网域名），
    生产内网投产请在 config.llm 中显式开启 `verify_dns` + `strict_dns`。
    """
    if not base_url or not isinstance(base_url, str) or not base_url.strip():
        return False, "未配置 base_url（LLM 出网默认禁止）"

    try:
        parsed = urlparse(base_url.strip())
    except Exception:
        return False, "base_url 格式非法"

    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        return False, f"base_url scheme 不允许（仅 http/https）：{scheme or '(空)'}"

    host = normalize_host(base_url)
    if not host:
        return False, "base_url 缺少 host"

    allowed = list(allowed_hosts or [])

    # 规则 1：命中显式白名单 → 放行
    if _host_matches(host, allowed):
        if verify_dns:
            ok, reason, _ips = resolve_and_verify(
                base_url, allowed, require_private_network, strict=strict_dns)
            if not ok:
                return False, f"白名单端点未通过解析后复核：{reason}"
        return True, f"命中白名单：{host}"

    # 规则 2：内网地址放行
    if require_private_network and is_private_host(host):
        if verify_dns:
            ok, reason, _ips = resolve_and_verify(
                base_url, allowed, require_private_network, strict=strict_dns)
            if not ok:
                return False, f"内网端点未通过解析后复核：{reason}"
        return True, f"内网地址放行：{host}"

    # 规则 3：白名单为空且未要求内网 → 仍不放行（默认拒绝）
    if not allowed:
        return False, (
            f"端点未配置白名单：{host}"
            "（请配置 llm.allowed_hosts 或使用内网地址）"
        )

    return False, (
        f"端点不在白名单内：{host}"
        "（请加入 llm.allowed_hosts，或改用内网推理网关）"
    )


def describe_policy(allowed_hosts: Optional[List[str]] = None,
                    require_private_network: bool = True) -> str:
    """生成人类可读的守卫策略说明（用于 manifest 审计留痕，不含敏感内容）。"""
    allowed = list(allowed_hosts or [])
    return (
        f"allowed_hosts={allowed or '(空)'}；"
        f"require_private_network={'是' if require_private_network else '否'}"
    )


# ---------------------------------------------------------------------------
# 运行时 LLM 状态（供 manifest 审计留痕）
# ---------------------------------------------------------------------------
# 只记状态与计数，**绝不记原文**。

_RUNTIME: dict = {
    "enabled": False,
    "chars_sent": 0,
    "pre_redacted": False,
    "masked_chars": 0,
    "masked_spans": 0,
    "egress_policy": "",
    # 【Issue #87】出口审计：解析 IP 列表摘要 + 最终出口 host
    # （只记网络元数据，绝不含文档内容）
    "egress_host": "",
    "egress_resolved_ips": [],
    "egress_redirect_blocked": 0,
}


def record_runtime(enabled: bool = False,
                   chars_sent: int = 0,
                   pre_redacted: bool = False,
                   masked_chars: int = 0,
                   masked_spans: int = 0,
                   egress_policy: str = "",
                   egress_host: str = "",
                   egress_resolved_ips: Optional[List[str]] = None,
                   egress_redirect_blocked: int = 0) -> None:
    """记录本次运行的 LLM 状态。"""
    _RUNTIME.update({
        "enabled": bool(enabled),
        "chars_sent": int(chars_sent or 0),
        "pre_redacted": bool(pre_redacted),
        "masked_chars": int(masked_chars or 0),
        "masked_spans": int(masked_spans or 0),
        "egress_policy": egress_policy or "",
        "egress_host": egress_host or "",
        "egress_resolved_ips": list(egress_resolved_ips or []),
        "egress_redirect_blocked": int(egress_redirect_blocked or 0),
    })


def get_runtime() -> dict:
    """读取本次运行的 LLM 状态（副本）。"""
    return dict(_RUNTIME)
