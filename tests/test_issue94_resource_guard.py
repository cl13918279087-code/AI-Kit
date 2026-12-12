#!/usr/bin/env python3
"""Issue #94 回归测试：资源保护（zip bomb / 文件大小上限 / 并发分档）+ 文档口径。

覆盖 Issue #94 验收标准：
  1. zip bomb 样本被拒绝且不占满磁盘（解压前拒绝，零磁盘写入）；
  2. 超过 max_file_size 的文件返回明确错误（拒绝整个文件，不做部分处理）；
  3. README 指标表每行带复跑日期（且标注口径来源）。
"""
from __future__ import annotations

import io
import json
import os
import sys
import zipfile

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts", "tools"))

import zip_guard  # noqa: E402


def _make_zip(entries) -> bytes:
    """构造 zip 字节流。entries = [(name, data)]"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def _guard_cfg(**kw):
    cfg = {"zip_guard": {
        "max_entries": zip_guard.DEFAULT_MAX_ENTRIES,
        "max_entry_size": zip_guard.DEFAULT_MAX_ENTRY_SIZE,
        "max_total_size": zip_guard.DEFAULT_MAX_TOTAL_SIZE,
        "max_ratio": zip_guard.DEFAULT_MAX_RATIO,
    }}
    cfg["zip_guard"].update(kw)
    return cfg


# ---------------------------------------------------------------------------
# 1. zip bomb 防护
# ---------------------------------------------------------------------------

def test_normal_zip_is_accepted():
    """正常压缩包必须能通过体检（不能误杀）。"""
    data = _make_zip([("a.txt", b"hello world" * 10)])
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        summary = zip_guard.inspect_zip(zf, config=_guard_cfg())
    assert summary["entries"] == 1
    assert summary["total_size"] > 0


def test_zip_bomb_ratio_is_rejected():
    """高压缩比（zip bomb 特征）必须被拒绝。"""
    payload = b"\x00" * (4 * 1024 * 1024)      # 4MB 全零 → 压缩后极小
    data = _make_zip([("bomb.bin", payload)])
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        with pytest.raises(zip_guard.ZipBombError) as exc:
            zip_guard.inspect_zip(zf, config=_guard_cfg())
    assert "压缩比" in str(exc.value)


def test_zip_bomb_entry_count_is_rejected():
    """条目数超限必须被拒绝。"""
    data = _make_zip([(f"f{i}.txt", b"x") for i in range(10)])
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        with pytest.raises(zip_guard.ZipBombError) as exc:
            zip_guard.inspect_zip(zf, config=_guard_cfg(max_entries=3))
    assert "条目数" in str(exc.value)


def test_zip_bomb_single_entry_size_is_rejected():
    """单条目体积超限必须被拒绝。"""
    data = _make_zip([("big.bin", os.urandom(4096))])
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        with pytest.raises(zip_guard.ZipBombError) as exc:
            zip_guard.inspect_zip(zf, config=_guard_cfg(max_entry_size=1024))
    assert "单条目体积" in str(exc.value)


def test_zip_bomb_total_size_is_rejected():
    """总解压体积超限必须被拒绝。"""
    data = _make_zip([("a.bin", os.urandom(2048)),
                      ("b.bin", os.urandom(2048))])
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        with pytest.raises(zip_guard.ZipBombError) as exc:
            zip_guard.inspect_zip(zf, config=_guard_cfg(max_total_size=3000,
                                                          max_ratio=100000))
    assert "总解压体积" in str(exc.value)


def test_path_traversal_entry_is_rejected():
    """条目路径越界（`../`）必须被拒绝（纵深防御）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.txt", b"pwn")
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as zf:
        with pytest.raises(zip_guard.ZipBombError) as exc:
            zip_guard.inspect_zip(zf, config=_guard_cfg())
    assert "路径越界" in str(exc.value)


def test_rejected_zip_writes_nothing_to_disk(tmp_path):
    """被拒绝的压缩包**不产生任何磁盘写入**（验收标准第一条）。"""
    payload = b"\x00" * (4 * 1024 * 1024)
    data = _make_zip([("bomb.bin", payload)])
    dest = tmp_path / "out"
    dest.mkdir()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        with pytest.raises(zip_guard.ZipBombError):
            zip_guard.safe_extractall(zf, str(dest), config=_guard_cfg())
    assert list(dest.iterdir()) == [], "被拒绝的压缩包仍写入了文件"


def test_safe_extractall_extracts_normal_zip(tmp_path):
    """正常压缩包必须能正常解压。"""
    data = _make_zip([("a.txt", b"hello")])
    dest = tmp_path / "out"
    dest.mkdir()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        zip_guard.safe_extractall(zf, str(dest), config=_guard_cfg())
    assert (dest / "a.txt").read_bytes() == b"hello"


# ---------------------------------------------------------------------------
# 2. 文件大小上限
# ---------------------------------------------------------------------------

def test_parse_size_mb():
    """MB 口径解析：纯数字按 MB，带单位按单位。"""
    assert zip_guard.parse_size_mb("50") == 50 * 1024 * 1024
    assert zip_guard.parse_size_mb("1GB") == 1024 ** 3
    assert zip_guard.parse_size_mb("2MB") == 2 * 1024 * 1024


def test_enforce_max_file_size_rejects(tmp_path, monkeypatch):
    """超过上限的文件被拒绝（明确错误）。"""
    f = tmp_path / "big.bin"
    f.write_bytes(b"x" * 4096)
    monkeypatch.setenv(zip_guard.ENV_MAX_FILE_SIZE, "1KB")  # 1024 字节
    with pytest.raises(zip_guard.FileTooLargeError) as exc:
        zip_guard.enforce_max_file_size(str(f))
    assert "上限" in str(exc.value)


def test_enforce_max_file_size_allows(tmp_path, monkeypatch):
    """未超限的文件正常通过。"""
    f = tmp_path / "small.bin"
    f.write_bytes(b"x" * 10)
    monkeypatch.setenv(zip_guard.ENV_MAX_FILE_SIZE, "10")
    assert zip_guard.enforce_max_file_size(str(f)) == 10


def test_max_file_size_from_config(tmp_path, monkeypatch):
    """config 的 max_file_size（MB）生效。"""
    f = tmp_path / "big.bin"
    f.write_bytes(b"x" * 4096)
    monkeypatch.delenv(zip_guard.ENV_MAX_FILE_SIZE, raising=False)
    with pytest.raises(zip_guard.FileTooLargeError):
        zip_guard.enforce_max_file_size(str(f), config={"max_file_size": 0.001})


def test_redact_word_rejects_oversized_file(tmp_path, monkeypatch):
    """单文件入口：超限文件被整体拒绝（不做部分处理）。"""
    import redact_word
    f = tmp_path / "big.docx"
    f.write_bytes(b"x" * 8192)
    monkeypatch.setenv(zip_guard.ENV_MAX_FILE_SIZE, "1KB")
    with pytest.raises(zip_guard.FileTooLargeError):
        redact_word.redact_word(str(f), str(tmp_path / "out.docx"))
    assert not (tmp_path / "out.docx").exists(), "超限文件不应产出任何结果"


# ---------------------------------------------------------------------------
# 3. 并发分档
# ---------------------------------------------------------------------------

def test_tier_tasks_by_size(tmp_path):
    """批处理按文件大小分档：大文件限并发、超大文件串行。"""
    import pipeline

    small = str(tmp_path / "small.bin")
    large = str(tmp_path / "large.bin")
    huge = str(tmp_path / "huge.bin")
    # 用 truncate 造稀疏文件，避免真实占用数百 MB 磁盘
    for path, size in ((small, 1024), (large, pipeline.LARGE_FILE_THRESHOLD + 1),
                       (huge, pipeline.HUGE_FILE_THRESHOLD + 1)):
        with open(path, "wb") as f:
            f.truncate(size)

    tasks = [(small, "/out", "word", False),
             (large, "/out", "word", False),
             (huge, "/out", "word", False)]
    tiers = pipeline._tier_tasks_by_size(tasks, 5)
    names = [t[0] for t in tiers]
    assert "小文件" in names and "大文件" in names and "超大文件" in names
    for name, tier_tasks, workers in tiers:
        if name == "小文件":
            assert workers == 5
            assert len(tier_tasks) == 1
        elif name == "大文件":
            assert workers <= 2
            assert len(tier_tasks) == 1
        else:
            assert workers == 1
            assert len(tier_tasks) == 1


# ---------------------------------------------------------------------------
# 4. 配置与 CLI
# ---------------------------------------------------------------------------

def test_config_has_resource_guard_keys():
    """config 必须含 max_file_size 与 zip_guard 段。"""
    cfg = json.load(open(os.path.join(REPO_ROOT, "scripts", "config.json"),
                         encoding="utf-8"))
    assert "max_file_size" in cfg
    guard = cfg.get("zip_guard") or {}
    for key in ("max_entries", "max_entry_size", "max_total_size", "max_ratio"):
        assert key in guard


def test_config_schema_accepts_new_keys():
    """配置 schema 必须接受新键（否则启动即失败）。"""
    import config_loader
    cfg = config_loader.load_config()
    assert config_loader.validate_config(cfg) == []


def test_redact_all_supports_max_file_size_option():
    """redact_all 必须支持 --max-file-size（两种写法）。"""
    src = open(os.path.join(REPO_ROOT, "scripts", "redact_all.py"),
               encoding="utf-8").read()
    assert "--max-file-size" in src
    assert "ENV_MAX_FILE_SIZE" in src


def test_pipeline_supports_max_file_size_option():
    """pipeline 必须支持 --max-file-size。"""
    src = open(os.path.join(REPO_ROOT, "scripts", "pipeline.py"),
               encoding="utf-8").read()
    assert "--max-file-size" in src
    assert "ENV_MAX_FILE_SIZE" in src


def test_requirements_lock_reference_is_valid():
    """requirements.txt 引用的 lock 文件必须真实存在（#94 指出的口径漂移）。"""
    base = os.path.join(REPO_ROOT, "requirements.txt")
    text = open(base, encoding="utf-8").read()
    assert "requirements.lock.txt" in text
    assert os.path.exists(os.path.join(REPO_ROOT, "requirements.lock.txt"))
    for name in ("requirements-optional.lock.txt", "requirements-dev.lock.txt"):
        assert os.path.exists(os.path.join(REPO_ROOT, name))


# ---------------------------------------------------------------------------
# 5. 文档口径
# ---------------------------------------------------------------------------

def test_readme_metrics_table_has_rerun_date():
    """README 指标表每行必须带复跑日期与口径来源（验收标准第三条）。"""
    text = open(os.path.join(REPO_ROOT, "README.md"), encoding="utf-8").read()
    assert "口径来源" in text
    assert "复跑时间" in text
    # 至少有一行形如 | ... | 文本级 | ... | 2026-xx-xx |
    import re
    rows = [ln for ln in text.splitlines()
            if ln.strip().startswith("|") and "文本级" in ln]
    assert rows, "README 未见带口径来源的指标行"
    for row in rows:
        assert re.search(r"20\d{2}-\d{2}-\d{2}", row), \
            f"指标行缺少复跑日期：{row}"


def test_skill_md_documents_dual_version():
    """SKILL.md 必须说明 Version（对外标识）与 version（semver）的差异。"""
    text = open(os.path.join(REPO_ROOT, "SKILL.md"), encoding="utf-8").read()
    assert "Version" in text and "version" in text
    assert "semver" in text
    assert "对外发布标识" in text


def test_metrics_table_tool_exists():
    """指标表须可自动生成（口径来源与复跑时间不得手写漂移）。"""
    p = os.path.join(REPO_ROOT, "scripts", "tools", "metrics_table.py")
    assert os.path.exists(p)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
