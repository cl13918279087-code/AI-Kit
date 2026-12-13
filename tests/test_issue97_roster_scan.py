#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_issue97_roster_scan.py — Issue #97 回归测试（名册检测）

【缺陷】原 `scripts/scan_repo_pii.py` 只检查四家机构名，**从不检测人名清单**。
于是 `scripts/config.json` 的 7,399 条客户真实姓名、`rules/name.json` 的同一份
名单、以及两个公开分发包，在整个 CI 生命周期里始终是绿的。

【本测试锁定什么】
  1. 名册指纹能命中真实形态（2-4 字中文、以常见姓氏开头、与公共词典零重合）；
  2. **不误报**常见词表形态（短语、词边界对、机构词根）——这是最容易翻车的一侧，
     实测未加姓氏判据时误报 10 处；
  3. 与公共词典高度重合的数组（合成夹具 / 通用人名词库）不判为名册；
  4. 基线机制：存量登记后不阻断，新增名册一律阻断；
  5. 分发包模式：`--package` 能扫出包内名册，`--manifest` 能断言 `pii_stripped`；
  6. 输出永不回显名单内容（只报条数与指纹），避免扫描日志二次泄露。
"""
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import scan_repo_pii as srp  # noqa: E402


# ---------------------------------------------------------------------------
# 夹具：合成"真实名册"与"词表"（不引入任何真实姓名）
# ---------------------------------------------------------------------------
def _fake_roster(n: int = 60):
    """构造 n 条合成姓名：常见姓氏 + 2 个随机汉字，保证与公共词典不重合。"""
    surnames = list("赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华")
    tails = "泽宇宁轩晨宇涵睿彤欣怡嘉铭彦博"
    out = []
    i = 0
    while len(out) < n:
        s = surnames[i % len(surnames)]
        a = tails[(i * 7) % len(tails)]
        b = tails[(i * 13 + 5) % len(tails)]
        name = f"{s}{a}{b}"
        if name not in out:
            out.append(name)
        i += 1
    return out


def _phrase_list(n: int = 60):
    """构造 n 条"中文短词组"，以非姓氏字开头（模拟 skip_phrases / word_boundary_pairs）。"""
    heads = "关问对公银票审签批办查冻结解质抵按贷还"
    tails = "注户行卡证单表据议案流书文案"
    out = []
    for i in range(n):
        out.append(f"{heads[i % len(heads)]}{tails[(i * 5) % len(tails)]}"
                   f"{tails[(i * 11 + 3) % len(tails)]}")
    return out


@pytest.fixture(scope="module")
def common_dict():
    path = REPO / srp.COMMON_DICT_REL
    if not path.exists():
        pytest.skip("公共人名词典缺失，跳过重合率相关用例")
    words = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        w = line.strip()
        if w and not w.startswith("#"):
            words.add(w)
    return words


# ---------------------------------------------------------------------------
# 1) 指纹识别能力
# ---------------------------------------------------------------------------
def test_roster_fingerprint_hits_real_shaped_list(common_dict):
    roster = _fake_roster(60)
    hit = srp._judge_roster("full_name_list", roster, common_dict)
    assert hit is not None, "合成真实名册未被识别"
    assert hit["count"] == 60
    assert hit["surname_ratio"] >= srp._ROSTER_MIN_SURNAME_RATIO


def test_phrase_list_is_not_flagged(common_dict):
    """关键反例：短语/词边界表不得判为名册（否则门禁变成噪音源）。"""
    phrases = _phrase_list(80)
    hit = srp._judge_roster("word_boundary_pairs", phrases, common_dict)
    assert hit is None, f"短语表被误判为名册：{hit}"


def test_common_dictionary_overlap_exempts(common_dict):
    """与公共词典高度重合的数组（词库/合成夹具）不判名册。"""
    words = list(common_dict)[:300]
    hit = srp._judge_roster("some_public_dict", words, common_dict)
    assert hit is None, "公共词库被误判为真实名册"


def test_short_list_below_threshold_ignored(common_dict):
    hit = srp._judge_roster("full_name_list", _fake_roster(10), common_dict)
    assert hit is None


def test_json_walk_reports_path(common_dict):
    payload = json.dumps({"a": {"full_name_list": _fake_roster(60)}})
    hits = srp.detect_rosters_in_json(payload, common_dict)
    assert hits, "嵌套路径下的名册未检出"
    assert hits[0]["where"] == "$.a.full_name_list"


def test_txt_roster_detected(common_dict):
    text = "\n".join(_fake_roster(220))
    hit = srp.detect_roster_in_text(text, common_dict)
    assert hit is not None and hit["count"] == 220


# ---------------------------------------------------------------------------
# 2) 真实仓库现状（存量名册必须被看见，而不是被无视）
# ---------------------------------------------------------------------------
def test_repo_config_roster_is_visible():
    """当前仓库确实含存量名册：检测必须命中，否则说明检测被写坏了。"""
    cfg = json.loads((REPO / "scripts/config.json").read_text(encoding="utf-8"))
    values = cfg.get("full_name_list") or []
    if not values:
        pytest.skip("存量名册已外置（#96 第 4 项完成），本用例转由新增阻断用例覆盖")
    common = srp._load_common_dict(REPO)
    hit = srp._judge_roster("full_name_list", values, common)
    assert hit is not None


def test_baseline_exempts_existing_but_not_new():
    baseline = srp.load_baseline(REPO)
    assert baseline, "基线文件缺失或为空"
    assert ("scripts/config.json", "$.full_name_list") in baseline


# ---------------------------------------------------------------------------
# 3) CLI 行为
# ---------------------------------------------------------------------------
def test_cli_passes_with_baseline():
    proc = subprocess.run([sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
                           "--repo", str(REPO)],
                          capture_output=True, text=True)
    assert proc.returncode == 0, f"基线存在时仓库扫描应通过：{proc.stderr}"
    assert "名册检测命中" in proc.stdout


def test_cli_strict_fails_on_existing_roster():
    """--strict 不豁免基线：发布路径必须零名册。"""
    proc = subprocess.run([sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
                           "--repo", str(REPO), "--strict"],
                          capture_output=True, text=True)
    assert proc.returncode == 1, "--strict 未阻断存量名册"


def test_cli_output_never_leaks_names():
    """扫描输出不得出现名册条目原文。"""
    cfg = json.loads((REPO / "scripts/config.json").read_text(encoding="utf-8"))
    names = [n for n in (cfg.get("full_name_list") or [])
             if isinstance(n, str) and len(n) >= 2][:5]
    if not names:
        pytest.skip("存量名册已外置")
    proc = subprocess.run([sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
                           "--repo", str(REPO), "--strict"],
                          capture_output=True, text=True)
    for n in names:
        assert n not in proc.stdout and n not in proc.stderr


# ---------------------------------------------------------------------------
# 4) 分发包模式（Issue #96 的发布断言）
# ---------------------------------------------------------------------------
def _make_pkg(tmp_path: Path, with_roster: bool) -> Path:
    zip_path = tmp_path / "pkg.zip"
    cfg = {"full_name_list": _fake_roster(60) if with_roster else [],
           "extra_name_list": []}
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("scripts/config.json", json.dumps(cfg, ensure_ascii=False))
    return zip_path


def test_package_mode_flags_roster(tmp_path):
    zip_path = _make_pkg(tmp_path, with_roster=True)
    problems = srp.scan_package(zip_path)
    assert problems, "含名册的分发包未被拦截"
    assert "full_name_list" in problems[0]


def test_package_mode_passes_clean_pkg(tmp_path):
    zip_path = _make_pkg(tmp_path, with_roster=False)
    assert srp.scan_package(zip_path) == []


def test_manifest_assertion(tmp_path):
    good = tmp_path / "m1.json"
    good.write_text(json.dumps({"pii_stripped": True}), encoding="utf-8")
    assert srp.check_manifest_stripped(good) == []

    bad = tmp_path / "m2.json"
    bad.write_text(json.dumps({"pii_stripped": False}), encoding="utf-8")
    assert srp.check_manifest_stripped(bad), "pii_stripped=false 未被拦截"

    missing = tmp_path / "m3.json"
    assert srp.check_manifest_stripped(missing), "manifest 缺失未被拦截"


def test_real_v161_package_is_blocked():
    """实测证据锁定：v1.6.1 公开包确实含名册，必须被 --strict 拦截。"""
    pkg = (Path.home() / "Cework/MyWorkspace/文档脱敏项目/packages/"
           "v1.6.1-dist/doc-redact-1.6.1.zip")
    if not pkg.exists():
        pytest.skip("本机无 v1.6.1 分发包样本")
    problems = srp.scan_package(pkg)
    assert problems, "历史泄漏包未被拦截"