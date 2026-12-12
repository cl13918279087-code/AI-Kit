#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# gen_sbom.py — 分发包 SBOM 生成器（CycloneDX 1.5 JSON，Issue #91）
# ---------------------------------------------------------------------------
# 【为什么需要】
#   Issue #91 指出：Release 只提供 zip + .sha256 + manifest，
#   「出现依赖漏洞（如 Pillow CVE）时，无法快速定位受影响范围（无 SBOM）」。
#   sha256 只能证明「传输未损坏」，不能回答「这个包里装了哪些第三方代码、
#   各是什么版本、有没有被公开披露过的漏洞」。
#
# 【产出】
#   CycloneDX 1.5 JSON：`bomFormat` / `specVersion` / `metadata` / `components`
#   / `dependencies`。组件来自 `requirements.lock.txt`（含每个制品的 sha256），
#   可被 trivy / grype / dependency-check / 内网合规扫描器直接消费。
#
# 用法：
#   python3 scripts/gen_sbom.py --package dist/doc-redact-1.6.0.zip \
#          --manifest dist/doc-redact-1.6.0.manifest.json \
#          --out dist/doc-redact-1.6.0.sbom.json
# ---------------------------------------------------------------------------

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

REPO = Path(__file__).resolve().parent.parent

_PIN = re.compile(r"^([A-Za-z0-9._-]+)==([^\s\\;]+)")
_HASH = re.compile(r"--hash=sha256:([0-9a-fA-F]{64})")


def parse_lock(text: str) -> List[dict]:
    """解析 lock 文件 → [{name, version, hashes[]}]。"""
    out: List[dict] = []
    cur: Optional[dict] = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _PIN.match(line)
        if m:
            cur = {"name": m.group(1), "version": m.group(2), "hashes": []}
            out.append(cur)
            continue
        hm = _HASH.search(line)
        if hm and cur is not None:
            cur["hashes"].append(hm.group(1).lower())
    return out


def _purl(name: str, version: str) -> str:
    """构造 PyPI 生态的 Package URL。"""
    return f"pkg:pypi/{name.lower().replace('_', '-')}@{version}"


def build_sbom(pkg_name: str, pkg_version: str,
               lock_text: str,
               package_manifest: Optional[dict] = None,
               extra_components: Optional[List[dict]] = None) -> dict:
    """组装 CycloneDX 1.5 JSON。"""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    root_ref = f"pkg:pypi/{pkg_name}@{pkg_version}"

    components: List[dict] = []
    for item in parse_lock(lock_text):
        comp = {
            "type": "library",
            "bom-ref": _purl(item["name"], item["version"]),
            "name": item["name"],
            "version": item["version"],
            "purl": _purl(item["name"], item["version"]),
            "scope": "required",
        }
        if item["hashes"]:
            comp["hashes"] = [{"alg": "SHA-256", "content": h}
                              for h in item["hashes"]]
        components.append(comp)

    for comp in (extra_components or []):
        components.append(comp)

    deps: List[dict] = [{"ref": root_ref, "dependsOn": [c["bom-ref"] for c in components]}]

    sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": now,
            "tools": [{
                "vendor": "AI-Kit",
                "name": "gen_sbom.py",
                "version": "1.0",
            }],
            "component": {
                "type": "application",
                "bom-ref": root_ref,
                "name": pkg_name,
                "version": pkg_version,
                "purl": root_ref,
            },
        },
        "components": components,
        "dependencies": deps,
    }

    if package_manifest:
        files = package_manifest.get("files") or []
        sbom["metadata"]["properties"] = [
            {"name": "doc-redact:package:file_count",
             "value": str(len(files))},
        ]
        if package_manifest.get("requirements_lock_sha256"):
            sbom["metadata"]["properties"].append({
                "name": "doc-redact:package:requirements_lock_sha256",
                "value": package_manifest["requirements_lock_sha256"],
            })
    return sbom


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成分发包 SBOM（CycloneDX 1.5）")
    ap.add_argument("--package", required=True, help="分发包 zip 路径")
    ap.add_argument("--manifest", default="", help="分发包 manifest.json 路径")
    ap.add_argument("--lock", default="requirements.lock.txt", help="依赖锁定文件")
    ap.add_argument("--out", default="", help="SBOM 输出路径")
    ap.add_argument("--name", default="doc-redact", help="包名")
    ap.add_argument("--version", default="", help="包版本（默认从包名推断）")
    args = ap.parse_args(argv)

    pkg = Path(args.package)
    if not pkg.exists():
        print(f"[fail] 分发包不存在：{pkg}", file=sys.stderr)
        return 1

    version = args.version
    if not version:
        m = re.search(r"doc-redact-(\d+\.\d+\.\d+)", pkg.name)
        version = m.group(1) if m else "0.0.0"

    lock_path = Path(args.lock)
    if not lock_path.is_absolute():
        lock_path = REPO / lock_path
    lock_text = lock_path.read_text(encoding="utf-8") if lock_path.exists() else ""

    pkg_manifest = None
    if args.manifest:
        mp = Path(args.manifest)
        if not mp.is_absolute():
            mp = REPO / mp
        if mp.exists():
            pkg_manifest = json.loads(mp.read_text(encoding="utf-8"))

    sbom = build_sbom(args.name, version, lock_text, pkg_manifest)

    out = Path(args.out) if args.out else pkg.with_suffix(".sbom.json")
    if not out.is_absolute():
        out = REPO / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(sbom, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(f"[完成] SBOM：{out}（{len(sbom['components'])} 个组件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
