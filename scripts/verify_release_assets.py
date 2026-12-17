#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# verify_release_assets.py — Release 资产一致性校验器 / Release 说明生成器
# ---------------------------------------------------------------------------
# 【为什么需要】（Issue #99）
#   v1.6.1 的 Release 说明列出 5 类资产，其中含 GPG 分离签名
#   `doc-redact-*.zip.sig`，并在「内网装载前必做校验」里给出
#   `--sig doc-redact-*.zip.sig` 的校验命令。
#
#   但实际 Release 只有 4 个资产：
#     doc-redact-1.6.1.zip / .zip.sha256 / .manifest.json / .sbom.json
#   ——**没有 .sig**。原因是维护者未配置仓库 Secret
#   `RELEASE_GPG_PRIVATE_KEY`，release.yml 的签名步骤按条件跳过。
#
#   后果：
#   · 说明承诺的资产不存在 → 按说明做验收必然失败（校验命令不可执行）；
#   · 说明与实际产物不一致 → 使用者无法判断「该下几个文件」。
#
#   本脚本把「资产表」从**人手写的固定文本**改为**按实际产物生成**，
#   并在发布流水线上做一次**双向一致性校验**：
#     · 说明里写了、产物里没有 → FAIL（#99 的核心场景：.sig）
#     · 产物里有、说明里没写 → FAIL（防止新产物漏登记）
#     · 校验命令引用的文件不存在 → FAIL（命令不可执行）
#   任一 FAIL 即返回非 0，发布流水线据此中止。
#
# 【用法】
#   # ① 生成与实际产物一致的 Release 说明
#   python3 scripts/verify_release_assets.py \
#       --dist dist --generate dist/RELEASE_NOTES.md --version 1.6.1
#
#   # ② 校验说明与实际资产一致（CI 门禁）
#   python3 scripts/verify_release_assets.py \
#       --dist dist --body dist/RELEASE_NOTES.md
#
#   # ③ 只校验产物集（不看说明）
#   python3 scripts/verify_release_assets.py --dist dist
# ---------------------------------------------------------------------------

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

#: 必选资产（分发包本体 + 摘要 + 清单 + SBOM）——缺任一即发布失败
REQUIRED_PATTERNS = [
    "doc-redact-*.zip",
    "doc-redact-*.zip.sha256",
    "doc-redact-*.manifest.json",
    "doc-redact-*.sbom.json",
]

#: 可选资产（有则登记、无则不写进说明）
OPTIONAL_PATTERNS = [
    "doc-redact-*.zip.sig",
]

#: 生成/校验时忽略的文件（非分发资产）
IGNORED_NAMES = {"RELEASE_NOTES.md"}

#: 说明中资产表的「用途」说明（按后缀匹配）
_ASSET_PURPOSE = [
    (".zip.sha256", "传输完整性摘要"),
    (".zip.sig", "GPG 分离签名（证明构建者身份）"),
    (".sbom.json", "CycloneDX 1.5 SBOM（依赖清单，供漏洞扫描）"),
    (".manifest.json", "包清单（含依赖锁定摘要与构建环境）"),
    (".zip", "分发包本体"),
]

#: 说明中「资产表」行 → 提取第一列 code-span
_ASSET_ROW_RE = re.compile(r"^\|\s*`([^`]+)`\s*\|", re.M)

#: 校验命令中的 `--flag <file>` 形式
_CMD_FLAG_FILE_RE = re.compile(
    r"--(sig|sha256|sbom|manifest|package|lock)\s+(\S+)"
)

#: 校验命令中指向**仓库文件**而非 dist 资产的参数——
#: 这些文件不随 Release 分发（如 lock 文件需内网侧自行获取），
#: 不能用 dist 资产集去核对，否则必然误报「引用了不存在的资产」。
_NON_ASSET_CMD_FLAGS = {"lock"}


class Result:
    """校验结论收集器。"""

    def __init__(self) -> None:
        self.items: List[Tuple[str, str, str]] = []

    def ok(self, name: str, detail: str) -> None:
        self.items.append((name, "OK", detail))

    def warn(self, name: str, detail: str) -> None:
        self.items.append((name, "WARN", detail))

    def fail(self, name: str, detail: str) -> None:
        self.items.append((name, "FAIL", detail))

    @property
    def failed(self) -> bool:
        return any(s == "FAIL" for _, s, _ in self.items)

    def render(self) -> str:
        lines = []
        for name, status, detail in self.items:
            mark = {"OK": "[ OK ]", "WARN": "[WARN]", "FAIL": "[FAIL]"}[status]
            lines.append(f"{mark} {name}：{detail}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 产物枚举
# ---------------------------------------------------------------------------

def list_assets(dist: Path) -> List[str]:
    """列出 dist 下属于「分发资产」的文件名（排序）。"""
    if not dist.is_dir():
        return []
    out = []
    for p in sorted(dist.iterdir()):
        if not p.is_file():
            continue
        if p.name in IGNORED_NAMES:
            continue
        if p.name.startswith("doc-redact-"):
            out.append(p.name)
    return out


def match_assets(assets: List[str], pattern: str) -> List[str]:
    """按 glob 匹配实际产物。"""
    return [a for a in assets if fnmatch.fnmatch(a, pattern)]


def _purpose_for(name: str) -> str:
    for suffix, purpose in _ASSET_PURPOSE:
        if name.endswith(suffix):
            return purpose
    return "分发资产"


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def check_required(assets: List[str], res: Result) -> None:
    """必选资产是否齐全。"""
    for pattern in REQUIRED_PATTERNS:
        hits = match_assets(assets, pattern)
        if not hits:
            res.fail("必选资产缺失", f"未产出匹配 {pattern} 的文件")
        else:
            res.ok("必选资产", f"{pattern} → {', '.join(hits)}")


def check_body_matches_assets(body: str, assets: List[str],
                              res: Result) -> None:
    """说明中的资产表须与实际产物**双向**一致。"""
    declared = _ASSET_ROW_RE.findall(body)
    if not declared:
        res.fail("说明资产表", "未在说明中解析到资产表（形如 `| \\`doc-redact-*.zip\\` | 说明 |`）")
        return

    # ① 说明写了、产物没有
    missing = []
    for d in declared:
        if not match_assets(assets, d):
            missing.append(d)
    if missing:
        res.fail("说明承诺但未产出",
                 "、".join(missing)
                 + "（说明与实际产物不一致，按说明验收必然失败）")
    else:
        res.ok("说明→产物", f"说明中 {len(declared)} 项资产均已产出")

    # ② 产物有、说明没写
    unlisted = []
    for a in assets:
        if not any(fnmatch.fnmatch(a, d) for d in declared):
            unlisted.append(a)
    if unlisted:
        res.fail("产物未登记",
                 "、".join(unlisted) + "（产物已生成但说明未列出，资产表不完整）")
    else:
        res.ok("产物→说明", f"实际 {len(assets)} 项资产均已在说明中登记")


def check_command_executable(body: str, assets: List[str],
                             res: Result) -> None:
    """校验命令引用的**分发资产**必须真实存在（否则命令不可执行）。"""
    refs = _CMD_FLAG_FILE_RE.findall(body)
    if not refs:
        res.warn("校验命令", "说明中未解析到 --flag <file> 形式的校验命令")
        return
    bad = []
    checked = 0
    for flag, value in refs:
        # 指向仓库文件的参数（如 --lock）不随 Release 分发，跳过
        if flag in _NON_ASSET_CMD_FLAGS:
            continue
        checked += 1
        base = Path(value).name
        # 通配符按模式匹配；具体文件名按精确名匹配
        if any(ch in base for ch in "*?["):
            hit = match_assets(assets, base)
        else:
            hit = [a for a in assets if a == base]
        if not hit:
            bad.append(f"--{flag} {value}")
    if bad:
        res.fail("校验命令不可执行",
                 "以下命令引用了不存在的资产：" + "、".join(bad))
    else:
        res.ok("校验命令", f"{checked} 处引用的分发资产均存在")


# ---------------------------------------------------------------------------
# Release 说明生成
# ---------------------------------------------------------------------------

def generate_body(version: str, assets: List[str]) -> str:
    """按**实际产物**生成 Release 说明（资产表与校验命令均动态产出）。"""
    table_rows = []
    for a in assets:
        table_rows.append(f"| `{a}` | {_purpose_for(a)} |")

    # 校验命令：按实际存在的资产拼装参数
    cmd_flags = []
    if match_assets(assets, "doc-redact-*.zip"):
        cmd_flags.append("  --package doc-redact-{}.zip \\".format(version))
    if match_assets(assets, "doc-redact-*.zip.sha256"):
        cmd_flags.append("  --sha256  doc-redact-{}.zip.sha256 \\".format(version))
    if match_assets(assets, "doc-redact-*.zip.sig"):
        cmd_flags.append("  --sig     doc-redact-{}.zip.sig \\".format(version))
        cmd_flags.append("  --public-key release-public.asc \\")
    if match_assets(assets, "doc-redact-*.sbom.json"):
        cmd_flags.append("  --sbom    doc-redact-{}.sbom.json \\".format(version))
    cmd_flags.append("  --manifest doc-redact-{}.manifest.json \\".format(version))
    cmd_flags.append("  --lock    requirements.lock.txt")
    cmd = "\n".join(cmd_flags)

    signed = "是" if match_assets(assets, "doc-redact-*.zip.sig") else "否"
    sign_note = (
        "本次发布**含 GPG 分离签名**，可用 `--sig` + `--public-key` 验证构建者身份。"
        if signed == "是" else
        "本次发布**未产出 GPG 分离签名**（未配置仓库 Secret "
        "`RELEASE_GPG_PRIVATE_KEY`）——本包只能校验「传输未损坏」"
        "（sha256），**无法确认构建者身份**，内网侧按此口径评估。"
    )

    return f"""## doc-redact 发布包

| 文件 | 用途 |
|------|------|
{chr(10).join(table_rows)}

> 资产表由 `scripts/verify_release_assets.py` 按**本次构建的实际产物**生成，
> 并在发布流水线上做双向一致性校验（说明 ↔ 产物）——不会再次出现
> 「说明承诺了不存在的资产」。

### 构建者签名

{sign_note}

### 内网装载前必做校验

```bash
python scripts/verify_release.py \\
{cmd}
```

校验不通过（退出码非 0）**禁止装载**。

### 依赖安装（强制哈希）

```bash
pip install --require-hashes -r requirements.lock.txt
```
"""


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Release 资产一致性校验 / Release 说明生成（Issue #99）")
    ap.add_argument("--dist", required=True, help="构建产物目录（dist/）")
    ap.add_argument("--body", default="", help="Release 说明文件路径（校验模式）")
    ap.add_argument("--generate", default="", help="生成 Release 说明到该路径")
    ap.add_argument("--version", default="", help="包版本号（生成模式需要）")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出结论")
    args = ap.parse_args(argv)

    dist = Path(args.dist)
    if not dist.is_dir():
        print(f"[错误] 产物目录不存在：{dist}", file=sys.stderr)
        return 2

    assets = list_assets(dist)
    if not assets:
        print(f"[错误] 产物目录内没有分发资产：{dist}", file=sys.stderr)
        return 2

    # ---- 生成模式 ----
    if args.generate:
        version = args.version
        if not version:
            version = _version_from_assets(assets)
        if not version:
            print("[错误] 无法推断包版本，请显式指定 --version",
                  file=sys.stderr)
            return 2
        body = generate_body(version, assets)
        out = Path(args.generate)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(body, encoding="utf-8")
        print(f"[完成] Release 说明已生成：{out}（{len(assets)} 项资产）")

    # ---- 校验模式 ----
    res = Result()
    check_required(assets, res)

    body_text = ""
    if args.body:
        bp = Path(args.body)
        if not bp.exists():
            res.fail("Release 说明", f"文件不存在：{bp}")
        else:
            body_text = bp.read_text(encoding="utf-8")
            check_body_matches_assets(body_text, assets, res)
            check_command_executable(body_text, assets, res)
    else:
        res.warn("Release 说明", "未提供 --body，跳过说明↔产物一致性校验")

    if args.json:
        print(json.dumps({
            "dist": str(dist),
            "assets": assets,
            "checks": [{"name": n, "status": s, "detail": d}
                       for n, s, d in res.items],
            "passed": not res.failed,
        }, ensure_ascii=False, indent=2))
    else:
        print(res.render())

    return 1 if res.failed else 0


def _version_from_assets(assets: List[str]) -> Optional[str]:
    """从资产名推断包版本（doc-redact-1.6.1.zip → 1.6.1）。"""
    for a in assets:
        m = re.match(r"doc-redact-(\d+(?:\.\d+)*)\.zip$", a)
        if m:
            return m.group(1)
    return None


if __name__ == "__main__":
    sys.exit(main())
