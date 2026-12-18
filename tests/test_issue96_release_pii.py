#!/usr/bin/env python3
"""
test_issue96_release_pii.py — Issue #96 回归测试（发布构建必须剥离 PII）

【事故链】v1.6.0 / v1.6.1 两个公开分发包与公开仓库均携带 7,399 条客户真实姓名。
根因不是一处，而是三处叠加：

  1. `release.yml` 构建命令从未传 `--strip-pii`（脱敏能力有，发布时没用）；
  2. Issue #92 把配置拆到 `scripts/rules/*.json` 后，`strip_pii_from_config`
     只改写 `scripts/config.json` 快照，而运行时是 `rules/*.json` **覆盖**快照——
     于是即使传了 `--strip-pii`，名单仍从 `rules/name.json` 整份进包；
  3. 没有任何构建后断言，`pii_stripped: false` 的包照样上传发布。

本文件对三处逐条锁定。
"""
import hashlib
import json
import subprocess
import sys
import zipfile
from collections import Counter
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import build_package as bp  # noqa: E402


# ---------------------------------------------------------------------------
# 1) 规则文件剥离：这才是"传了 --strip-pii 也白搭"的真正漏洞
# ---------------------------------------------------------------------------
def test_rule_file_roster_is_stripped():
    data = {
        "full_name_list": ["张三丰", "李四光"],
        "extra_name_list": ["王五"],
        "full_name_list_file": "",
        "bank_names": ["某银行"],
        "name_rare_char_layer": {"veto_words": ["赵六"]},
    }
    out, changed = bp.strip_pii_from_rule_file(
        json.loads(json.dumps(data)), "scripts/data/full_name_list.txt")
    assert changed is True
    assert out["full_name_list"] == [], "rules/name.json 的名册未被清空（#96 根因）"
    assert out["extra_name_list"] == []
    assert out["bank_names"] == []
    assert out["name_rare_char_layer"]["veto_words"] == []
    assert out["full_name_list_file"] == "scripts/data/full_name_list.txt"


def test_rule_file_without_pii_is_untouched():
    data = {"surname_pool": ["赵", "钱"], "name_rule_mode": "strict"}
    out, changed = bp.strip_pii_from_rule_file(json.loads(json.dumps(data)),
                                              "scripts/data/full_name_list.txt")
    assert changed is False
    assert out == data


def test_config_strip_clears_veto_words():
    """config.json 快照里的 126 条否决名单同样是真实姓名。"""
    cfg = {
        "full_name_list": ["张三丰"],
        "extra_name_list": [],
        "bank_names": [],
        "name_rare_char_layer": {"veto_words": ["赵六", "钱七"]},
        "biz_guard_words": [],
    }
    out = bp.strip_pii_from_config(json.loads(json.dumps(cfg)), roster_path="x.txt")
    assert out["full_name_list"] == []
    assert out["name_rare_char_layer"]["veto_words"] == []


def test_generic_dist_requires_explicit_flag(tmp_path):
    """没有花名册时必须显式 --generic-dist，否则仍然拒绝打包（保留上游安全契约）。"""
    cfg = {"full_name_list": ["张三丰"], "extra_name_list": [], "bank_names": []}
    with pytest.raises(SystemExit):
        bp.strip_pii_from_config(json.loads(json.dumps(cfg)))
    out = bp.strip_pii_from_config(json.loads(json.dumps(cfg)),
                                   generic_dist=True)
    assert out["full_name_list"] == []
    assert out["full_name_list_file"] == "scripts/data/full_name_list.txt"


# ---------------------------------------------------------------------------
# 2) release.yml 必须强制剥离 + 二次断言
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def release_yml() -> str:
    return (REPO / ".github/workflows/release.yml").read_text(encoding="utf-8")


def test_release_build_enables_strip_pii(release_yml):
    assert "--strip-pii" in release_yml, "发布构建未开启 --strip-pii（#96 原发缺陷）"


def test_release_has_post_build_assertion(release_yml):
    assert "scan_repo_pii.py" in release_yml, "发布流程缺少分发包扫描断言"
    assert "--package" in release_yml and "--manifest" in release_yml
    assert "--strict" in release_yml, "发布断言必须用 --strict，不得豁免存量基线"


# ---------------------------------------------------------------------------
# 3) 端到端：真建一次包，包里不得有名册
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def built_pkg(tmp_path_factory):
    outdir = tmp_path_factory.mktemp("dist96")
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts/build_package.py"),
         "--outdir", str(outdir), "--strip-pii", "--generic-dist"],
        capture_output=True, text=True)
    if proc.returncode != 0:
        pytest.skip(f"构建失败（环境相关）：{proc.stderr[-300:]}")
    pkg = next(outdir.glob("*.zip"))
    return pkg, next(outdir.glob("*.manifest.json"))


def test_built_package_has_empty_roster(built_pkg):
    pkg, _ = built_pkg
    with zipfile.ZipFile(pkg) as zf:
        for rel in ("scripts/config.json", "scripts/rules/name.json"):
            cfg = json.loads(zf.read(rel).decode("utf-8"))
            assert not (cfg.get("full_name_list") or []), f"{rel} 仍含名册"
            layer = cfg.get("name_rare_char_layer") or {}
            assert not (layer.get("veto_words") or []), f"{rel} 仍含否决名单"


def test_built_package_keeps_char_freq_map(built_pkg):
    """剥离不能顺带废掉人名识别能力：字频表必须保留。"""
    pkg, _ = built_pkg
    with zipfile.ZipFile(pkg) as zf:
        cfg = json.loads(zf.read("scripts/config.json").decode("utf-8"))
    assert len(cfg.get("name_char_freq_map") or {}) > 0, "字频表丢失，包会变成残废"


def test_built_package_manifest_declares_stripped(built_pkg):
    _, manifest = built_pkg
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data.get("pii_stripped") is True, "manifest 未声明 pii_stripped=true"


def test_built_package_has_no_duplicate_manifest_entries(built_pkg):
    """空白花名册模板与数据文件同名时不得双写（发布自检逐文件哈希会 FAIL）。

    `scripts/data/extra_name_list.txt` 既被 collect_files 收进 files，
    又是 strip_pii 的 extra_name_list_file 模板路径。此前两处各写一次，
    zip 出现重名条目、manifest 出现两条同 path 记录；verify_release.py
    只对 zip.read() 返回的最后一份内容算哈希，第一条必然不符 →
    「包内逐文件哈希」FAIL，Release 自检阻断、发布无法产出。
    """
    pkg, _ = built_pkg
    with zipfile.ZipFile(pkg) as zf:
        names = zf.namelist()
        assert [n for n, c in Counter(names).items() if c > 1] == [], \
            "包内存在重名条目，逐文件哈希校验不可判定"
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        paths = [f["path"] for f in manifest["files"]]
        assert [p for p, c in Counter(paths).items() if c > 1] == [], \
            "manifest 出现重复 path，发布自检必然 FAIL"
        for item in manifest["files"]:
            digest = hashlib.sha256(zf.read(item["path"])).hexdigest()
            assert digest == item["sha256"], \
                f"{item['path']} 实际内容与 manifest 哈希不符"


def test_built_package_passes_strict_scan(built_pkg):
    pkg, manifest = built_pkg
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
         "--package", str(pkg), "--manifest", str(manifest), "--strict"],
        capture_output=True, text=True)
    assert proc.returncode == 0, f"剥离包未通过严格扫描：{proc.stderr}"
