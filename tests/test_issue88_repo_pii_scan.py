#!/usr/bin/env python3
"""
test_issue88_repo_pii_scan.py — Issue #88 回归测试（公开仓库敏感物治理）

Issue #88《公开仓库 config.json 保留真实目标机构名（P1）》的验收闭环：

  1. `scripts/config.json` 的 `bank_names` 必须为空列表，目标机构名只允许
     经 `bank_names_file` / `AIKIT_BANK_NAMES` **外部注入**；
  2. 仓库内不得残留真实目标机构名的字面量（config / README / docs / 测试夹具
     / 脚本 / 基准语料 一律不得出现）；
  3. CI 常驻「仓库敏感物扫描」job（scripts/scan_repo_pii.py），词表由外部注入、
     本身不入库；内置结构检查恒生效。

【#88 连带修复的结构性回归】
Issue #88 要求清空 config.json 的内联 `bank_names`。而整改前
`scripts/common_rules.py` 把**整段银行规则**（11c 通用兜底 / 11b 分支行 /
D-12 前缀豁免 / D9 前导词剥离 / 11d 地名）包在 `if bank_names:` 里——
一旦内联名单清空，这些规则会**整块失效**，所有银行名全面漏脱。
本文件用 `test_generic_bank_rule_survives_empty_config` 等用例锁定
「通用银行规则无条件生效、仅配置化专名受名单驱动」这一新结构。

【词表不入库原则】
本文件不出现任何真实机构名字面量：内置敏感物清单在运行时由「片段拼接」
构造（见 `_LEAK_TOKENS`），与 scripts/scan_repo_pii.py 保持同构。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import common_rules as cr  # noqa: E402


# ---------------------------------------------------------------------------
# 内置敏感物清单（运行时拼接，源码中不出现字面量）
# ---------------------------------------------------------------------------

_LEAK_TOKENS = [
    "郑" + "州" + "银" + "行",
    "海" + "峡" + "银" + "行",
    "中" + "原" + "银" + "行",
    "福" + "建" + "海" + "峡" + "银" + "行",
]

# 中性占位机构名（用于覆盖「配置化专名」路径）
NEUTRAL_BANKS = ["示例甲银行", "示例乙银行", "示例丙银行"]


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

@pytest.fixture()
def tmpdir():
    """自建临时目录（沙箱下 pytest 内置 tmp_path 可能报 EEXIST）。"""
    d = tempfile.mkdtemp(prefix="issue88_")
    try:
        yield Path(d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture()
def base_config():
    """基线配置快照（供注入/还原）。"""
    return json.loads(json.dumps(cr.get_config(), ensure_ascii=False))


def _use_config(cfg):
    cr._CONFIG_CACHE = cfg
    cr.reset_patterns()


# ---------------------------------------------------------------------------
# 1. config.json 结构：内联名单必须为空
# ---------------------------------------------------------------------------

def test_config_bank_names_is_empty():
    """config.json 的 bank_names 必须是空列表（目标机构名不入库）。"""
    cfg = json.loads((REPO / "scripts" / "config.json").read_text(encoding="utf-8"))
    assert "bank_names" in cfg, "config.json 缺少 bank_names 键"
    assert cfg["bank_names"] == [], f"bank_names 仍内联目标机构名：{cfg['bank_names']!r}"


def test_config_bank_names_file_exists():
    """config.json 必须指向外部清单文件，且该文件存在。"""
    cfg = json.loads((REPO / "scripts" / "config.json").read_text(encoding="utf-8"))
    rel = str(cfg.get("bank_names_file") or "").strip()
    assert rel, "config.json 缺少 bank_names_file"
    assert (REPO / rel).exists(), f"bank_names_file 指向的文件不存在：{rel}"


def test_bank_names_template_is_empty():
    """外部清单模板不得内联任何目标机构名。"""
    rel = json.loads((REPO / "scripts" / "config.json").read_text(
        encoding="utf-8"))["bank_names_file"]
    text = (REPO / rel).read_text(encoding="utf-8")
    body = [ln.strip() for ln in text.splitlines()
            if ln.strip() and not ln.strip().startswith("#")]
    assert not body, f"外部清单模板不应预填条目：{body!r}"
    for tok in _LEAK_TOKENS:
        assert tok not in text, f"外部清单模板残留敏感物：{tok}"


# ---------------------------------------------------------------------------
# 2. 仓库零命中
# ---------------------------------------------------------------------------

def _tracked_files():
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"],
                         capture_output=True, check=False)
    if out.returncode != 0 or not out.stdout:
        pytest.skip("非 git 仓库或 git 不可用，跳过跟踪文件扫描")
    return [REPO / p for p in out.stdout.decode("utf-8").split("\0") if p]


def test_repo_has_no_leak_tokens():
    """被跟踪文件中不得出现真实目标机构名字面量。"""
    hits = []
    for f in _tracked_files():
        try:
            if f.stat().st_size > 4 * 1024 * 1024:
                continue
            raw = f.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for tok in _LEAK_TOKENS:
            if tok in text:
                hits.append(f"{f.relative_to(REPO).as_posix()}")
                break
    assert not hits, f"仓库仍残留目标机构名字面量：{hits}"


def test_scanner_script_exists():
    """CI 扫描器脚本必须存在且可执行。"""
    p = REPO / "scripts" / "scan_repo_pii.py"
    assert p.exists(), "缺少 scripts/scan_repo_pii.py"
    assert p.stat().st_size > 0


# ---------------------------------------------------------------------------
# 3. CI 扫描器行为
# ---------------------------------------------------------------------------

def _run_scanner(*args):
    return subprocess.run(
        [sys.executable, str(REPO / "scripts" / "scan_repo_pii.py"), *args],
        capture_output=True, text=True, cwd=str(REPO), check=False,
    )


def test_scanner_passes_on_current_repo():
    """当前仓库必须通过扫描（job 常绿）。"""
    r = _run_scanner()
    assert r.returncode == 0, f"扫描器未通过：\n{r.stdout}\n{r.stderr}"


def test_scanner_detects_injected_word():
    """注入一个仓库中确实存在的词 → 扫描必须失败（证明扫描器不是空跑）。"""
    r = _run_scanner("--words", NEUTRAL_BANKS[0])
    assert r.returncode == 1, f"扫描器未能检出注入词：\n{r.stdout}\n{r.stderr}"
    assert "命中敏感词" in (r.stdout + r.stderr)


def test_scanner_accepts_external_wordfile(tmpdir):
    """外部词表文件（不入库）生效：命中即失败。"""
    wf = tmpdir / "words.txt"
    wf.write_text(NEUTRAL_BANKS[0] + "\n", encoding="utf-8")
    r = _run_scanner("--wordfile", str(wf))
    assert r.returncode == 1, f"词表文件未生效：\n{r.stdout}\n{r.stderr}"


def test_scanner_detects_nonempty_config_shape(tmpdir):
    """结构检查：bank_names 非空即失败（不依赖词表）。"""
    cfg_dir = tmpdir / "repo"
    (cfg_dir / "scripts").mkdir(parents=True)
    cfg = json.loads((REPO / "scripts" / "config.json").read_text(encoding="utf-8"))
    cfg["bank_names"] = [NEUTRAL_BANKS[0]]
    (cfg_dir / "scripts" / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    r = _run_scanner("--repo", str(cfg_dir))
    assert r.returncode == 1, f"非空 bank_names 未被结构检查拦截：\n{r.stdout}\n{r.stderr}"


# ---------------------------------------------------------------------------
# 4. 外部注入仍生效（内联清空 ≠ 功能失效）
# ---------------------------------------------------------------------------

def test_bank_names_file_injection(tmpdir, base_config):
    """bank_names_file 外部注入 → 目标机构名进入脱敏名单。"""
    f = tmpdir / "banks.txt"
    f.write_text("\n".join(NEUTRAL_BANKS) + "\n", encoding="utf-8")
    os.environ["AIKIT_BANK_NAMES"] = str(f)
    try:
        cfg = json.loads(json.dumps(base_config, ensure_ascii=False))
        cfg["bank_names"] = []
        _use_config(cfg)
        names = cr._get_bank_names(cfg)
        assert names == NEUTRAL_BANKS, f"外部注入未生效：{names!r}"
        out = cr.apply_redactions(f"{NEUTRAL_BANKS[0]}新一代项目")
        assert NEUTRAL_BANKS[0] not in out, f"外部注入的机构名未脱敏：{out!r}"
        assert "XX银行" in out, f"占位符不对：{out!r}"
    finally:
        os.environ.pop("AIKIT_BANK_NAMES", None)
        _use_config(base_config)


def test_config_bank_name_still_exempt_from_prefix_guard(base_config):
    """D-12：配置化专名显式豁免前缀保护规则（清空内联后由注入驱动）。"""
    cfg = json.loads(json.dumps(base_config, ensure_ascii=False))
    cfg["bank_names"] = list(NEUTRAL_BANKS)
    _use_config(cfg)
    try:
        out = cr.apply_redactions(f"关于{NEUTRAL_BANKS[0]}")
        assert out == "关于XX银行", f"配置化专名前缀豁免失效：{out!r}"
    finally:
        _use_config(base_config)


# ---------------------------------------------------------------------------
# 5. 结构性回归：通用银行规则必须无条件生效
# ---------------------------------------------------------------------------

def test_generic_bank_rule_survives_empty_config(base_config):
    """bank_names 清空后，通用兜底「2-6 汉字 + 银行」仍必须生效。

    这是 #88 的关键回归点：整改前整段银行规则被 `if bank_names:` 包裹，
    清空内联名单会导致所有银行名（含未列入名单者）全面漏脱。
    """
    cfg = json.loads(json.dumps(base_config, ensure_ascii=False))
    cfg["bank_names"] = []
    cfg["bank_names_file"] = ""
    _use_config(cfg)
    try:
        for name in ("宁夏银行", "示例甲银行", "某城银行"):
            out = cr.apply_redactions(name)
            assert name not in out, f"通用兜底失效（漏脱）：{name} -> {out!r}"
            assert "XX银行" in out, f"占位符不对：{name} -> {out!r}"
    finally:
        _use_config(base_config)


def test_bank_generic_keep_still_protected(base_config):
    """泛称/业态词不得因名单清空而误伤。"""
    cfg = json.loads(json.dumps(base_config, ensure_ascii=False))
    cfg["bank_names"] = []
    cfg["bank_names_file"] = ""
    _use_config(cfg)
    try:
        for keep in ("人民银行", "手机银行", "各农商银行", "微信银行"):
            src = f"{keep}相关业务"
            out = cr.apply_redactions(src)
            assert out == src, f"泛称/业态词被误伤：{src!r} -> {out!r}"
    finally:
        _use_config(base_config)


def test_branch_and_location_rules_independent_of_bank_names(base_config):
    """11b/11c 分支行与 11d 地名规则不应被 bank_names 条件牵连。"""
    cfg = json.loads(json.dumps(base_config, ensure_ascii=False))
    cfg["bank_names"] = []
    cfg["bank_names_file"] = ""
    _use_config(cfg)
    try:
        out = cr.apply_redactions("总行、分行")
        assert "XX分行" in out, f"独立分支行词规则失效：{out!r}"
        out2 = cr.apply_redactions("郑州市")
        assert "XX市" in out2, f"地名规则失效：{out2!r}"
    finally:
        _use_config(base_config)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
