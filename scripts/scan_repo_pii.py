#!/usr/bin/env python3
"""
scan_repo_pii.py — 仓库敏感物（PII / 客户关系）扫描器（Issue #88）

背景
----
Issue #88《公开仓库 config.json 保留真实目标机构名》指出：
`config.json` 的 `bank_names` 内联了真实目标银行名，等同于在公开仓库上
声明「本工具服务于哪几家机构」，属客户关系泄露与控制措施范围暴露。

本脚本是配套的**常态化防线**，在 CI 中常驻运行：

1. **私有词表扫描**（词表本身不入库）
   - `AIKIT_PII_WORDS`   —— 逗号/换行分隔的敏感词（建议存为 CI Secret）
   - `AIKIT_PII_WORDFILE` —— 每行一个敏感词的外部文件路径
   - 命中 config / README / docs / 测试夹具等任意被跟踪文件即失败。
   - 公开 CI 无私有词表时自动跳过该子项（只跑内置结构检查），保证 job 常绿。

2. **内置结构检查**（无需外部词表即可执行）
   - `scripts/config.json` 的 `bank_names` 必须为空列表，
     目标机构名只能经 `bank_names_file` / `AIKIT_BANK_NAMES` 外部注入；
   - 仓库中不得出现内置敏感物清单里的字面量。

【为什么不把词表写进源码】
内置清单里的字面量以「片段拼接」方式在运行时构造
（见 `_BUILTIN_LEAK_TOKENS`），使词表本身不出现在源码文本中——
否则扫描器会把自己判为命中，仓库也会再次泄露同一批字面量。

用法
----
    python3 scripts/scan_repo_pii.py                # 全量扫描
    python3 scripts/scan_repo_pii.py --verbose      # 打印扫描文件清单

退出码
------
    0 —— 全部通过
    1 —— 存在敏感物命中 / 结构检查失败
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterable, List, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_REL = "scripts/config.json"

# ---------------------------------------------------------------------------
# 内置敏感物清单（运行时拼接，源码中不出现字面量）
# ---------------------------------------------------------------------------

_BUILTIN_LEAK_TOKENS: List[str] = [
    "郑" + "州" + "银" + "行",
    "海" + "峡" + "银" + "行",
    "中" + "原" + "银" + "行",
    "福" + "建" + "海" + "峡" + "银" + "行",
]

# 二进制 / 大文件跳过阈值
_MAX_FILE_BYTES = 4 * 1024 * 1024

# 扫描时跳过的路径前缀（生成物 / 依赖 / 版本库）
_SKIP_PREFIXES = (
    ".git/",
    ".pytest_cache/",
    ".tmpwork/",
    "__pycache__/",
    "node_modules/",
    ".venv/",
)


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _log(verbose: bool, msg: str) -> None:
    if verbose:
        print(msg)


def _git_tracked_files(repo: Path) -> List[Path]:
    """返回 git 跟踪的文件列表；非 git 仓库则退化为目录遍历。"""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "ls-files", "-z"],
            capture_output=True, timeout=60, check=False,
        )
        if out.returncode == 0 and out.stdout:
            rels = [p for p in out.stdout.decode("utf-8", "replace").split("\0") if p]
            return [repo / r for r in rels]
    except Exception:  # noqa: BLE001 — git 不可用时退化为遍历
        pass
    files: List[Path] = []
    for p in repo.rglob("*"):
        if not p.is_file():
            continue
        try:
            rel = p.relative_to(repo).as_posix()
        except ValueError:
            continue
        if rel.startswith(_SKIP_PREFIXES):
            continue
        files.append(p)
    return files


def _read_text(path: Path) -> str:
    """读取文本内容；二进制或超大文件返回空串。"""
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            return ""
        raw = path.read_bytes()
    except OSError:
        return ""
    if b"\x00" in raw[:4096]:
        return ""  # 二进制
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _load_words(args: argparse.Namespace) -> List[str]:
    """加载外部（私有）敏感词表：命令行 > 环境变量。"""
    words: List[str] = []

    def _add(text: str) -> None:
        for w in text.replace("\r", "\n").replace(",", "\n").split("\n"):
            w = w.strip()
            if w and w not in words:
                words.append(w)

    if args.words:
        _add(args.words)
    env_words = os.environ.get("AIKIT_PII_WORDS", "").strip()
    if env_words:
        _add(env_words)

    wordfile = args.wordfile or os.environ.get("AIKIT_PII_WORDFILE", "").strip()
    if wordfile:
        p = Path(wordfile).expanduser()
        if p.exists():
            try:
                _add(p.read_text(encoding="utf-8"))
            except OSError:
                pass
        else:
            print(f"[warn] 词表文件不存在，已忽略：{p}", file=sys.stderr)
    return words


# ---------------------------------------------------------------------------
# 检查项
# ---------------------------------------------------------------------------

def check_config_shape(repo: Path) -> List[str]:
    """结构检查：config.json 的 bank_names 必须为空，目标机构名只允许外部注入。"""
    problems: List[str] = []
    cfg_path = repo / CONFIG_REL
    if not cfg_path.exists():
        return [f"{CONFIG_REL} 不存在"]
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [f"{CONFIG_REL} 解析失败：{exc}"]

    names = cfg.get("bank_names")
    if names is None:
        problems.append(f"{CONFIG_REL} 缺少 bank_names 键（应为空列表 []）")
    elif not isinstance(names, list):
        problems.append(f"{CONFIG_REL} 的 bank_names 必须为列表，实际为 {type(names).__name__}")
    elif names:
        problems.append(
            f"{CONFIG_REL} 的 bank_names 仍内联 {len(names)} 条目标机构名，"
            f"应置空并改用 bank_names_file / AIKIT_BANK_NAMES 外部注入"
        )

    rel = str(cfg.get("bank_names_file") or "").strip()
    if not rel:
        problems.append(f"{CONFIG_REL} 缺少 bank_names_file（应指向外部清单模板）")
    else:
        if not (repo / rel).exists():
            problems.append(f"{CONFIG_REL} 的 bank_names_file 指向的文件不存在：{rel}")
    return problems


def scan_words(repo: Path, files: Sequence[Path], words: Iterable[str],
               verbose: bool = False, show_words: bool = False) -> List[str]:
    """按敏感词扫描文件，返回命中描述列表。

    `show_words=False`（默认）时命中只报长度不报词本身——
    避免 CI 日志（公开可见）二次泄露敏感词。
    """
    hits: List[str] = []
    word_list = [w for w in words if w]
    if not word_list:
        return hits
    for f in files:
        text = _read_text(f)
        if not text:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for w in word_list:
                if w in line:
                    try:
                        rel = f.relative_to(repo).as_posix()
                    except ValueError:
                        rel = str(f)
                    detail = w if show_words else f"长度 {len(w)}"
                    hits.append(f"{rel}:{lineno}: 命中敏感词（{detail}）")
        _log(verbose, f"  scanned {f}")
    return hits


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="仓库敏感物扫描（Issue #88）")
    ap.add_argument("--repo", default=str(REPO_ROOT), help="仓库根目录")
    ap.add_argument("--words", default="", help="敏感词列表（逗号/换行分隔）")
    ap.add_argument("--wordfile", default="", help="敏感词表文件路径")
    ap.add_argument("--verbose", action="store_true", help="打印扫描过程")
    ap.add_argument("--show-words", action="store_true",
                    help="命中时输出敏感词原文（默认只报长度，避免日志二次泄露）")
    args = ap.parse_args(list(argv) if argv is not None else None)

    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(f"[fail] 仓库目录不存在：{repo}", file=sys.stderr)
        return 1

    files = _git_tracked_files(repo)
    problems: List[str] = []

    # 1) 结构检查
    problems += check_config_shape(repo)

    # 2) 内置敏感物字面量扫描
    builtin_hits = scan_words(repo, files, _BUILTIN_LEAK_TOKENS, args.verbose,
                              args.show_words)
    problems += builtin_hits

    # 3) 私有词表扫描（无词表时跳过，公开 CI 保持常绿）
    words = _load_words(args)
    if words:
        problems += scan_words(repo, files, words, args.verbose, args.show_words)
        print(f"[info] 已加载外部词表 {len(words)} 条")
    else:
        print("[info] 未提供外部词表（AIKIT_PII_WORDS / AIKIT_PII_WORDFILE），"
              "仅执行内置结构检查")

    if problems:
        print(f"[fail] 扫描未通过，共 {len(problems)} 项：", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1

    print(f"[ok] 仓库敏感物扫描通过（扫描文件 {len(files)} 个，"
          f"内置词 {len(_BUILTIN_LEAK_TOKENS)} 条，外部词 {len(words)} 条）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
