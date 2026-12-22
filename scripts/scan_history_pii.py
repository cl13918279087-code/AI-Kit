#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# scan_history_pii.py — git **历史**敏感物（人名册）扫描器（Issue #102）
# ---------------------------------------------------------------------------
# 【为什么需要】
#   Issue #96 收口后，`scan_repo_pii.py` 能守住两件事：
#     · 工作区快照（`main` 的当前文件）；
#     · 待发布产物（`--package`）。
#   但它**从不看 git 历史**。于是出现一个尴尬状态：
#     · `main` 的 `scripts/config.json` 已换成合成夹具，与真名交集 0；
#     · `git show <2026-11 的提交>:scripts/config.json` 仍能导出 7,399 条
#       客户真实吴艾，`git clone` 即得。
#   「HEAD 干净」被误当成「仓库干净」。本脚本补上这一层：
#   遍历 `git rev-list --objects --all` 覆盖的**全部唯一 blob**，
#   用与 `scan_repo_pii.py` 相同的名册判定（姓氏开头 + 中文吴艾形态 +
#   与公共词典几乎不重合）识别历史中的名册。
#
# 【口径】
#   · 只扫 `.json` / `.txt` 文本 blob（名册只可能以这两种形态出现）；
#   · 按 blob 内容去重——同一份名单在 20 个提交里出现只报 1 次；
#   · **不回显条目内容**，只报条数、内容指纹与所在路径/提交，
#     避免扫描日志本身成为二次泄露渠道（与 `scan_repo_pii.py` 同口径）；
#   · 存量问题登记在 `scripts/data/history_pii_baseline.json`（ratchet 口径）：
#     默认按基线豁免并 WARN，`--strict` 忽略基线。历史改写完成后清空基线即可。
#
# 【用法】
#   python3 scripts/scan_history_pii.py                  # 全历史（基线豁免）
#   python3 scripts/scan_history_pii.py --verbose        # 打印扫描进度
#   python3 scripts/scan_history_pii.py --strict         # 忽略基线（发布前/改写后）
#   python3 scripts/scan_history_pii.py --rev-range main # 只扫某范围
#
# 退出码
# ------
#   0 —— 通过（含「仅剩基线内存量」的情形，此时打印 WARN）
#   1 —— 存在未被基线覆盖的名册；或 `--strict` 下任何命中
#   2 —— 用法/环境错误（非 git 仓库、git 不可用）
# ---------------------------------------------------------------------------

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import scan_repo_pii as repo_scan

#: 参与历史扫描的扩展名（名册只以 JSON 数组或逐行文本存在）
SCAN_SUFFIXES = (".json", ".txt")

#: 单 blob 上限——超过即跳过（正常名册远小于此值，避免扫描大语料拖垮 CI）
MAX_BLOB_BYTES = 2 * 1024 * 1024

#: 历史基线文件（相对仓库根）
BASELINE_REL = "scripts/data/history_pii_baseline.json"

#: 指纹长度（内容 sha256 前缀），用于在日志里指认同一份名单
FINGERPRINT_LEN = 12


@dataclass
class BlobHit:
    """一个命中名册的历史 blob。"""

    blob: str
    fingerprint: str
    count: int
    paths: list[str] = field(default_factory=list)
    where: str = ""
    commits: list[str] = field(default_factory=list)


def _run_git(repo: Path, *args: str) -> str:
    """执行 git 命令并返回 stdout。失败抛 RuntimeError。"""
    proc = subprocess.run(  # noqa: S603 - 参数固定为本模块内部构造，无外部输入
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败：{proc.stderr.strip()[:200]}")
    return proc.stdout


def repo_root(start: Path) -> Path:
    """返回 git 仓库根目录。"""
    out = _run_git(start, "rev-parse", "--show-toplevel").strip()
    return Path(out)


def list_blobs(repo: Path, rev_range: str | None) -> dict[str, list[str]]:
    """枚举历史覆盖的唯一 blob → 路径列表（只保留文本类扩展名）。"""
    objs = ["rev-list", "--objects", "--all"]
    if rev_range:
        objs = ["rev-list", "--objects", rev_range]
    out = _run_git(repo, *objs)
    blobs: dict[str, list[str]] = {}
    for line in out.splitlines():
        parts = line.split(" ", 1)
        if len(parts) != 2:
            continue  # 提交/树对象没有路径，直接跳过
        sha, path = parts[0], parts[1].strip().strip('"')
        if not path.lower().endswith(SCAN_SUFFIXES):
            continue
        blobs.setdefault(sha, []).append(path)
    return blobs


def read_blob(repo: Path, sha: str) -> str | None:
    """读取 blob 文本；二进制或超大返回 None。"""
    proc = subprocess.run(  # noqa: S603 - 参数固定为本模块内部构造
        ["git", "cat-file", "blob", sha],
        cwd=str(repo),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    raw = proc.stdout
    if len(raw) > MAX_BLOB_BYTES:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def fingerprint(values: Sequence[str]) -> str:
    """内容指纹（复用 `scan_repo_pii.roster_fingerprint`：去空白→去重→按码位排序→U+0000连接→SHA-256，取前 FINGERPRINT_LEN 位）。

    顺序不敏感是关键：同一份名单换个排列顺序不应被判成「新增名册」——
    首次接入 CI 实测就碰到了这个坑（本地 27 处、CI 32 处，差异全是同名册的不同排列）。
    与 `scripts/data/pii_fingerprint_exemptions.json` 的登记口径同源。
    """
    return repo_scan.roster_fingerprint(values)[:FINGERPRINT_LEN]


def _commit_for(repo: Path, sha: str) -> str:
    """找一条引用了该 blob 的提交（短哈希）；找不到返回空串。"""
    try:
        out = _run_git(repo, "log", "--all", "--oneline", "--no-decorate",
                       "-1", f"--find-object={sha}")
    except RuntimeError:
        return ""
    return out.strip().split(" ")[0] if out.strip() else ""


def detect_in_text(text: str, common: set[str] | None,
                   rel_path: str) -> list[tuple[str, int]]:
    """在单个 blob 文本里检测名册，返回 [(位置, 条数)]。"""
    hits: list[tuple[str, int]] = []
    if rel_path.lower().endswith(".json"):
        for finding in repo_scan.detect_rosters_in_json(text, common):
            hits.append((str(finding.get("where", "$")), int(finding["count"])))
        return hits
    finding = repo_scan.detect_roster_in_text(text, common)
    if finding:
        hits.append(("$", int(finding["count"])))
    return hits


def roster_values(text: str, rel_path: str, where: str) -> list[str]:
    """取回命中位置上那份名单的条目，仅用于算指纹（从不输出）。"""
    if rel_path.lower().endswith(".json"):
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            return []
        # 复用同一套遍历，保证「哪一组被判为名册」与「取哪一组算指纹」一致
        for path, values in repo_scan._walk_json_lists(data):  # noqa: SLF001
            if path == where:
                return list(values)
        return []
    return [ln.strip() for ln in text.splitlines()
            if ln.strip() and not ln.strip().startswith("#")]


def scan_history(repo: Path, rev_range: str | None = None,
                 verbose: bool = False) -> list[BlobHit]:
    """扫描历史，返回全部名册命中（按 blob 去重）。"""
    # 复用 scan_repo_pii 的公共词典加载口径，避免两处判定基线不一致
    common = repo_scan._load_common_dict(repo)  # noqa: SLF001
    blobs = list_blobs(repo, rev_range)
    if verbose:
        print(f"[info] 唯一文本 blob：{len(blobs)}")

    results: list[BlobHit] = []
    for i, (sha, paths) in enumerate(sorted(blobs.items()), 1):
        text = read_blob(repo, sha)
        if not text:
            continue
        for rel in paths:
            hits = detect_in_text(text, common, rel)
            if not hits:
                continue
            where, count = hits[0]
            results.append(BlobHit(
                blob=sha,
                fingerprint=fingerprint(roster_values(text, rel, where)),
                count=count,
                paths=sorted(set(paths)),
                where=where,
                commits=[c for c in [_commit_for(repo, sha)] if c],
            ))
            break
        if verbose and i % 200 == 0:
            print(f"[info] 已扫描 {i}/{len(blobs)} 个 blob，命中 {len(results)} 处")
    return results


def load_baseline(repo: Path) -> dict[str, dict[str, Any]]:
    """读取历史基线：{指纹: 条目}。缺失或损坏视为空基线。"""
    path = repo / BASELINE_REL
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get("entries") or {}
    return {str(k): dict(v) for k, v in entries.items() if isinstance(v, dict)}


def write_baseline(repo: Path, hits: Sequence[BlobHit]) -> Path:
    """把当前命中写进基线（只登记指纹与条数，不落内容）。"""
    path = repo / BASELINE_REL
    entries = {
        h.fingerprint: {
            "count": h.count,
            "paths": h.paths,
            "commits": h.commits,
            "note": "历史存量（Issue #102）：待历史改写后清空本条目",
        }
        for h in hits
    }
    payload = {
        "generator": "scripts/scan_history_pii.py --update-baseline",
        "note": (
            "历史名册存量登记（ratchet 口径）：默认豁免并 WARN，"
            "`--strict` 忽略本文件。历史改写完成后必须清空 entries。"
        ),
        "version": 1,
        "entries": entries,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def render(hits: Sequence[BlobHit], baseline: dict[str, dict[str, Any]],
           strict: bool) -> tuple[str, bool]:
    """渲染结论，返回 (文本, 是否失败)。输出不含任何名单条目。

    基线条目可分两类：
      · 默认（存量待处置）：非 --strict 时 WARN 放行；
      · `"synthetic": true`：内容是**合成夹具**（真实姓名已清除，见 Issue #102
        的历史重写），属已知良性残留，连 --strict 也不失败——但仍会逐条打印，
        不允许悄悄豁免。只有经过「全量真实姓名串匹配断言 0 命中」之后才允许标这个位。
    """
    lines: list[str] = []
    failed = False
    synthetic_count = 0
    for h in hits:
        entry = baseline.get(h.fingerprint)
        known = entry is not None
        synthetic = bool(entry and entry.get("synthetic"))
        if synthetic:
            status = "info"
            synthetic_count += 1
        elif strict or not known:
            status = "FAIL"
            failed = True
        else:
            status = "WARN"
        where = "、".join(h.paths[:3]) + ("…" if len(h.paths) > 3 else "")
        suffix = "（合成夹具）" if synthetic else ""
        lines.append(
            f"[{status}] 历史名册{suffix} 指纹={h.fingerprint} 条数={h.count} "
            f"位置={h.where} 路径={where} 提交={h.commits[0] if h.commits else '?'}"
        )
    if not hits:
        lines.append("[ok] 历史扫描通过：未在任何历史 blob 中发现名册形态数据")
    elif not failed:
        if synthetic_count == len(hits):
            lines.append(
                f"[ok] 共 {len(hits)} 处历史名册，均为合成夹具（真实姓名已清除）。"
                "依据：Issue #102 历史重写 + 全量真实姓名串匹配断言 0 命中。"
            )
        else:
            lines.append(
                f"[warn] 共 {len(hits)} 处历史存量，均在基线内"
                f"（其中合成夹具 {synthetic_count} 处）。"
                "历史改写完成后请清空 scripts/data/history_pii_baseline.json。"
            )
    else:
        lines.append(
            "[fail] 存在未登记的历史名册。处置顺序：确认数据归属 → 按 SECURITY.md §6 "
            "决策（改写历史 / 转私有 / 明确风险接受）；不得只在当前快照里删除。"
        )
    return "\n".join(lines), failed


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="git 历史敏感物（人名册）扫描器（Issue #102）")
    ap.add_argument("--repo", default=".", help="仓库路径（默认当前目录）")
    ap.add_argument("--rev-range", default=None,
                    help="只扫该 rev 范围（默认 --all）")
    ap.add_argument("--strict", action="store_true",
                    help="忽略历史基线，任何命中即失败")
    ap.add_argument("--verbose", action="store_true", help="打印扫描进度")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出结论")
    ap.add_argument("--update-baseline", action="store_true",
                    help="把当前命中写入历史基线")
    args = ap.parse_args(argv)

    try:
        root = repo_root(Path(args.repo))
    except (RuntimeError, OSError) as exc:
        print(f"[错误] 无法定位 git 仓库：{exc}", file=sys.stderr)
        return 2

    hits = scan_history(root, args.rev_range, args.verbose)

    if args.update_baseline:
        path = write_baseline(root, hits)
        print(f"[完成] 历史基线已写入 {path}（{len(hits)} 条）")
        return 0

    baseline = load_baseline(root)
    text, failed = render(hits, baseline, args.strict)
    if args.json:
        print(json.dumps({
            "hits": [{"fingerprint": h.fingerprint, "count": h.count,
                      "paths": h.paths, "where": h.where,
                      "commits": h.commits,
                      "baselined": h.fingerprint in baseline,
                      "synthetic": bool((baseline.get(h.fingerprint) or {}).get("synthetic"))}
                     for h in hits],
            "passed": not failed,
        }, ensure_ascii=False, indent=2))
    else:
        print(text)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
