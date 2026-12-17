#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Issue #99 回归：Release 资产一致性校验 + 版本语义双轨

【Issue #99 原文要点】
  ① Release 说明承诺的 `.sig` 签名资产实际不存在
     （v1.6.0 / v1.6.1 的资产只有 zip + sha256 + manifest + sbom，
      根因是仓库未配置 Secret `RELEASE_GPG_PRIVATE_KEY`，
      release.yml 的签名步骤按条件跳过，而说明是**手写固定文本**）；
  ② 包内 `ruleset_version`（1.6.0）与包版本（1.6.1）不一致，
     易被误读为版本串号。

【本文件覆盖】
  ① verify_release_assets.py 的双向一致性校验：
     - 说明承诺了产物没有的资产 → FAIL（#99 的核心场景：.sig）
     - 产物有而说明未登记 → FAIL
     - 校验命令引用了不存在的资产 → FAIL（命令不可执行）
     - 必选资产缺失 → FAIL
     - 按实际产物生成的说明 → 全 OK
     - 生成模式产出的说明自带「未产出签名」的据实说明，不出现 .sig
  ② 版本语义双轨：
     - manifest 同时含 version / ruleset_version / version_semantics
     - 包内 BUILD_INFO.json 含 package_version（此前为空字符串）
     - version_semantics 明示「两者不必相等」
  ③ 流水线接线：release.yml 调用 verify_release_assets.py 且用 body_path

运行：python3 -m pytest -q tests/test_issue99_release_asset_consistency.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))

import verify_release_assets as vra  # noqa: E402


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------

VERSION = "9.9.9"


def _make_dist(tmp: Path, *, with_sig: bool = False,
               omit: tuple = (), extra: tuple = ()) -> Path:
    """构造一个 dist/ 目录，模拟某次 Release 的实际产物。"""
    dist = tmp / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    names = [
        f"doc-redact-{VERSION}.zip",
        f"doc-redact-{VERSION}.zip.sha256",
        f"doc-redact-{VERSION}.manifest.json",
        f"doc-redact-{VERSION}.sbom.json",
    ]
    if with_sig:
        names.append(f"doc-redact-{VERSION}.zip.sig")
    for n in omit:
        names = [x for x in names if not x.endswith(n)]
    for n in names:
        (dist / n).write_text("x", encoding="utf-8")
    for n in extra:
        (dist / n).write_text("x", encoding="utf-8")
    return dist


def _run_cli(*args) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "verify_release_assets.py"),
         *[str(a) for a in args]],
        capture_output=True, text=True, cwd=str(REPO),
    )


# ---------------------------------------------------------------------------
# ① 双向一致性校验
# ---------------------------------------------------------------------------

def test_required_assets_missing_fails():
    """必选资产缺失 → FAIL。"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dist = _make_dist(tmp, omit=(".sbom.json",))
        r = _run_cli("--dist", dist)
        assert r.returncode == 1, f"应返回 1，实际 {r.returncode}\n{r.stdout}"
        assert "必选资产缺失" in r.stdout, r.stdout


def test_body_promises_missing_sig_fails():
    """#99 核心场景：说明承诺 `.sig` 但产物没有 → FAIL。"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dist = _make_dist(tmp, with_sig=False)
        body = tmp / "RELEASE_NOTES.md"
        body.write_text(
            "| 文件 | 用途 |\n"
            "|------|------|\n"
            f"| `doc-redact-{VERSION}.zip` | 分发包本体 |\n"
            f"| `doc-redact-{VERSION}.zip.sha256` | 传输完整性摘要 |\n"
            f"| `doc-redact-{VERSION}.manifest.json` | 包清单 |\n"
            f"| `doc-redact-{VERSION}.sbom.json` | SBOM |\n"
            f"| `doc-redact-{VERSION}.zip.sig` | GPG 分离签名 |\n"
            "\n```bash\npython scripts/verify_release.py \\\n"
            f"  --package doc-redact-{VERSION}.zip \\\n"
            f"  --sig     doc-redact-{VERSION}.zip.sig \\\n"
            "```\n",
            encoding="utf-8")
        r = _run_cli("--dist", dist, "--body", body)
        assert r.returncode == 1, f"应返回 1，实际 {r.returncode}\n{r.stdout}"
        assert "说明承诺但未产出" in r.stdout, r.stdout
        assert "校验命令不可执行" in r.stdout, r.stdout


def test_asset_present_but_not_listed_fails():
    """产物有而说明未登记 → FAIL（防止新产物漏登记）。"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dist = _make_dist(tmp, with_sig=True)
        body = tmp / "RELEASE_NOTES.md"
        body.write_text(
            "| 文件 | 用途 |\n"
            "|------|------|\n"
            f"| `doc-redact-{VERSION}.zip` | 分发包本体 |\n"
            f"| `doc-redact-{VERSION}.zip.sha256` | 传输完整性摘要 |\n"
            f"| `doc-redact-{VERSION}.manifest.json` | 包清单 |\n"
            f"| `doc-redact-{VERSION}.sbom.json` | SBOM |\n",
            encoding="utf-8")
        r = _run_cli("--dist", dist, "--body", body)
        assert r.returncode == 1, f"应返回 1，实际 {r.returncode}\n{r.stdout}"
        assert "产物未登记" in r.stdout, r.stdout


def test_command_referencing_missing_asset_fails():
    """说明里的校验命令引用了不存在的资产 → FAIL（命令不可执行）。"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dist = _make_dist(tmp, with_sig=False)
        body = tmp / "RELEASE_NOTES.md"
        body.write_text(
            "| 文件 | 用途 |\n"
            "|------|------|\n"
            f"| `doc-redact-{VERSION}.zip` | 分发包本体 |\n"
            f"| `doc-redact-{VERSION}.zip.sha256` | 传输完整性摘要 |\n"
            f"| `doc-redact-{VERSION}.manifest.json` | 包清单 |\n"
            f"| `doc-redact-{VERSION}.sbom.json` | SBOM |\n"
            "\n```bash\npython scripts/verify_release.py \\\n"
            f"  --package doc-redact-{VERSION}.zip \\\n"
            f"  --sha256  doc-redact-{VERSION}.zip.sha256 \\\n"
            f"  --sig     doc-redact-{VERSION}.zip.sig \\\n"
            "```\n",
            encoding="utf-8")
        r = _run_cli("--dist", dist, "--body", body)
        assert r.returncode == 1, f"应返回 1，实际 {r.returncode}\n{r.stdout}"
        assert "校验命令不可执行" in r.stdout, r.stdout


def test_lock_flag_is_not_treated_as_asset():
    """--lock 指向仓库文件，不随 Release 分发，不得误报。"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dist = _make_dist(tmp, with_sig=False)
        body = tmp / "RELEASE_NOTES.md"
        body.write_text(
            "| 文件 | 用途 |\n"
            "|------|------|\n"
            f"| `doc-redact-{VERSION}.zip` | 分发包本体 |\n"
            f"| `doc-redact-{VERSION}.zip.sha256` | 传输完整性摘要 |\n"
            f"| `doc-redact-{VERSION}.manifest.json` | 包清单 |\n"
            f"| `doc-redact-{VERSION}.sbom.json` | SBOM |\n"
            "\n```bash\npython scripts/verify_release.py \\\n"
            f"  --package doc-redact-{VERSION}.zip \\\n"
            f"  --sha256  doc-redact-{VERSION}.zip.sha256 \\\n"
            "  --lock    requirements.lock.txt\n"
            "```\n",
            encoding="utf-8")
        r = _run_cli("--dist", dist, "--body", body)
        assert r.returncode == 0, f"应通过，实际 {r.returncode}\n{r.stdout}"


def test_generated_body_matches_actual_assets():
    """按实际产物生成的说明 → 校验全通过。"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dist = _make_dist(tmp, with_sig=True)
        body = tmp / "RELEASE_NOTES.md"
        gen = _run_cli("--dist", dist, "--generate", body, "--version", VERSION)
        assert gen.returncode == 0, gen.stdout + gen.stderr
        r = _run_cli("--dist", dist, "--body", body)
        assert r.returncode == 0, f"应通过，实际 {r.returncode}\n{r.stdout}"


def test_generated_body_without_sig_mentions_no_signature():
    """未产出签名时，说明不得出现 .sig 行，并据实说明「无法确认构建者身份」。"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dist = _make_dist(tmp, with_sig=False)
        body = tmp / "RELEASE_NOTES.md"
        gen = _run_cli("--dist", dist, "--generate", body, "--version", VERSION)
        assert gen.returncode == 0, gen.stdout + gen.stderr
        text = body.read_text(encoding="utf-8")
        assert ".zip.sig" not in text, "未产出签名时说明不应出现 .sig"
        assert "--sig" not in text, "未产出签名时校验命令不应带 --sig"
        assert "RELEASE_GPG_PRIVATE_KEY" in text, text
        # 生成产物本身必须可校验通过
        r = _run_cli("--dist", dist, "--body", body)
        assert r.returncode == 0, f"应通过，实际 {r.returncode}\n{r.stdout}"


def test_generated_body_with_sig_has_sig_flag():
    """产出签名时，说明应带 --sig 与 --public-key。"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dist = _make_dist(tmp, with_sig=True)
        body = tmp / "RELEASE_NOTES.md"
        gen = _run_cli("--dist", dist, "--generate", body, "--version", VERSION)
        assert gen.returncode == 0, gen.stdout + gen.stderr
        text = body.read_text(encoding="utf-8")
        assert "--sig" in text and "--public-key" in text, text


def test_generate_ignores_release_notes_itself():
    """生成产物 RELEASE_NOTES.md 不得被当成资产（否则自指导致误报）。"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dist = _make_dist(tmp, with_sig=True)
        body = tmp / "RELEASE_NOTES.md"
        gen = _run_cli("--dist", dist, "--generate", body, "--version", VERSION)
        assert gen.returncode == 0, gen.stdout + gen.stderr
        r = _run_cli("--dist", dist, "--body", body)
        assert r.returncode == 0, f"应通过，实际 {r.returncode}\n{r.stdout}"
        assert "RELEASE_NOTES.md" not in vra.list_assets(dist)


def test_json_output_reports_failure():
    """--json 输出应含 passed=false 与失败项。"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dist = _make_dist(tmp, omit=(".sbom.json",))
        r = _run_cli("--dist", dist, "--json")
        assert r.returncode == 1
        data = json.loads(r.stdout)
        assert data["passed"] is False
        assert any(c["status"] == "FAIL" for c in data["checks"])


def test_empty_dist_returns_error_code():
    """空产物目录 → 参数级错误（退出码 2），不是 FAIL。"""
    with tempfile.TemporaryDirectory() as td:
        dist = Path(td) / "dist"
        dist.mkdir()
        r = _run_cli("--dist", dist)
        assert r.returncode == 2, r.stdout + r.stderr


# ---------------------------------------------------------------------------
# ② 版本语义双轨
# ---------------------------------------------------------------------------

def test_manifest_contains_version_semantics_block():
    """manifest 同时携带 version / ruleset_version / version_semantics。"""
    src = (SCRIPTS / "build_package.py").read_text(encoding="utf-8")
    assert '"version_semantics"' in src, "manifest 缺 version_semantics"
    assert '"ruleset_version"' in src, "manifest 缺 ruleset_version"


def test_version_semantics_declares_not_required_equal():
    """version_semantics 必须明示「两者不必相等」。"""
    src = (SCRIPTS / "build_package.py").read_text(encoding="utf-8")
    m = re.search(r'"version_semantics"\s*:\s*\{(.*?)\n\s*\}', src, re.S)
    assert m, "未找到 version_semantics 字典"
    block = m.group(1)
    assert "relation" in block, "version_semantics 缺 relation 说明"
    assert "不必相等" in block, "version_semantics 未明示「不必相等」"


def test_build_info_injects_package_version():
    """包内 BUILD_INFO.json 注入 package_version（此前为空字符串）。"""
    src = (SCRIPTS / "build_package.py").read_text(encoding="utf-8")
    assert '_binfo["package_version"] = version' in src, \
        "BUILD_INFO 未注入 package_version"


def test_built_package_carries_both_versions(tmp_path=None):
    """构建真实分发包，检查 manifest 与 BUILD_INFO 同时含两个版本。"""
    outdir = tempfile.mkdtemp(prefix="i99pkg_")
    try:
        r = subprocess.run(
            [sys.executable, str(SCRIPTS / "build_package.py"),
             "--outdir", outdir, "--generic-dist", "--strip-pii"],
            capture_output=True, text=True, cwd=str(REPO),
        )
        assert r.returncode == 0, r.stdout + r.stderr
        zips = list(Path(outdir).glob("doc-redact-*.zip"))
        assert zips, f"未产出分发包：{r.stdout} {r.stderr}"
        with zipfile.ZipFile(zips[0]) as zf:
            names = zf.namelist()
            man_name = next(n for n in names if n.endswith("manifest.json"))
            bio_name = next(n for n in names if n.endswith("BUILD_INFO.json"))
            man = json.loads(zf.read(man_name).decode("utf-8"))
            bio = json.loads(zf.read(bio_name).decode("utf-8"))
        assert man.get("version"), "manifest 缺 version"
        assert man.get("ruleset_version"), "manifest 缺 ruleset_version"
        assert "version_semantics" in man, "manifest 缺 version_semantics"
        assert bio.get("package_version"), "BUILD_INFO 缺 package_version"
        assert bio.get("ruleset_version"), "BUILD_INFO 缺 ruleset_version"
        # 两个版本可以不同，但都必须能被读出——不是空串
        assert bio["package_version"] != "unknown"
    finally:
        shutil.rmtree(outdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# ③ 流水线接线
# ---------------------------------------------------------------------------

def test_release_workflow_generates_and_verifies_body():
    """release.yml 必须调 verify_release_assets.py 生成并校验说明。"""
    wf = (REPO / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8")
    assert "verify_release_assets.py" in wf, "release.yml 未接入资产一致性校验"
    assert "--generate" in wf, "release.yml 未按实际产物生成说明"
    assert "--body" in wf, "release.yml 未校验说明与产物一致"


def test_release_workflow_uses_body_path():
    """Release 步骤必须用 body_path（动态说明），不得回退到手写 body。"""
    wf = (REPO / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8")
    assert "body_path:" in wf, "Release 未使用 body_path"
    assert "RELEASE_NOTES.md" in wf, "Release 说明文件名不一致"
    # 不得再有手写 body: 固定文本
    assert not re.search(r"^\s{2,}body:\s*\|", wf, re.M), \
        "release.yml 仍存在手写 body 固定文本"


# ---------------------------------------------------------------------------
# ④ 文档口径
# ---------------------------------------------------------------------------

def test_readme_documents_issue99_generation():
    """README 须说明「Release 说明按实际产物生成」。"""
    text = (REPO / "README.md").read_text(encoding="utf-8")
    assert "verify_release_assets.py" in text, "README 未提及资产校验器"
    assert "#99" in text, "README 未留痕 Issue #99"


def test_deploy_guide_documents_conditional_sig():
    """内网部署指南须说明 .sig 为条件性产物。"""
    text = (REPO / "docs" / "内网部署指南.md").read_text(encoding="utf-8")
    assert "#99" in text, "内网部署指南未留痕 Issue #99"
    assert "RELEASE_GPG_PRIVATE_KEY" in text, \
        "内网部署指南未说明签名 Secret 缺失的情形"
