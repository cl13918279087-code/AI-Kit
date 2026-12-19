#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# audit_release_assets.py — 已发布 Release 资产的 PII 状态审计（Issue #102）
# ---------------------------------------------------------------------------
# 【为什么需要】
#   `scan_repo_pii.py --package` 只能检查**本地待发布**的产物。
#   已经发出去的版本无人复核：
#     · v1.6.0 / v1.6.1 的 4 个资产至今仍可匿名下载，
#       其 manifest 的 `pii_stripped` 为 `false` —— 包内含 7,399 条真实人名；
#     · 而 #96 之后流水线只断言「本次构建」，历史资产是否已处置没有任何检查。
#   本脚本把「线上资产必须已剥离」变成可执行断言：
#   逐个读取在线 Release 的 manifest，校验三条：
#     ① manifest 资产存在；
#     ② manifest 内 `pii_stripped` 为真；
#     ③ 分发包本体（`.zip`）存在。
#
# 【存量怎么办】
#   已经发出去的坏资产不能凭空变好——直接判失败会让该检查永远红着，
#   然后就没人看了。故沿用仓库一致的 ratchet 口径：
#     · `scripts/data/release_pii_baseline.json` 登记已知问题版本 + **到期日**；
#     · 未到期 → WARN（CI 绿，但日志可见）；
#     · 已到期 → FAIL（到期即必须处置，不允许无限期挂账）；
#     · `--strict` → 忽略基线，任何不达标即 FAIL（发布前 / 处置完成后使用）。
#
# 【用法】
#   python3 scripts/audit_release_assets.py                       # 审计全部在线 Release
#   python3 scripts/audit_release_assets.py --strict              # 忽略基线
#   python3 scripts/audit_release_assets.py --repo owner/name --json
#
#   需要网络与 GitHub API；公开仓库无需 token（受匿名限流），
#   设置 `GITHUB_TOKEN` / `GH_TOKEN` 可提高配额（CI 中自动注入）。
#
# 退出码
# ------
#   0 —— 全部在线 Release 均达标（或仅有未到期的基线存量）
#   1 —— 存在不达标资产（未登记，或基线已到期）
#   2 —— 用法/网络错误
# ---------------------------------------------------------------------------

# ruff: noqa: S310 —— 本文件只能访问固定的 https://api.github.com 端点，
# 不存在 file:/自定义 scheme 的注入面（URL 由仓库名与资产下载链接拼成）。
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

#: 默认审计目标仓库
DEFAULT_REPO = "cl13918279087-code/AI-Kit"

#: 资产名匹配
MANIFEST_SUFFIX = ".manifest.json"
ZIP_SUFFIX = ".zip"

#: 存量登记的到期日之后必须处置
BASELINE_REL = "scripts/data/release_pii_baseline.json"

#: 网络超时（秒）
TIMEOUT = 20


@dataclass
class ReleaseFinding:
    """单个 Release 的审计结论。"""

    tag: str
    name: str
    problems: list[str] = field(default_factory=list)
    pii_stripped: bool | None = None
    baselined: bool = False
    expired: bool = False


def _http_json(url: str, token: str | None) -> Any:
    """GET 一个 JSON 端点。"""
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "doc-redact-release-audit",
        **({"Authorization": f"Bearer {token}"} if token else {}),
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_text(url: str, token: str | None) -> str:
    """GET 一个文本端点（资产下载）。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": "doc-redact-release-audit",
        **({"Authorization": f"Bearer {token}"} if token else {}),
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read().decode("utf-8", errors="replace")


def list_releases(repo: str, token: str | None) -> list[dict[str, Any]]:
    """列出仓库全部非草稿 Release（分页）。"""
    releases: list[dict[str, Any]] = []
    page = 1
    while True:
        url = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
        batch = _http_json(url, token)
        if not isinstance(batch, list) or not batch:
            break
        releases.extend([r for r in batch if not r.get("draft")])
        if len(batch) < 100:
            break
        page += 1
    return releases


def audit_one(release: dict[str, Any],
              manifest_loader: Callable[[str], str]) -> ReleaseFinding:
    """审计单个 Release。

    `manifest_loader(url) -> str` 负责取回 manifest 文本，便于测试注入。
    """
    tag = str(release.get("tag_name") or release.get("name") or "?")
    finding = ReleaseFinding(tag=tag, name=str(release.get("name") or tag))
    assets = release.get("assets") or []
    names = [str(a.get("name", "")) for a in assets]

    manifest_name = next((n for n in names if n.endswith(MANIFEST_SUFFIX)), "")
    zip_name = next((n for n in names if n.endswith(ZIP_SUFFIX)), "")

    if not manifest_name:
        finding.problems.append("缺 manifest 资产，无法证明包已剥离 PII")
    if not zip_name:
        finding.problems.append("缺分发包本体（.zip）")

    if manifest_name:
        url = ""
        for a in assets:
            if str(a.get("name", "")) == manifest_name:
                url = str(a.get("browser_download_url") or a.get("url") or "")
                break
        try:
            data = json.loads(manifest_loader(url))
        except (ValueError, OSError, urllib.error.URLError) as exc:
            finding.problems.append(f"manifest 读取失败：{type(exc).__name__}")
        else:
            flag = data.get("pii_stripped")
            finding.pii_stripped = bool(flag) if flag is not None else None
            if finding.pii_stripped is not True:
                finding.problems.append(
                    "manifest.pii_stripped 非 true —— 包内可能含未剥离的真实人名")
    return finding


def load_baseline(path: Path) -> dict[str, dict[str, Any]]:
    """读取 Release 存量登记：{tag: 条目}。"""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get("entries") or {}
    return {str(k): dict(v) for k, v in entries.items() if isinstance(v, dict)}


def _expired(entry: dict[str, Any], today: date) -> bool:
    raw = str(entry.get("expires") or "")
    try:
        return date.fromisoformat(raw) < today
    except ValueError:
        return True  # 到期日缺失/非法 → 视为已到期（不允许无限期挂账）


def apply_baseline(findings: Sequence[ReleaseFinding],
                   baseline: dict[str, dict[str, Any]],
                   today: date) -> None:
    """把结论与存量登记对账（就地修改 findings）。"""
    for f in findings:
        entry = baseline.get(f.tag)
        if not entry or not f.problems:
            continue
        f.baselined = True
        f.expired = _expired(entry, today)


def render(findings: Sequence[ReleaseFinding], strict: bool) -> tuple[str, bool]:
    """渲染结论，返回 (文本, 是否失败)。"""
    lines: list[str] = []
    failed = False
    for f in findings:
        if not f.problems:
            lines.append(f"[ ok ] {f.tag}：manifest.pii_stripped=true，资产齐全")
            continue
        if strict or not f.baselined:
            status = "FAIL"
            failed = True
        elif f.expired:
            status = "FAIL"
            failed = True
            f.problems = [*f.problems, "存量登记已到期，须在到期日前处置"]
        else:
            status = "WARN"
        lines.append(f"[{status}] {f.tag}：" + "；".join(f.problems))
    if not findings:
        lines.append("[warn] 未获取到任何已发布 Release（仓库无发布或 API 受限）")
    if failed:
        lines.append(
            "[fail] 存在未处置的未剥离发布资产。处置：删除或替换含名单的 .zip，"
            "并在 Release 说明顶部加撤回通告；随后移除本版本在 "
            f"{BASELINE_REL} 中的条目。")
    return "\n".join(lines), failed


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="已发布 Release 资产的 PII 状态审计（Issue #102）")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="仓库 owner/name")
    ap.add_argument("--strict", action="store_true", help="忽略存量登记")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出结论")
    ap.add_argument("--baseline", default=None,
                    help=f"存量登记文件（默认仓库内 {BASELINE_REL}）")
    ap.add_argument("--today", default=None,
                    help="覆盖当天日期（YYYY-MM-DD，便于测试到期逻辑）")
    args = ap.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None
    try:
        releases = list_releases(args.repo, token)
    except (urllib.error.URLError, ValueError, OSError) as exc:
        print(f"[错误] 无法获取 Release 列表：{exc}", file=sys.stderr)
        return 2

    findings = [audit_one(r, lambda u: _http_text(u, token)) for r in releases]

    baseline_path = Path(args.baseline) if args.baseline else (
        Path(__file__).resolve().parent.parent / BASELINE_REL)
    baseline = load_baseline(baseline_path)

    today = date.fromisoformat(args.today) if args.today else date.today()
    apply_baseline(findings, baseline, today)

    text, failed = render(findings, args.strict)
    if args.json:
        print(json.dumps({
            "repo": args.repo,
            "releases": [{"tag": f.tag, "pii_stripped": f.pii_stripped,
                          "problems": f.problems, "baselined": f.baselined,
                          "expired": f.expired} for f in findings],
            "passed": not failed,
        }, ensure_ascii=False, indent=2))
    else:
        print(text)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
