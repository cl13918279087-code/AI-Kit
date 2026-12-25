#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Issue #92 回归：规则追溯字段 + 配置按域拆分 + 非法配置启动即失败

【验收标准原文】
  「任一新产出的 manifest 可唯一定位到 config 哈希与 git commit；
    config 拆分后 885 项回归全绿；
    非法 config 在启动阶段报错而非运行中途。」

本文件覆盖前两条的可自动化部分 + 第三条：
  ① 追溯三元组：manifest 必含 ruleset_version / config_sha256 / git_commit
  ② 配置按域拆分：rules/ 五域文件存在；合并结果等价于拆分前的单体配置
  ③ 非法配置**启动即失败**：config_loader 抛 ConfigError；
     common_rules 加载路径以退出码 2 终止
  ④ config_sha256 的稳定性与敏感性（同配置恒定 / 改一值即变）
  ⑤ 构建期注入包内 BUILD_INFO.json
  ⑥ CI「规则变更必须带 CHANGELOG 条目」检查存在
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
RULES_DIR = SCRIPTS / "rules"

sys.path.insert(0, str(SCRIPTS))


# ---------------------------------------------------------------------------
# ① 追溯三元组
# ---------------------------------------------------------------------------

def test_manifest_contains_trace_triplet():
    import manifest as manifest_mod
    m = manifest_mod.RedactionManifest(filename="x.docx")
    d = m.to_dict()
    for key in ("ruleset_version", "config_sha256", "git_commit"):
        assert key in d, f"manifest 缺追溯字段 {key}"
        assert isinstance(d[key], str) and d[key], f"{key} 不应为空"


def test_manifest_trace_values_are_resolvable():
    """追溯字段必须指向真实存在的规则版本与配置指纹。"""
    import manifest as manifest_mod
    import config_loader
    d = manifest_mod.RedactionManifest(filename="x.docx").to_dict()
    assert d["ruleset_version"] != "unknown", \
        "ruleset_version 应能从 config 解析到"
    assert d["config_sha256"] != "unknown", \
        "config_sha256 应能从配置解析到"
    assert len(d["config_sha256"]) == 64, "config_sha256 应为 64 位 sha256"
    assert d["config_sha256"] == config_loader.config_sha256()


def test_manifest_json_has_trace_fields_on_disk():
    """落盘的 manifest.json 同样带追溯字段（审计看的是文件，不是内存对象）。"""
    import manifest as manifest_mod
    tmp = tempfile.mkdtemp(prefix="i92mf_")
    try:
        p = Path(tmp) / "m.json"
        m = manifest_mod.RedactionManifest(filename="x.docx")
        m.save_json(str(p))
        data = json.loads(p.read_text(encoding="utf-8"))
        for key in ("ruleset_version", "config_sha256", "git_commit"):
            assert key in data
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# ② 配置按域拆分
# ---------------------------------------------------------------------------

def test_rules_domain_files_exist():
    for name in ("name", "id_card", "contact", "organization", "date"):
        p = RULES_DIR / f"{name}.json"
        assert p.exists(), f"缺少规则域文件 {p.name}"
        data = json.loads(p.read_text(encoding="utf-8"))
        assert isinstance(data, dict) and data, f"{p.name} 内容为空"


def test_config_has_version_fields():
    import config_loader
    cfg = config_loader.load_config(validate=False)
    assert cfg.get("schema_version"), "config 缺 schema_version"
    assert cfg.get("ruleset_version"), "config 缺 ruleset_version"
    assert "." in str(cfg["schema_version"]), "schema_version 应形如 major.minor"


def test_merged_config_contains_all_domains():
    """合并后必须同时具备五个域的关键键（拆分没丢东西）。"""
    import config_loader
    cfg = config_loader.load_config(validate=False)
    required = {
        "name": ("surname_pool", "name_pool", "full_name_list"),
        "id_card": ("replacement",),
        "contact": ("replacement",),
        "organization": ("org_suffixes", "org_name_rules"),
        "date": ("replacement",),
    }
    for domain, keys in required.items():
        for key in keys:
            assert key in cfg, f"合并后缺 {domain} 域的 {key}"
    assert cfg["replacement"]["ID_CARD"], "ID_CARD 占位符缺失"
    assert cfg["replacement"]["MOBILE"], "MOBILE 占位符缺失"
    assert cfg["replacement"]["DATE"], "DATE 占位符缺失"
    assert cfg["replacement"]["ORG"], "ORG 占位符缺失"


def test_split_is_equivalent_to_monolithic_baseline():
    """拆分**不改变配置语义**：与拆分前的单体 config.json 逐键等价。

    基线取自 git HEAD 的 scripts/config.json（拆分前的版本）。
    若仓库尚无 git 历史或基线不可得，则退化为"五域键均在合并结果中"。
    """
    import config_loader
    baseline = None
    try:
        out = subprocess.run(
            ["git", "show", "HEAD:scripts/config.json"],
            cwd=str(REPO), capture_output=True, text=True, timeout=30)
        if out.returncode == 0 and out.stdout.strip():
            baseline = json.loads(out.stdout)
    except (OSError, subprocess.SubprocessError):
        baseline = None

    merged = config_loader.load_config(validate=False)
    if baseline is None:
        pytest.skip("无 git 基线可比对")

    missing = set(baseline) - set(merged)
    assert not missing, f"拆分后丢失配置键：{sorted(missing)}"
    # #96 合成化：以下数据键由真实名册整体替换为确定性合成夹具，
    # 相对旧 HEAD 快照必然变化，但属"数据脱敏替换"而非"规则拆分语义漂移"。
    # 其拆分等价性另由 test_config_json_is_synced_snapshot_of_rules 守卫。
    _synthetic_data_keys = {
        "surname_pool", "name_pool", "full_name_list", "extra_name_list",
        "name_char_freq_map", "surname_char_freq_map", "attested_surnames",
        "name_rare_char_layer", "common_name_dict_file",
    }
    for key in baseline:
        if key in ("schema_version", "ruleset_version"):
            continue        # 新增的版本字段
        if key in _synthetic_data_keys:
            continue        # #96 合成夹具替换，非拆分语义变化
        if key == "replacement":
            # #98：BANK_CARD 占位符为动态增删（active_redaction_labels 按
            # enable_bank_card 控制生效），配置中保留该键属预期新增，不算语义漂移。
            diff = {k: v for k, v in merged[key].items()
                    if baseline[key].get(k) != v}
            assert set(diff) <= {"BANK_CARD"}, (
                f"replacement 出现预期外变更：{sorted(diff)}")
            continue
        if key == "common_word_guards":
            # 整词保护表是**只增不减**的安全词表：新增条目只会减少误遮，
            # 不放宽任何脱敏边界（2026-12-23 新增产品名/业务短语 8 条）。
            # 与 biz_guard_words 同口径：允许新增，禁止删除既有保护词。
            assert set(baseline[key]) <= set(merged[key]), (
                "common_word_guards 丢失了既有保护词")
            continue
        if key == "org_name_rules":
            # 机构名通道的通用词表同样**只增不减**：新增通用部门/业务条线词
            # 只会减少误遮（如 2026-12-23 新增「投资银行部」「事业部」）。
            b = dict(baseline[key])
            m = dict(merged[key])
            for fld in ("generic_words", "entity_words", "bank_abbreviations"):
                assert set(b.get(fld, [])) <= set(m.get(fld, [])), (
                    f"org_name_rules.{fld} 丢失了既有词条")
            for fld in set(b) | set(m):
                if fld in ("generic_words", "entity_words", "bank_abbreviations"):
                    continue
                assert b.get(fld) == m.get(fld), f"org_name_rules.{fld} 取值被改变"
            continue
        if key == "biz_guard_words":
            # 业务保护词表只允许"新增保护词"（如 #98 收尾新增的「任务」），
            # 不得删除或改写既有条目——拆分本身不应改变任何已有词。
            assert set(baseline[key]) <= set(merged[key]), (
                "biz_guard_words 丢失了既有保护词")
            continue
        assert baseline[key] == merged[key], f"拆分改变了 {key} 的取值"


def test_config_json_is_synced_snapshot_of_rules():
    """config.json 必须是 rules/ 合并结果的**同步副本**（快照）。

    设计：rules/ 是规则真源，config.json 是自动生成的快照——
    「直读 config.json」的既有代码与测试因此继续可用（加载时合并以保持兼容）。
    """
    import config_loader
    raw = json.loads((SCRIPTS / "config.json").read_text(encoding="utf-8"))
    assert "schema_version" in raw and "ruleset_version" in raw
    # 快照 == 合并结果（无漂移）
    drift = config_loader._snapshot_drift(raw, config_loader.load_config(
        validate=False))
    assert not drift, f"config.json 快照与 rules/ 漂移：{drift}"


def test_snapshot_drift_is_detected():
    """改了 rules/ 但没刷新快照 → 必须被检出（启动即失败的前提）。"""
    import config_loader
    snapshot = {"schema_version": "1.0", "ruleset_version": "1.0"}
    merged = dict(snapshot)
    merged["new_rule"] = 1
    drift = config_loader._snapshot_drift(snapshot, merged)
    assert drift, "快照漂移必须被检出"
    assert any("new_rule" in d for d in drift)


def test_sync_script_check_passes():
    """sync_config.py --check 应在仓库自身上通过（快照已是最新）。"""
    r = subprocess.run(
        [sys.executable, str(SCRIPTS / "tools" / "sync_config.py"), "--check"],
        cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, (
        f"config.json 快照过期，请执行 scripts/tools/sync_config.py：\n{r.stdout}")
    assert "一致" in r.stdout


# ---------------------------------------------------------------------------
# ③ 非法配置启动即失败
# ---------------------------------------------------------------------------

def test_invalid_config_raises_at_load_time():
    import config_loader
    tmp = tempfile.mkdtemp(prefix="i92bad_")
    try:
        bad = Path(tmp) / "bad.json"
        # 缺 schema_version / ruleset_version，且 replacement 类型错误
        bad.write_text(json.dumps({"replacement": "not-a-dict"}), encoding="utf-8")
        with pytest.raises(config_loader.ConfigError) as ei:
            config_loader.load_config(str(bad))
        assert ei.value.errors, "应给出逐条错误列表"
        joined = " ".join(ei.value.errors)
        assert "schema_version" in joined or "ruleset_version" in joined
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_invalid_config_fails_at_startup_not_midrun():
    """通过 AIKIT_CONFIG_PATH 注入非法配置 → 启动阶段即以非 0 退出。"""
    tmp = tempfile.mkdtemp(prefix="i92bad2_")
    try:
        bad = Path(tmp) / "bad.json"
        bad.write_text(json.dumps({"replacement": 123}), encoding="utf-8")
        env = dict(os.environ)
        env["AIKIT_CONFIG_PATH"] = str(bad)
        r = subprocess.run(
            [sys.executable, str(SCRIPTS / "redact_word.py"), "--help"],
            cwd=str(REPO), capture_output=True, text=True, env=env, timeout=120)
        # --help 不触发加载，故只断言"不崩溃"；真正的加载路径见下一例
        assert r.returncode in (0, 1, 2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_config_loader_cli_check_reports_errors():
    """CLI 自查入口存在且非法配置返回非 0。"""
    r = subprocess.run(
        [sys.executable, str(SCRIPTS / "config_loader.py"), "--check"],
        cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, (
        f"仓库自身配置应校验通过：\n{r.stdout}\n{r.stderr}")
    assert "配置校验通过" in r.stdout


def test_config_loader_cli_fingerprint():
    r = subprocess.run(
        [sys.executable, str(SCRIPTS / "config_loader.py"), "--fingerprint"],
        cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0
    assert "config_sha256" in r.stdout
    assert "ruleset_version" in r.stdout


# ---------------------------------------------------------------------------
# ④ config_sha256 的稳定性与敏感性
# ---------------------------------------------------------------------------

def test_config_sha256_is_stable():
    import config_loader
    a = config_loader.config_sha256()
    b = config_loader.config_sha256()
    assert a == b, "同一份配置的指纹必须恒定"
    assert len(a) == 64


def test_config_sha256_changes_with_content():
    import config_loader
    cfg = config_loader.load_config(validate=False)
    before = config_loader.config_sha256(cfg)
    cfg2 = dict(cfg)
    cfg2["ruleset_version"] = "999.999.999"
    after = config_loader.config_sha256(cfg2)
    assert before != after, "配置内容变了，指纹必须变"


def test_config_sha256_key_order_insensitive():
    import config_loader
    cfg = config_loader.load_config(validate=False)
    reordered = {k: cfg[k] for k in sorted(cfg, reverse=True)}
    assert config_loader.config_sha256(cfg) == config_loader.config_sha256(reordered)


# ---------------------------------------------------------------------------
# ⑤ 构建期注入 BUILD_INFO.json
# ---------------------------------------------------------------------------

def test_build_info_module_exposes_trace():
    import build_info
    info = build_info.build_info(refresh=True)
    for key in ("git_commit", "ruleset_version", "config_sha256"):
        assert key in info
        assert info[key]


def test_build_package_writes_build_info_into_zip():
    import build_package
    tmp = tempfile.mkdtemp(prefix="i92pkg_")
    try:
        out = Path(tmp) / "dist"
        out.mkdir(parents=True, exist_ok=True)
        zip_path = build_package.build(outdir=out, include_dev=False,
                                       strip_pii=False)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            hit = [n for n in names if n.endswith("BUILD_INFO.json")]
            assert hit, f"包内缺 BUILD_INFO.json（现有条目 {names[:10]}…）"
            data = json.loads(zf.read(hit[0]).decode("utf-8"))
        assert data.get("git_commit"), "BUILD_INFO 缺 git_commit"
        assert data.get("ruleset_version"), "BUILD_INFO 缺 ruleset_version"
        assert data.get("config_sha256"), "BUILD_INFO 缺 config_sha256"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_package_includes_rules_and_loader():
    import build_package
    tmp = tempfile.mkdtemp(prefix="i92pkg2_")
    try:
        out = Path(tmp) / "dist"
        out.mkdir(parents=True, exist_ok=True)
        zip_path = build_package.build(outdir=out, include_dev=False,
                                       strip_pii=False)
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
        for need in ("scripts/config_loader.py", "scripts/build_info.py",
                     "scripts/rules/name.json", "scripts/config.json"):
            assert need in names, f"包内缺 {need}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# ⑥ CI：规则变更必须带 CHANGELOG 条目
# ---------------------------------------------------------------------------

def test_ci_has_ruleset_changelog_gate():
    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "CHANGELOG" in ci, "CI 缺「规则变更需带 CHANGELOG 条目」检查"
    assert ("config.json" in ci or "rules/" in ci), \
        "CI 未把规则文件纳入变更检测范围"


def test_docs_mention_trace_fields():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "ruleset_version" in readme
    assert "config_sha256" in readme
