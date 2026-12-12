#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# verify_release.py — 分发包发布校验器（Issue #91）
# ---------------------------------------------------------------------------
# 【为什么需要】
#   Issue #91：Release 仅提供 zip + .sha256 + manifest。
#   · sha256 只能证明「传输未损坏」，**不能证明「由谁构建」**——
#     仓库被接管后可以重发同结构的坏包；
#   · 没有 SBOM，依赖漏洞（如 Pillow CVE）出现时无法快速定位受影响范围；
#   · 没有 lock，无法回答「这台机器上的 1.6.0 与别人机器上的 1.6.0
#     是否同一依赖组合」。
#
# 【本脚本做什么】
#   按「下载 → 验签 → 校验 sha256 → 校验包内逐文件哈希 → 校验 lock →
#   校验 SBOM」的顺序做**一次性的完整装载前校验**，输出可读结论。
#   任一**硬性**环节不通过即返回非 0 —— 内网装载流水线据此阻断。
#
# 【硬性 vs 提示】
#   硬性（FAIL，非 0）：sha256 不符、包内文件哈希不符、lock 不符、
#                        签名验不过（提供了 .sig 时）。
#   提示（WARN，仍可 0）：未提供签名、SBOM 缺失、lock 未随包分发。
#
# 用法：
#   # 本地包校验
#   python3 scripts/verify_release.py --package dist/doc-redact-1.6.0.zip
#
#   # 下载 + 验签 + 全量校验
#   python3 scripts/verify_release.py --url https://.../doc-redact-1.6.0.zip \
#          --sig doc-redact-1.6.0.zip.sig --public-key maintainer.asc
#
#   # 校验内网镜像（离线）
#   python3 scripts/verify_release.py --package /mnt/iso/doc-redact-1.6.0.zip \
#          --sha256 doc-redact-1.6.0.zip.sha256
# ---------------------------------------------------------------------------

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import List, Optional, Tuple

REPO = Path(__file__).resolve().parent.parent

STATUS_OK = "OK"
STATUS_WARN = "WARN"
STATUS_FAIL = "FAIL"


class Report:
    def __init__(self) -> None:
        self.items: List[Tuple[str, str, str]] = []

    def add(self, name: str, status: str, detail: str = "") -> None:
        self.items.append((name, status, detail))

    @property
    def failed(self) -> bool:
        return any(s == STATUS_FAIL for _n, s, _d in self.items)

    @property
    def warned(self) -> bool:
        return any(s == STATUS_WARN for _n, s, _d in self.items)

    def render(self) -> str:
        icon = {STATUS_OK: "✅", STATUS_WARN: "⚠️ ", STATUS_FAIL: "❌"}
        lines = ["分发包发布校验（Issue #91）", "=" * 52]
        for name, status, detail in self.items:
            lines.append(f"  {icon.get(status, '·')} {name}"
                         + (f" — {detail}" if detail else ""))
        lines.append("=" * 52)
        if self.failed:
            lines.append("结论：❌ 校验未通过，禁止装载")
        elif self.warned:
            lines.append("结论：⚠️ 存在提示项，装载前须人工确认")
        else:
            lines.append("结论：✅ 校验通过，可装载")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_sha256_file(path: Path) -> Optional[str]:
    """从 `sha256sum` 格式文件中取出期望摘要。"""
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            if parts:
                return parts[0].lower()
    except OSError:
        return None
    return None


def download(url: str, dest: Path, timeout: int = 120) -> None:
    """下载文件（走系统代理）。"""
    req = urllib.request.Request(
        url, headers={"User-Agent": "doc-redact-verify/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, \
            open(dest, "wb") as f:
        shutil.copyfileobj(resp, f)


# ---------------------------------------------------------------------------
# 校验环节
# ---------------------------------------------------------------------------

def check_sha256(pkg: Path, sha_file: Optional[Path], rep: Report) -> str:
    """校验分发包 sha256。"""
    actual = sha256_file(pkg)
    if not sha_file:
        rep.add("分发包 sha256", STATUS_WARN,
                f"未提供 .sha256 文件（当前摘要 {actual[:16]}…）")
        return actual
    if not sha_file.exists():
        rep.add("分发包 sha256", STATUS_WARN, f"sha256 文件不存在：{sha_file}")
        return actual
    expected = parse_sha256_file(sha_file)
    if not expected:
        rep.add("分发包 sha256", STATUS_FAIL, f"无法解析 sha256 文件：{sha_file}")
        return actual
    if expected != actual:
        rep.add("分发包 sha256", STATUS_FAIL,
                f"摘要不一致：期望 {expected[:16]}… 实际 {actual[:16]}…")
        return actual
    rep.add("分发包 sha256", STATUS_OK, f"{actual[:16]}… 与 .sha256 一致")
    return actual


def check_signature(pkg: Path, sig: Optional[Path], pubkey: Optional[Path],
                    rep: Report) -> None:
    """GPG 分离签名验签。"""
    if not sig:
        rep.add("发布者签名", STATUS_WARN,
                "未提供 .sig —— 只能证明「传输未损坏」，不能证明「由谁构建」")
        return
    if not sig.exists():
        rep.add("发布者签名", STATUS_FAIL, f"签名文件不存在：{sig}")
        return
    if not pubkey:
        rep.add("发布者签名", STATUS_WARN,
                "已提供 .sig 但未提供公钥，无法验签")
        return
    if not pubkey.exists():
        rep.add("发布者签名", STATUS_FAIL, f"公钥文件不存在：{pubkey}")
        return
    if not shutil.which("gpg"):
        rep.add("发布者签名", STATUS_WARN, "本机无 gpg，无法验签")
        return
    cmd = ["gpg", "--batch", "--verify", str(sig), str(pkg)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        rep.add("发布者签名", STATUS_OK, "GPG 签名验证通过")
    else:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        rep.add("发布者签名", STATUS_FAIL,
                "GPG 签名验证失败：" + (detail[-1] if detail else "未知原因"))


def check_manifest_files(pkg: Path, rep: Report) -> Optional[dict]:
    """校验包内逐文件 sha256 与 manifest 一致。

    【manifest 从哪来】
    Issue #91 起，manifest **同时**存在于两处：
      · 包内 `manifest.json` —— 随包分发，收包方只有 zip 也能核对
        （这是关键：内网镜像常常只同步 zip，包外 manifest 留在开发侧）；
      · 包外 `<pkg>.manifest.json` —— 构建方侧留存，多带一个 package_sha256。
    优先用包内的，包外仅作为显式覆盖（`--manifest`）。
    """
    manifest_name = None
    with zipfile.ZipFile(pkg) as zf:
        names = zf.namelist()
        for candidate in ("manifest.json",):
            if candidate in names:
                manifest_name = candidate
                break
        else:
            for name in names:
                if name.endswith(".manifest.json") and not name.endswith("/"):
                    manifest_name = name
                    break
    if not manifest_name:
        rep.add("包内逐文件哈希", STATUS_WARN, "包内未找到 manifest.json")
        return None
    with zipfile.ZipFile(pkg) as zf:
        manifest = json.loads(zf.read(manifest_name).decode("utf-8"))
        files = manifest.get("files") or []
        names = set(zf.namelist())
        missing: List[str] = []
        mismatch: List[str] = []
        corrupt: List[str] = []
        for item in files:
            rel = item.get("path")
            expect = (item.get("sha256") or "").lower()
            if not rel or rel not in names:
                missing.append(rel or "?")
                continue
            try:
                actual = sha256_bytes(zf.read(rel))
            except Exception as exc:  # noqa: BLE001
                # CRC 校验失败 = 内容已被篡改（zip 自身的完整性检查先炸了）
                corrupt.append(f"{rel}（{type(exc).__name__}）")
                continue
            if expect and actual != expect:
                mismatch.append(rel)
    if missing or mismatch or corrupt:
        parts = []
        if missing:
            parts.append(f"缺失 {len(missing)} 个")
        if mismatch:
            parts.append(f"哈希不符 {len(mismatch)} 个")
        if corrupt:
            parts.append(f"内容损坏 {len(corrupt)} 个")
        sample = ", ".join((missing + mismatch + corrupt)[:3])
        rep.add("包内逐文件哈希", STATUS_FAIL,
                " / ".join(parts) + (f"（如 {sample}）" if sample else ""))
        return manifest
    rep.add("包内逐文件哈希", STATUS_OK, f"{len(files)} 个文件全部一致")
    return manifest


def check_lock(pkg: Path, manifest: Optional[dict], lock: Optional[Path],
               rep: Report) -> None:
    """校验 manifest 记录的 lock 摘要与当前 lock 文件一致。"""
    if not manifest:
        rep.add("依赖锁定一致性", STATUS_WARN, "无 manifest，跳过")
        return
    recorded = (manifest.get("requirements_lock_sha256") or "").lower()
    if not recorded:
        rep.add("依赖锁定一致性", STATUS_WARN,
                "manifest 未记录 requirements_lock_sha256")
        return
    if not lock or not lock.exists():
        rep.add("依赖锁定一致性", STATUS_WARN,
                f"未提供 lock 文件（manifest 记录 {recorded[:16]}…）")
        return
    actual = sha256_file(lock).lower()
    if actual != recorded:
        rep.add("依赖锁定一致性", STATUS_FAIL,
                f"lock 摘要不一致：包内记录 {recorded[:16]}… 当前 {actual[:16]}…")
        return
    rep.add("依赖锁定一致性", STATUS_OK, "lock 与分发包记录一致")


def check_sbom(sbom: Optional[Path], rep: Report) -> None:
    """校验 SBOM 存在性与基本结构。"""
    if not sbom:
        rep.add("SBOM", STATUS_WARN, "未提供 SBOM —— 依赖漏洞无法快速定位影响范围")
        return
    if not sbom.exists():
        rep.add("SBOM", STATUS_FAIL, f"SBOM 文件不存在：{sbom}")
        return
    try:
        data = json.loads(sbom.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        rep.add("SBOM", STATUS_FAIL, f"SBOM 解析失败：{exc}")
        return
    if data.get("bomFormat") != "CycloneDX":
        rep.add("SBOM", STATUS_FAIL, f"bomFormat 非 CycloneDX：{data.get('bomFormat')}")
        return
    comps = data.get("components") or []
    if not comps:
        rep.add("SBOM", STATUS_WARN, "CycloneDX 结构正确但组件清单为空")
        return
    rep.add("SBOM", STATUS_OK, f"CycloneDX {data.get('specVersion')}，"
                               f"{len(comps)} 个组件")


def check_build_env(manifest: Optional[dict], rep: Report) -> None:
    """检查 manifest 是否记录构建环境（可复现构建的前提之一）。"""
    if not manifest:
        rep.add("构建环境记录", STATUS_WARN, "无 manifest，跳过")
        return
    env = manifest.get("build_env") or {}
    if not env:
        rep.add("构建环境记录", STATUS_WARN, "manifest 未记录 build_env")
        return
    rep.add("构建环境记录", STATUS_OK,
            f"Python {env.get('python_version', '?')}，"
            f"{len(env.get('dependencies') or {})} 个依赖版本")


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="分发包发布校验（Issue #91）")
    ap.add_argument("--package", default="", help="本地分发包路径")
    ap.add_argument("--url", default="", help="分发包下载地址（下载模式）")
    ap.add_argument("--sha256", default="", help=".sha256 文件路径")
    ap.add_argument("--sig", default="", help="GPG 分离签名文件路径")
    ap.add_argument("--public-key", default="", help="验签公钥（.asc）路径")
    ap.add_argument("--manifest", default="", help="包外 manifest.json 路径")
    ap.add_argument("--sbom", default="", help="SBOM（CycloneDX JSON）路径")
    ap.add_argument("--lock", default="", help="依赖锁定文件路径")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出结论")
    args = ap.parse_args(argv)

    if not args.package and not args.url:
        print("[错误] 需指定 --package 或 --url", file=sys.stderr)
        return 2

    tmpdir: Optional[str] = None
    try:
        if args.url:
            tmpdir = tempfile.mkdtemp(prefix="verify_release_")
            pkg = Path(tmpdir) / Path(args.url).name
            try:
                download(args.url, pkg)
            except Exception as exc:  # noqa: BLE001
                print(f"[错误] 下载失败：{exc}", file=sys.stderr)
                return 2
        else:
            pkg = Path(args.package)
            if not pkg.exists():
                print(f"[错误] 分发包不存在：{pkg}", file=sys.stderr)
                return 2

        def _p(v: str) -> Optional[Path]:
            return Path(v) if v else None

        rep = Report()
        check_sha256(pkg, _p(args.sha256), rep)
        check_signature(pkg, _p(args.sig), _p(args.public_key), rep)
        manifest = check_manifest_files(pkg, rep)
        if args.manifest:
            mp = Path(args.manifest)
            if mp.exists():
                manifest = json.loads(mp.read_text(encoding="utf-8"))
        lock = Path(args.lock) if args.lock else (REPO / "requirements.lock.txt")
        check_lock(pkg, manifest, lock, rep)
        check_sbom(_p(args.sbom), rep)
        check_build_env(manifest, rep)

        if args.json:
            print(json.dumps({
                "package": str(pkg),
                "checks": [{"name": n, "status": s, "detail": d}
                           for n, s, d in rep.items],
                "passed": not rep.failed,
            }, ensure_ascii=False, indent=2))
        else:
            print(rep.render())
        return 1 if rep.failed else 0
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
