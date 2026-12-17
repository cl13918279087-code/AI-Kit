# -*- coding: utf-8 -*-
"""Issue #86 回归测试：部件级异常 fail-open 治理。

【问题】
  `redact_word.py` 处理页眉/页脚/批注/docProps/文本框时捕获异常后仅
  `print("[警告] ...")`，部件保持原样并随成品写出：进程退出码 0、
  清单无降级项、报告写「完成，共遮盖 N 处」。使用者据此判定「已脱敏」
  并对外发送，而页眉里的客户名、批注里的审批人、app.xml 的 <Company>
  以明文留在「已脱敏」文件中。

【验收】
  1. 部件级异常登记为 critical 降级 → 进入 manifest.degradations；
  2. 单文件 CLI 退出码非 0；
  3. 写出前执行产物级残留复检，命中则隔离（quarantine）不产出可用件；
  4. `_MANUAL_CHECK_ITEMS` 由模块级全局改为会话级状态，不跨文件串味。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import degradation  # noqa: E402
import residual_gate  # noqa: E402
import run_context  # noqa: E402
import redact_word  # noqa: E402


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

def _mkdtemp(prefix="issue86_") -> Path:
    """建临时目录（不依赖 pytest tmp_path，规避受限环境的 tmp 目录权限问题）。"""
    return Path(tempfile.mkdtemp(prefix=prefix))


def _make_docx_with_header(path: Path, header_text: str) -> None:
    """构造一个带页眉的最小 docx（页眉含真名 + 手机号）。"""
    import docx
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    d = docx.Document()
    d.add_paragraph("正文内容。")
    section = d.sections[0]
    header = section.header
    p = header.paragraphs[0] if header.paragraphs else header.add_paragraph()
    p.text = header_text
    d.save(str(path))


def _corrupt_part(docx_path: Path, part: str = "word/header1.xml",
                  payload: bytes = b"\xff\xfe\x00invalid") -> None:
    """把指定部件替换为非法内容（触发处理异常）。"""
    tmp = docx_path.with_suffix(".tmp.docx")
    with zipfile.ZipFile(docx_path, "r") as zin:
        names = zin.namelist()
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for n in names:
                data = zin.read(n)
                if n == part:
                    data = payload
                zout.writestr(n, data)
    os.replace(str(tmp), str(docx_path))


# ---------------------------------------------------------------------------
# 1. 部件级失败登记为 critical 降级
# ---------------------------------------------------------------------------

def test_mark_part_failure_records_critical_degradation():
    degradation.clear_degradations()
    run_context.reset()
    redact_word._mark_part_failure("页眉 header1.xml", "模拟异常")

    events = degradation.get_degradations()
    assert events, "部件级失败未登记降级事件"
    assert events[-1]["level"] == degradation.LEVEL_CRITICAL
    assert events[-1]["component"] == "part_failure"
    assert "页眉" in events[-1]["detail"]


def test_mark_part_failure_lands_in_run_context():
    run_context.reset()
    redact_word._mark_part_failure("批注 comments.xml", "模拟异常")
    ctx = run_context.current()
    assert ctx.has_part_failure
    assert ctx.part_failures[0]["part"] == "批注 comments.xml"


def test_safe_process_part_swallows_and_records():
    """部件异常不得中断整篇处理，但必须留痕。"""
    degradation.clear_degradations()
    run_context.reset()

    def _boom():
        raise RuntimeError("部件炸了")

    redact_word._safe_process_part("页眉 header1.xml", _boom)
    assert run_context.current().has_part_failure
    assert degradation.has_critical()


# ---------------------------------------------------------------------------
# 2. 会话级状态：不再跨文件串味（Issue #86 第 3 条）
# ---------------------------------------------------------------------------

def test_manual_check_state_is_reset_per_run():
    """第二次 reset 后，上一次的工检查项不得残留。"""
    run_context.reset(run_id="a.docx")
    run_context.current().add_manual_check("img1.png", "遮盖失败")
    assert len(run_context.current().manual_check) == 1

    run_context.reset(run_id="b.docx")
    assert run_context.current().manual_check == [], "工检查项跨运行串味"


def test_manual_check_items_helper_tracks_context():
    run_context.reset()
    redact_word._mark_manual_check("ole1.bin", "无法自动处理")
    assert len(redact_word._manual_check_items()) == 1
    run_context.reset()
    assert len(redact_word._manual_check_items()) == 0


def test_run_context_snapshot_is_independent_copy():
    run_context.reset()
    run_context.current().add_manual_check("x", "y")
    snap = run_context.snapshot()
    snap["manual_check"].append(("z", "w"))
    assert len(run_context.current().manual_check) == 1


# ---------------------------------------------------------------------------
# 3. 产物级残留复检（residual_gate）
# ---------------------------------------------------------------------------

def test_residual_gate_detects_strong_patterns():
    text = "联系人手机13800138000，邮箱a@b.com，身份证110101199001011234"
    findings = residual_gate.scan(text)
    cats = {f["category"] for f in findings}
    assert "手机号" in cats
    assert "邮箱" in cats
    assert "身份证" in cats


def test_residual_gate_ignores_placeholders():
    assert residual_gate.scan("手机号：XXXXXXXXXXX") == []
    assert residual_gate.scan("邮箱：XXXXX@XXXXX") == []


def test_residual_gate_findings_do_not_leak_plaintext():
    findings = residual_gate.scan("手机13800138000")
    blob = json.dumps(findings, ensure_ascii=False)
    assert "13800138000" not in blob, "复检结果回显敏感原文"


def test_residual_gate_source_filter_ignores_new_hits():
    """产物中出现但原文没有的串不算漏脱（避免误隔离合格产物）。"""
    text = "联系电话13800138000"
    assert residual_gate.scan(text, source_text="原文没有这个串") == []
    assert residual_gate.scan(text, source_text="原文含13800138000")


def test_residual_gate_scan_file_on_docx():
    tmp_path = _mkdtemp()
    src = tmp_path / "a.docx"
    _make_docx_with_header(src, "客户名李薄毛 手机13800138000")
    findings = residual_gate.scan_file(str(src))
    assert any(f["category"] == "手机号" for f in findings)


def test_verify_output_supports_only_ooxml():
    tmp_path = _mkdtemp()
    ok, findings = residual_gate.verify_output(str(tmp_path / "x.pdf"))
    assert ok and findings == []


def test_quarantine_renames_and_protects():
    tmp_path = _mkdtemp()
    src = tmp_path / "out.docx"
    _make_docx_with_header(src, "客户名李薄毛")
    q = residual_gate.quarantine(str(src))
    assert q and q.endswith(".quarantine.docx")
    assert not src.exists(), "隔离后原路径仍存在（可能被误当作可用件）"
    assert os.path.exists(q)
    assert oct(os.stat(q).st_mode & 0o777) == "0o600"


# ---------------------------------------------------------------------------
# 4. 端到端：部件异常 → 退出码非 0 / manifest 记录降级
# ---------------------------------------------------------------------------

def test_cli_exit_code_nonzero_on_part_failure():
    tmp_path = _mkdtemp()
    """部件处理异常 → 退出码非 0（历史实现为 0）。"""
    src = tmp_path / "bad.docx"
    _make_docx_with_header(src, "客户名李薄毛 手机13800138000")
    _corrupt_part(src, "word/header1.xml")
    out = tmp_path / "out.docx"

    p = subprocess.run(
        [sys.executable, str(SCRIPTS / "redact_word.py"),
         str(src), str(out)],
        capture_output=True, text=True, cwd=str(REPO_ROOT))
    assert p.returncode != 0, (
        f"部件级失败时退出码应为非 0，实际 {p.returncode}\n{p.stdout}\n{p.stderr}")


def test_pipeline_records_part_failure_degradation():
    tmp_path = _mkdtemp()
    """pipeline 处理后，critical 降级进入结果台账（可追溯）。"""
    import pipeline

    src = tmp_path / "bad.docx"
    _make_docx_with_header(src, "客户名李薄毛 手机13800138000")
    _corrupt_part(src, "word/header1.xml")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    result = pipeline.process_single_file((str(src), str(out_dir), "word", True))
    assert result.degradations, "critical 降级未随结果回传"
    assert result.is_needs_review, "部件级失败未标记需人工复核"


def test_manifest_contains_degradation_section():
    tmp_path = _mkdtemp()
    """manifest.degradations 记录部件级失败（审计可追溯）。"""
    import pipeline

    src = tmp_path / "bad.docx"
    _make_docx_with_header(src, "客户名李薄毛 手机13800138000")
    _corrupt_part(src, "word/header1.xml")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    result = pipeline.process_single_file((str(src), str(out_dir), "word", True))
    assert result.manifest_path and os.path.exists(result.manifest_path)
    with open(result.manifest_path, encoding="utf-8") as f:
        data = json.load(f)
    assert data["degradations"]["count"] >= 1
    comps = {e["component"] for e in data["degradations"]["items"]}
    assert "part_failure" in comps


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
