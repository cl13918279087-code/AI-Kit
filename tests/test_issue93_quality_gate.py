#!/usr/bin/env python3
"""Issue #93 回归测试：工程质量门禁（静态检查 / 覆盖率 / 变更影响面）。

覆盖 Issue #93 验收标准：
  1. PR 引入**未标注**裸 except 被 CI 拒绝（新增裸 except 增量门禁）；
  2. 核心模块覆盖率低于门槛时 CI 失败（覆盖率门槛门禁）；
  3. ruff / mypy 在 CI 中常绿（基线差分口径：存量豁免、新增阻断）；
  4. WMF / EMF 遮盖失败能出现在 manifest degradations 中（fail-open 治理）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts", "tools"))

import quality_gate  # noqa: E402


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _write(path: str, content: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------------------
# 1. 配置存在性
# ---------------------------------------------------------------------------

def test_pyproject_has_static_check_config():
    """仓库根必须有 pyproject.toml，且含 ruff / mypy / pytest 配置。"""
    p = os.path.join(REPO_ROOT, "pyproject.toml")
    assert os.path.exists(p), "缺少 pyproject.toml（静态检查无配置载体）"
    text = _read(p)
    assert "[tool.ruff" in text
    assert "[tool.mypy" in text
    assert "[tool.pytest.ini_options]" in text
    # ruff 规则集必须覆盖 Issue #93 点名的 BLE（盲 except）
    assert "BLE" in text


def test_ci_has_static_coverage_impact_jobs():
    """CI 必须有静态检查、覆盖率、变更影响面三道作业。"""
    text = _read(os.path.join(REPO_ROOT, ".github", "workflows", "ci.yml"))
    assert "quality_gate.py" in text
    assert "static" in text
    assert "coverage" in text
    assert "impact" in text


def test_dev_requirements_contain_static_tools():
    """静态检查工具必须进开发依赖（CI 装不上即视为 CI 配置错误）。"""
    text = _read(os.path.join(REPO_ROOT, "requirements-dev.txt"))
    for pkg in ("ruff", "mypy", "pytest-cov"):
        assert pkg in text, f"requirements-dev.txt 缺少 {pkg}"


# ---------------------------------------------------------------------------
# 2. 裸 except 门禁
# ---------------------------------------------------------------------------

def test_scan_finds_bare_excepts_in_scripts():
    """扫描器必须能识别 scripts/ 下的裸 except（存量规模可观测）。"""
    records = quality_gate.scan_bare_excepts(REPO_ROOT)
    assert records, "未扫描到任何裸 except —— 扫描器失效"
    files = {r["file"] for r in records}
    assert any(f.startswith("scripts/") for f in files)


def test_annotation_parser():
    """内联标注解析：三个字段齐全。"""
    fields = quality_gate._parse_annotation(
        "# aikit-bare-except: 预期=OSError 兜底=跳过该部件 降级=是")
    assert fields is not None
    assert fields["预期"] == "OSError"
    assert fields["兜底"] == "跳过该部件"
    assert fields["降级"] == "是"
    assert quality_gate._parse_annotation("# 普通注释") is None


def test_new_unannotated_bare_except_is_rejected(tmp_path, capsys):
    """新增未标注裸 except → 门禁失败（Issue #93 验收标准第一条）。"""
    src = tmp_path / "scripts"
    src.mkdir()
    _write(str(src / "mod.py"), textwrap.dedent('''
        def f():
            try:
                pass
            except Exception:
                return None
    '''))
    baseline = str(tmp_path / "bare.json")
    rc = quality_gate.check_bare_except(root=str(tmp_path),
                                        baseline_path=baseline)
    out = capsys.readouterr().out
    assert rc == 1
    assert "新增" in out


def test_annotated_bare_except_passes(tmp_path, capsys):
    """带完整三要素标注的裸 except → 放行（无需进基线）。"""
    src = tmp_path / "scripts"
    src.mkdir()
    _write(str(src / "mod.py"), textwrap.dedent('''
        def f():
            try:
                pass
            except Exception:  # aikit-bare-except: 预期=OSError 兜底=跳过 降级=是
                return None
    '''))
    baseline = str(tmp_path / "bare.json")
    rc = quality_gate.check_bare_except(root=str(tmp_path),
                                        baseline_path=baseline)
    assert rc == 0


def test_incomplete_annotation_is_rejected(tmp_path, capsys):
    """标注缺字段 → 视为未标注（不算合规）。"""
    src = tmp_path / "scripts"
    src.mkdir()
    _write(str(src / "mod.py"), textwrap.dedent('''
        def f():
            try:
                pass
            except Exception:  # aikit-bare-except: 预期=OSError
                return None
    '''))
    baseline = str(tmp_path / "bare.json")
    rc = quality_gate.check_bare_except(root=str(tmp_path),
                                        baseline_path=baseline)
    out = capsys.readouterr().out
    assert rc == 1
    assert "标注字段不完整" in out


def test_baseline_grandfathers_existing(tmp_path, capsys):
    """基线差分口径：存量豁免、同 key 数量增加才失败。"""
    src = tmp_path / "scripts"
    src.mkdir()
    _write(str(src / "mod.py"), textwrap.dedent('''
        def f():
            try:
                pass
            except Exception:
                return None
    '''))
    baseline = str(tmp_path / "bare.json")
    # 先写基线
    assert quality_gate.check_bare_except(root=str(tmp_path),
                                          baseline_path=baseline,
                                          update=True) == 0
    # 同样代码 → 通过
    assert quality_gate.check_bare_except(root=str(tmp_path),
                                          baseline_path=baseline) == 0
    # 同 key 再加一处 → 失败
    _write(str(src / "mod.py"), textwrap.dedent('''
        def f():
            try:
                pass
            except Exception:
                return None

        def g():
            try:
                pass
            except Exception:
                return None
    '''))
    assert quality_gate.check_bare_except(root=str(tmp_path),
                                          baseline_path=baseline) == 1


def test_repo_bare_except_baseline_exists():
    """仓库必须提交裸 except 基线（否则门禁第一天即红）。"""
    p = os.path.join(REPO_ROOT, "quality", "baselines", "bare_except.json")
    assert os.path.exists(p)
    data = json.loads(_read(p))
    assert data.get("entries") is not None


# ---------------------------------------------------------------------------
# 3. 覆盖率门槛
# ---------------------------------------------------------------------------

def test_coverage_gate_fails_below_threshold(tmp_path, capsys):
    """核心模块覆盖率低于门槛 → 失败（验收标准第二条）。"""
    cov = {
        "files": {
            "scripts/common_rules.py": {
                "summary": {"num_statements": 100, "covered_lines": 50}},
            "scripts/pipeline.py": {
                "summary": {"num_statements": 100, "covered_lines": 90}},
            "scripts/redact_word.py": {
                "summary": {"num_statements": 100, "covered_lines": 90}},
            "scripts/manifest.py": {
                "summary": {"num_statements": 100, "covered_lines": 90}},
        },
        "totals": {"percent_covered": 75.0},
    }
    cov_path = str(tmp_path / "coverage.json")
    _write(cov_path, json.dumps(cov))
    thr = str(tmp_path / "thr.json")
    _write(thr, json.dumps({
        "modules": {"scripts/common_rules.py": 80.0},
        "overall": 70.0,
    }))
    rc = quality_gate.check_coverage(coverage_file=cov_path,
                                     thresholds_path=thr)
    out = capsys.readouterr().out
    assert rc == 1
    assert "common_rules" in out


def test_coverage_gate_passes_above_threshold(tmp_path):
    """覆盖率达标 → 通过。"""
    cov = {
        "files": {
            "scripts/common_rules.py": {
                "summary": {"num_statements": 100, "covered_lines": 85}},
        },
        "totals": {"percent_covered": 85.0},
    }
    cov_path = str(tmp_path / "coverage.json")
    _write(cov_path, json.dumps(cov))
    thr = str(tmp_path / "thr.json")
    _write(thr, json.dumps({
        "modules": {"scripts/common_rules.py": 80.0},
        "overall": 70.0,
    }))
    assert quality_gate.check_coverage(coverage_file=cov_path,
                                        thresholds_path=thr) == 0


def test_repo_coverage_thresholds_exist():
    """仓库必须提交覆盖率阈值文件。"""
    p = os.path.join(REPO_ROOT, "quality", "coverage_thresholds.json")
    assert os.path.exists(p)
    data = json.loads(_read(p))
    assert "modules" in data


# ---------------------------------------------------------------------------
# 4. 变更影响面门禁
# ---------------------------------------------------------------------------

def test_impact_gate_triggers_on_rule_change(tmp_path, capsys):
    """改了 common_rules.py 但没附影响面报告 → 失败。"""
    report = str(tmp_path / "impact.md")
    _write(report, "# 无内容\n")
    rc = quality_gate.check_impact(
        changed_files=["scripts/common_rules.py"],
        report_path=report)
    out = capsys.readouterr().out
    assert rc == 1
    assert "影响面" in out


def test_impact_gate_requires_all_metrics(tmp_path, capsys):
    """影响面报告缺指标 → 失败。"""
    report = str(tmp_path / "impact.md")
    _write(report, textwrap.dedent('''
        | 指标 | 变更前 | 变更后 |
        |---|---|---|
        | gold_recall | 100% | 100% |
    '''))
    rc = quality_gate.check_impact(
        changed_files=["scripts/common_rules.py", report],
        report_path=report)
    out = capsys.readouterr().out
    assert rc == 1
    assert "缺少指标" in out


def test_impact_gate_passes_with_full_table(tmp_path):
    """八项指标齐备 → 通过。"""
    rows = "\n".join(
        f"| {m} | 1 | 1 |" for m in quality_gate.GATE_METRICS)
    report = str(tmp_path / "impact.md")
    _write(report, f"| 指标 | 变更前 | 变更后 |\n|---|---|---|\n{rows}\n")
    rc = quality_gate.check_impact(
        changed_files=["scripts/common_rules.py", report],
        report_path=report)
    assert rc == 0


def test_impact_gate_not_triggered_by_other_files(tmp_path):
    """未改规则/配置 → 不要求影响面报告。"""
    rc = quality_gate.check_impact(
        changed_files=["scripts/redact_word.py", "README.md"],
        report_path=str(tmp_path / "impact.md"))
    assert rc == 0


def test_repo_impact_report_exists_and_complete():
    """仓库必须提交影响面报告模板，且八项指标齐备。"""
    p = os.path.join(REPO_ROOT, "docs", "quality", "impact_report.md")
    assert os.path.exists(p)
    metrics, missing = quality_gate._parse_impact_report(p)
    assert not missing, f"影响面报告缺少指标：{missing}"
    assert set(metrics) == set(quality_gate.GATE_METRICS)


# ---------------------------------------------------------------------------
# 5. WMF / EMF fail-open 治理
# ---------------------------------------------------------------------------

def test_metafile_parse_error_class_exists():
    """必须存在专用的矢量图解析异常类型。"""
    import redact_word
    assert hasattr(redact_word, "MetafileParseError")
    assert issubclass(redact_word.MetafileParseError, Exception)


def test_wmf_buffer_raises_instead_of_silent_return(monkeypatch):
    """WMF 解析失败 → 抛异常，不再静默返回原缓冲区。"""
    import redact_word

    def boom(buf):
        raise ValueError("模拟解析崩溃")

    monkeypatch.setattr(redact_word, "_wmf_text_spans", boom)
    with pytest.raises(redact_word.MetafileParseError):
        redact_word._redact_wmf_buffer(b"\x01\x02\x03")


def test_emf_buffer_raises_instead_of_silent_return(monkeypatch):
    """EMF 解析失败 → 抛异常，不再静默返回原缓冲区。"""
    import redact_word

    def boom(buf):
        raise ValueError("模拟解析崩溃")

    monkeypatch.setattr(redact_word, "_emf_text_spans", boom)
    with pytest.raises(redact_word.MetafileParseError):
        redact_word._redact_emf_buffer(b"\x01\x02\x03")


def test_metafile_failure_records_degradation(tmp_path, monkeypatch):
    """矢量图处理失败 → 登记降级事件（进入 manifest degradations）。"""
    import redact_word
    import degradation as degradation_mod

    img = tmp_path / "image19.emf"
    img.write_bytes(b"\x01\x02\x03\x04")

    monkeypatch.setattr(
        redact_word, "_redact_wmf_buffer",
        lambda buf: (_ for _ in ()).throw(
            redact_word.MetafileParseError("模拟解析失败")))
    monkeypatch.setattr(
        redact_word, "_redact_emf_buffer",
        lambda buf: (_ for _ in ()).throw(
            redact_word.MetafileParseError("模拟解析失败")))

    degradation_mod.clear_degradations()
    try:
        redact_word._redact_bank_logos(tmp_path)
    except Exception:  # noqa: S110 — 本例只关心降级登记，异常本身不是断言点
        pass
    events = degradation_mod.get_degradations()
    assert any(e.get("component") == "metafile_parse" for e in events), \
        f"未登记 metafile_parse 降级：{events}"
    assert any(e.get("level") == "warn" for e in events)


def test_no_silent_return_in_metafile_functions():
    """源码层面确认：矢量图函数内不再有 `except Exception: return buf`。"""
    src = _read(os.path.join(REPO_ROOT, "scripts", "redact_word.py"))
    assert "except Exception:\n        return buf" not in src, \
        "矢量图函数仍存在静默返回原缓冲区的 fail-open 分支"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


def test_coverage_file_keys_normalized(tmp_path):
    """覆盖率报告的绝对路径键应被归一化为仓库相对路径。"""
    import quality_gate

    abs_key = os.path.join(quality_gate.REPO_ROOT, "scripts", "common_rules.py")
    files = {abs_key: {"summary": {"num_statements": 100, "covered_lines": 90}}}
    normalized = quality_gate._normalize_cov_files(files)
    assert "scripts/common_rules.py" in normalized
    assert os.path.join(quality_gate.REPO_ROOT, "scripts", "common_rules.py") not in normalized

    rel = quality_gate._normalize_cov_files({"scripts/common_rules.py": {"summary": {}}})
    assert "scripts/common_rules.py" in rel
