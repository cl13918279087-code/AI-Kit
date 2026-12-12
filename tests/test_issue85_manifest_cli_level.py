#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Issue #85 补充回归：清单密级 CLI 暴露与验收标准取证

【背景】
Issue #85 的整改已在 commit 6166c90 落地（manifest 三档密级 / masked 默认 /
0600 落盘），但 `--manifest-level` 只存在于函数签名（write_redaction_manifest
的 manifest_level 形参），**CLI 未暴露** —— 而 issue 验收标准明确写着
「`--manifest-level full` 需显式指定且产物权限 0600」。
没有 CLI 入口，运维无从指定 full 档，验收标准无法达成。

本文件覆盖：
  ① 非法 --manifest-level 取值 → 退出码非 0 且给出可读错误
  ② 默认档（masked）→ 清单无原文、含指纹、权限 0600
  ③ --manifest-level full → 清单含原文、权限仍为 0600（受控区用法）
  ④ --manifest-level summary → 无实体明细
  ⑤ CLI 帮助文本含 --manifest-level 说明
  ⑥ 两处 write_redaction_manifest 调用均已透传 manifest_level（源码级断言）
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
REDACT_ALL = SCRIPTS / "redact_all.py"

# 验收样例：issue 原文给出的身份证与手机号
ID_CARD = "110101199001011234"
PHONE = "13800138000"
PERSON = "张三"


def _run(args, cwd=None):
    env = dict(os.environ)
    env["SKILLVAL_TEMPDIR"] = env.get("SKILLVAL_TEMPDIR", tempfile.gettempdir())
    return subprocess.run(
        [sys.executable, str(REDACT_ALL)] + args,
        capture_output=True, text=True, cwd=str(cwd or REPO), env=env, timeout=300,
    )


@pytest.fixture(scope="module")
def sample_docx():
    """构造含身份证 / 手机号 / 姓名的 docx（issue 复现样例）。"""
    tmp = tempfile.mkdtemp(prefix="i85cli_doc_")
    try:
        from docx import Document
        p = Path(tmp) / "sample_脱敏.docx"
        d = Document()
        d.add_paragraph(f"身份证号：{ID_CARD}，银行卡：6222021234567890123")
        d.add_paragraph(f"{PERSON} 联系电话 {PHONE}")
        d.save(p)
        yield p
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _run_with_output(sample_docx, extra_args=None, tag="out"):
    """跑一次脱敏，返回 (临时根目录, 输出目录, 结果, manifest json 路径)。

    注意 redact_all.py 的输出目录用 `--output/-o` 指定；第二位置参数会被当作
    **第二个输入文件**（走批量路径，批量不产清单）。单文件模式才归档 manifest。
    """
    tmp = tempfile.mkdtemp(prefix="i85cli_run_")
    out = Path(tmp) / tag
    out.mkdir(parents=True, exist_ok=True)
    r = _run([str(sample_docx), "--output", str(out)] + list(extra_args or []))
    mans = sorted(out.glob("*manifest.json"))
    return tmp, out, r, (mans[0] if mans else None)


# ---------------------------------------------------------------------------
# ① 非法取值
# ---------------------------------------------------------------------------

def test_manifest_level_invalid_value_exits_nonzero(sample_docx):
    tmp, out, r, man = _run_with_output(sample_docx, ["--manifest-level", "bogus"])
    try:
        assert r.returncode != 0, "非法 --manifest-level 必须以非 0 退出"
        combined = r.stdout + r.stderr
        assert "manifest-level" in combined
        assert "bogus" in combined
        # 非法取值不得产出清单
        assert man is None or not man.exists()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_manifest_level_invalid_value_with_equals_form(sample_docx):
    tmp, out, r, man = _run_with_output(sample_docx, ["--manifest-level=bogus"])
    try:
        assert r.returncode != 0
        assert "bogus" in (r.stdout + r.stderr)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# ② 默认档 masked
# ---------------------------------------------------------------------------

def test_default_level_is_masked_no_plaintext(sample_docx):
    tmp, out, r, man = _run_with_output(sample_docx)
    try:
        assert man is not None and man.exists(), "默认应产出 manifest.json"
        raw = man.read_text(encoding="utf-8")
        # 验收标准 1：默认档下 grep 原始敏感值无命中
        assert ID_CARD not in raw, "默认档清单不得含身份证原文"
        assert PHONE not in raw, "默认档清单不得含手机号原文"
        data = json.loads(raw)
        assert data.get("manifest_level") == "masked", \
            f"默认档应为 masked，实际 {data.get('manifest_level')!r}"
        # 清单密级等同原件，须显著标注
        assert data.get("classification") == "SENSITIVE-EQUIVALENT"
        # Markdown 同样不得含原文
        for md in out.glob("*manifest.md"):
            mraw = md.read_text(encoding="utf-8")
            assert ID_CARD not in mraw and PHONE not in mraw, \
                "Markdown 清单在默认档也不得含原文"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_default_level_manifest_perm_0600(sample_docx):
    tmp, out, r, man = _run_with_output(sample_docx)
    try:
        assert man is not None and man.exists()
        mode = stat.S_IMODE(man.stat().st_mode)
        assert mode == 0o600, f"清单落盘权限应 0600，实际 {oct(mode)}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# ③ full 档
# ---------------------------------------------------------------------------

def test_full_level_marked_and_perm_0600(sample_docx):
    """full 档：密级标注为 full + 权限 0600 + 显式提示。

    注：当前清单链路（pipeline / redact_all）只归档计数与裁决记录，
    实体明细列表为空，故 full 档下未必出现实体原文——明文落盘能力
    由 `test_manifest_class_full_level_roundtrip` 在类级直接覆盖。
    """
    tmp, out, r, man = _run_with_output(sample_docx, ["--manifest-level", "full"])
    try:
        assert man is not None and man.exists(), "full 档应产出 manifest.json"
        data = json.loads(man.read_text(encoding="utf-8"))
        assert data.get("manifest_level") == "full"
        mode = stat.S_IMODE(man.stat().st_mode)
        assert mode == 0o600, f"full 档清单权限仍须 0600，实际 {oct(mode)}"
        # 显式 full 应有醒目提示，避免误以为默认档
        assert "full" in (r.stdout + r.stderr).lower()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# ④ summary 档
# ---------------------------------------------------------------------------

def test_summary_level_has_no_entity_detail(sample_docx):
    tmp, out, r, man = _run_with_output(sample_docx, ["--manifest-level", "summary"])
    try:
        assert man is not None and man.exists()
        raw = man.read_text(encoding="utf-8")
        assert ID_CARD not in raw and PHONE not in raw
        data = json.loads(raw)
        assert data.get("manifest_level") == "summary"
        assert not data.get("entities"), "summary 档不应保留实体明细"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# ⑤ CLI 帮助 / 文档
# ---------------------------------------------------------------------------

def test_cli_help_mentions_manifest_level():
    r = _run(["--help"])
    combined = r.stdout + r.stderr
    assert "--manifest-level" in combined, "CLI 帮助应说明 --manifest-level"


def test_cli_docstring_lists_levels():
    src = REDACT_ALL.read_text(encoding="utf-8")
    assert "--manifest-level" in src
    for lvl in ("summary", "masked", "full"):
        assert lvl in src


# ---------------------------------------------------------------------------
# ⑥ 源码级断言：两处调用均透传 manifest_level
# ---------------------------------------------------------------------------

def test_both_manifest_calls_pass_level():
    src = REDACT_ALL.read_text(encoding="utf-8")
    calls = re.findall(
        r"write_redaction_manifest\((?:[^()]|\([^()]*\))*\)", src, flags=re.S)
    # 排除函数定义本身（def write_redaction_manifest(...)）
    calls = [c for c in calls if not c.lstrip().startswith("write_redaction_manifest(output_path")]
    assert calls, "未找到 write_redaction_manifest 调用"
    passing = [c for c in calls if "manifest_level=manifest_level" in c]
    assert len(passing) == len(calls), (
        f"存在未透传 manifest_level 的 write_redaction_manifest 调用：\n"
        + "\n---\n".join(calls))
    assert len(calls) == 2, f"预期 2 处调用，实际 {len(calls)}"


def test_level_validation_present():
    src = REDACT_ALL.read_text(encoding="utf-8")
    assert "manifest_level not in" in src, "缺 --manifest-level 取值校验"


# ---------------------------------------------------------------------------
# ⑦ 类级：三档在 JSON / Markdown 两个出口的口径一致性
# ---------------------------------------------------------------------------

def _manifest_with_secrets(level):
    """构造一份含原文实体与裁决记录的清单（内存态，不落盘）。"""
    import importlib
    sys.path.insert(0, str(SCRIPTS))
    man = importlib.import_module("manifest")
    m = man.RedactionManifest(filename="sample.docx", level=level)
    m.add_entity(man.SensitiveEntity(
        text=ID_CARD,
        replacement="X" * 18,
        category="ID_CARD",
        evidence=f"身份证号：{ID_CARD}，银行卡：6222021234567890123",
        confidence=1.0,
        source="test",
    ))
    m.add_decisions([{
        "text": PHONE, "decision": "redact", "reason": "手机号",
        "confidence": 0.95, "category": "PHONE", "source": "test",
        "channel": "rule",
    }])
    return m


def test_manifest_class_masked_no_plaintext_either_channel():
    m = _manifest_with_secrets("masked")
    d = m.to_dict()
    raw = json.dumps(d, ensure_ascii=False)
    assert ID_CARD not in raw and PHONE not in raw, "masked 档 JSON 不得含原文"
    md = m.to_markdown()
    assert ID_CARD not in md and PHONE not in md, "masked 档 Markdown 不得含原文"
    ents = d.get("entities") or []
    assert ents, "masked 档应保留实体条目（遮罩后）"
    masked_text = ents[0].get("text", "")
    # 实体遮罩串内嵌 sha256 前 8 位指纹（mask_value 口径）
    assert re.search(r"#[0-9a-f]{8}$", masked_text), \
        f"masked 档实体遮罩串应内嵌 8 位指纹，实际 {masked_text!r}"
    # 上下文仅留指纹，不得有原文
    assert "6222021234567890123" not in json.dumps(ents, ensure_ascii=False)


def test_manifest_class_full_level_roundtrip():
    m = _manifest_with_secrets("full")
    raw = json.dumps(m.to_dict(), ensure_ascii=False)
    assert ID_CARD in raw, "full 档 JSON 应落原文"
    md = m.to_markdown()
    assert ID_CARD in md, "full 档 Markdown 应与 JSON 同口径落原文"
    assert PHONE in md, "full 档 Markdown 应含裁决记录原文"


def test_manifest_class_summary_has_no_details():
    m = _manifest_with_secrets("summary")
    d = m.to_dict()
    assert d.get("entities") == [] and d.get("decisions") == []
    md = m.to_markdown()
    assert "敏感实体详情" not in md, "summary 档 Markdown 不应出实体明细章节"
    assert ID_CARD not in md and PHONE not in md


def test_manifest_markdown_and_json_same_channel():
    """同一密级下，Markdown 与 JSON 不得一个落明文一个落遮罩。"""
    for lvl in ("summary", "masked", "full"):
        m = _manifest_with_secrets(lvl)
        raw = json.dumps(m.to_dict(), ensure_ascii=False)
        md = m.to_markdown()
        json_plain = ID_CARD in raw
        md_plain = ID_CARD in md
        assert json_plain == md_plain, (
            f"密级 {lvl} 下 JSON 与 Markdown 口径不一致："
            f"json_plain={json_plain} md_plain={md_plain}")


def test_save_markdown_accepts_level():
    import importlib
    sys.path.insert(0, str(SCRIPTS))
    man = importlib.import_module("manifest")
    m = _manifest_with_secrets("full")
    tmp = tempfile.mkdtemp(prefix="i85md_")
    try:
        p = Path(tmp) / "m.md"
        m.save_markdown(str(p), level="full")
        assert ID_CARD in p.read_text(encoding="utf-8")
        mode = stat.S_IMODE(p.stat().st_mode)
        assert mode == 0o600, f"Markdown 清单权限应 0600，实际 {oct(mode)}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
