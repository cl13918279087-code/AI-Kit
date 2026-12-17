# -*- coding: utf-8 -*-
"""Issue #85 回归测试：脱敏清单 JSON/Markdown 明文留存 = 二次泄露。

【问题】
  `RedactionManifest.save_json()` 直接 `asdict()` 落盘，
  实体原文（姓名/身份证/手机号）与上下文（evidence/context）
  以**明文**写入 `<输出件>_manifest.json`，且与脱敏件同目录同前缀。
  脱敏件干净，清单却是一份原件的完整副本——打包回传/目录共享/
  备份采集时等于把原件再外发一次。

【验收】
  1. 默认档为 masked：实体原文、上下文一律不得明文落盘；
  2. summary 档仅统计、无任何实体明细；
  3. full 档仅在显式指定时启用（受控区）；
  4. 清单文件权限 0600（密级等同原件）；
  5. 保留 sha256 指纹，审计仍可关联同一敏感值。
"""
import json
import os
import stat
import sys
import tempfile

import pytest

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import manifest as manifest_mod  # noqa: E402


ID_NO = "110101199001011234"
NAME = "李薄毛"
CONTEXT = "兹有李薄毛持身份证110101199001011234办理业务"


def _build():
    m = manifest_mod.RedactionManifest(filename="x.docx")
    m.add_entity(manifest_mod.SensitiveEntity(
        text=NAME, replacement="**", category="姓名",
        evidence=CONTEXT, source="regex"))
    m.add_entity(manifest_mod.SensitiveEntity(
        text=ID_NO, replacement="*", category="身份证",
        evidence=CONTEXT, source="regex"))
    m.add_image_item(manifest_mod.ImageSensitiveItem(
        text=NAME, replacement="[马赛克]", bbox=(1, 2, 3, 4), method="mosaic"))
    m.add_unresolved(manifest_mod.UnresolvedItem(
        text=ID_NO, context=CONTEXT, reason="无法自动处理"))
    m.add_rejected(manifest_mod.RejectedItem(
        text="甲方乙方", reject_reason="非人名", confidence=0.9))
    m.add_decision({"text": NAME, "decision": "redact", "confidence": 0.9,
                    "channel": "姓名规则", "source": "regex"})
    return m


# ---------------------------------------------------------------------------
# 1. 默认档 masked
# ---------------------------------------------------------------------------

def test_default_level_is_masked():
    assert manifest_mod.DEFAULT_MANIFEST_LEVEL == "masked"
    assert manifest_mod.MANIFEST_LEVELS == ("summary", "masked", "full")
    m = manifest_mod.RedactionManifest(filename="x.docx")
    assert m.manifest_level == "masked"
    assert m.to_dict()["manifest_level"] == "masked"


def test_masked_dict_has_no_plaintext():
    d = _build().to_dict()
    blob = json.dumps(d, ensure_ascii=False)
    assert NAME not in blob, "实体原文明文落盘"
    assert ID_NO not in blob, "身份证号明文落盘"
    assert CONTEXT not in blob, "上下文明文落盘"
    assert d["entities"][0]["text"] != NAME
    assert "*" in d["entities"][0]["text"]
    # 指纹仍在，审计可关联
    assert "#" in d["entities"][0]["text"]


def test_masked_context_fully_masked():
    d = _build().to_dict()
    ev = d["entities"][0]["evidence"]
    assert ev.startswith("[masked#")
    assert NAME not in ev and ID_NO not in ev
    assert d["unresolved"][0]["context"].startswith("[masked#")


def test_masked_decisions_have_full_sha256():
    d = _build().to_dict()
    dec = d["decisions"][0]
    assert NAME not in dec["text"]
    assert len(dec["text_sha256"]) == 64
    import hashlib
    assert dec["text_sha256"] == hashlib.sha256(NAME.encode()).hexdigest()
    # 其余审计字段保留
    assert dec["decision"] == "redact"
    assert dec["channel"] == "姓名规则"


def test_same_value_same_fingerprint():
    """同一敏感值在不同实体中指纹一致——可关联但不可还原。"""
    m = manifest_mod.RedactionManifest(filename="x.docx")
    m.add_entity(manifest_mod.SensitiveEntity(
        text=NAME, replacement="**", category="姓名"))
    m.add_entity(manifest_mod.SensitiveEntity(
        text=NAME, replacement="**", category="姓名", page=2))
    d = m.to_dict()
    assert d["entities"][0]["text"] == d["entities"][1]["text"]


# ---------------------------------------------------------------------------
# 2. summary 档
# ---------------------------------------------------------------------------

def test_summary_level_has_no_entity_details():
    d = _build().to_dict("summary")
    assert d["manifest_level"] == "summary"
    assert d["entities"] == []
    assert d["image_items"] == []
    assert d["unresolved"] == []
    assert d["rejected"] == []
    assert d["decisions"] == []
    # 统计仍保留
    assert d["stats"]["total_entities"] == 2


def test_summary_level_via_constructor():
    m = manifest_mod.RedactionManifest(filename="x.docx", level="summary")
    m.add_entity(manifest_mod.SensitiveEntity(
        text=NAME, replacement="**", category="姓名"))
    d = m.to_dict()
    assert d["entities"] == []
    assert d["stats"]["total_entities"] == 1


# ---------------------------------------------------------------------------
# 3. full 档（受控区，需显式指定）
# ---------------------------------------------------------------------------

def test_full_level_keeps_plaintext_when_explicit():
    d = _build().to_dict("full")
    assert d["manifest_level"] == "full"
    assert d["entities"][0]["text"] == NAME
    assert d["entities"][0]["evidence"] == CONTEXT


def test_invalid_level_falls_back_to_masked():
    m = manifest_mod.RedactionManifest(filename="x.docx", level="bogus")
    assert m.manifest_level == "masked"
    d = m.to_dict("bogus")
    assert NAME not in json.dumps(d, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 4. 落盘权限 0600 + 落盘内容
# ---------------------------------------------------------------------------

def test_save_json_and_markdown_are_0600():
    m = _build()
    tmp = tempfile.mkdtemp(prefix="issue85_perm_")
    jpath = os.path.join(tmp, "out_manifest.json")
    mpath = os.path.join(tmp, "out_manifest.md")
    m.save_json(jpath)
    m.save_markdown(mpath)
    for p in (jpath, mpath):
        mode = stat.S_IMODE(os.stat(p).st_mode)
        assert mode == 0o600, f"{p} 权限应为 0600，实际 {oct(mode)}"


def test_saved_json_file_contains_no_plaintext():
    m = _build()
    tmp = tempfile.mkdtemp(prefix="issue85_save_")
    jpath = os.path.join(tmp, "out_manifest.json")
    mpath = os.path.join(tmp, "out_manifest.md")
    m.save_json(jpath)
    m.save_markdown(mpath)
    for p in (jpath, mpath):
        with open(p, encoding="utf-8") as f:
            content = f.read()
        assert NAME not in content, f"{p} 含姓名明文"
        assert ID_NO not in content, f"{p} 含身份证明文"
        assert CONTEXT not in content, f"{p} 含上下文明文"


def test_save_json_level_override():
    m = _build()
    tmp = tempfile.mkdtemp(prefix="issue85_lvl_")
    jpath = os.path.join(tmp, "full_manifest.json")
    m.save_json(jpath, level="full")
    with open(jpath, encoding="utf-8") as f:
        data = json.load(f)
    assert data["manifest_level"] == "full"
    assert data["entities"][0]["text"] == NAME


# ---------------------------------------------------------------------------
# 5. 密级标记
# ---------------------------------------------------------------------------

def test_classification_marker_present():
    d = _build().to_dict()
    assert d["classification"] == "SENSITIVE-EQUIVALENT"


def test_markdown_masks_entity_and_decision():
    m = _build()
    md = m.to_markdown()
    assert NAME not in md
    assert ID_NO not in md
    assert "****" in md


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
