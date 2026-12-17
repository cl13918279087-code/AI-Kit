#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# Issue #98 回归测试
# ---------------------------------------------------------------------------
# 背景：
#   #46「补充 G2 红线敏感信息脱敏规则（手机号/身份证/银行卡号）」以
#   「银行卡号需脱敏」为验收口径立案并关闭；#84 改进 1 按「与标准版口径统一」
#   移除了银行卡规则与 REDACTION_LABELS["BANK_CARD"] 条目，但**未在 #46 留痕**，
#   致后续查看 #46 的人误判为能力缺失。
#
# 本 Issue 不要求恢复银行卡脱敏能力（会引发大面积误伤），只要求：
#   1. 默认口径不变（产物保留卡号原文），且**行为与文档一致**；
#   2. 提供**显式开关**（config.json.enable_bank_card），可按需开启，
#      开启时标签表同步恢复 BANK_CARD 条目（标签表 ⇔ 生效规则严格一致）；
#   3. 文档（SKILL.md / README.md / references/*）在"不脱敏清单"条目上
#      **含启用方式提示**，并登记为已知限制；
#   4. #46 补口径变更说明（由发布流程回评留痕，本测试校验交叉引用就位）。
#
# 运行：python3 -m pytest -q tests/test_issue98_bank_card_scope.py
# ---------------------------------------------------------------------------

import json
import os
import re
import subprocess
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import common_rules as cr  # noqa: E402


# ---------------------------------------------------------------------------
# 辅助：在隔离配置下加载 common_rules（避免污染仓库真实 config.json）
# ---------------------------------------------------------------------------

def _with_bank_card(enabled: bool):
    """构造一份 enable_bank_card 指定值的临时配置，返回其路径。"""
    cfg = json.loads(
        open(os.path.join(_ROOT, "scripts", "config.json"),
             encoding="utf-8").read()
    )
    cfg["enable_bank_card"] = enabled
    fd, tmp = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    return tmp


def _run_with_bank_card(enabled: bool, probe: str):
    """在子进程里以指定开关运行探针，规避规则缓存污染。

    `probe` 为探针名（见 _PROBES），以字符串传入而非 lambda 源码，
    避免 lambda 的 repr 不是合法 Python 源码这一坑。
    """
    tmp = _with_bank_card(enabled)
    code = (
        "import sys, json, os\n"
        f"sys.path.insert(0, {os.path.join(_ROOT, 'scripts')!r})\n"
        f"os.environ['AIKIT_CONFIG_PATH'] = {tmp!r}\n"
        "import common_rules as cr\n"
        f"probe = {probe!r}\n"
        "if probe == 'redact':\n"
        "    out = {'账号': cr.apply_redactions('账号6222021234567890123'),\n"
        "           '卡号全角冒号': cr.apply_redactions('卡号：6222021234567890123'),\n"
        "           '账户为': cr.apply_redactions('账户为6222021234567890'),\n"
        "           '带空格': cr.apply_redactions('账号 6222021234567890123')}\n"
        "elif probe == 'nocontext':\n"
        "    out = {'裸串': cr.apply_redactions('6222021234567890123'),\n"
        "           '订单号': cr.apply_redactions('订单号6222021234567890123')}\n"
        "elif probe == 'labels':\n"
        "    out = {'labels': cr.active_redaction_labels(),\n"
        "           'counts': cr.count_redactions('账号6222021234567890123')}\n"
        "elif probe == 'otherlabels':\n"
        "    out = {'phone': cr.count_redactions('手机13812345678'),\n"
        "           'idcard': cr.count_redactions('身份证110101199003072345')}\n"
        "else:\n"
        "    raise SystemExit('未知探针：' + probe)\n"
        "print(json.dumps(out, ensure_ascii=False))\n"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, timeout=120,
            cwd=tempfile.gettempdir(),
        )
        assert proc.returncode == 0, f"子进程失败：{proc.stderr}"
        return json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# ① 默认口径：银行卡号不脱敏（与标准版一致，且与 #84 一致）
# ---------------------------------------------------------------------------

def test_default_bank_card_not_redacted():
    """默认配置下银行卡号保持原文（标准版口径）。"""
    text = "6222021234567890123"
    assert cr.apply_redactions(text) == text, "标准版不应脱敏银行卡号"


def test_default_config_flag_is_false():
    """config.json 的 enable_bank_card 默认必须为 false。"""
    cfg = json.loads(
        open(os.path.join(_ROOT, "scripts", "config.json"),
             encoding="utf-8").read()
    )
    assert cfg.get("enable_bank_card") is False, (
        "enable_bank_card 默认必须为 false（标准版不脱敏银行账号）"
    )


def test_default_labels_have_no_bank_card_entry():
    """默认口径下标签表不含 BANK_CARD（避免统计出现永不命中的类目）。"""
    assert "BANK_CARD" not in cr.active_redaction_labels()


# ---------------------------------------------------------------------------
# ② 开关生效：开启后按上下文脱敏，关键词前缀保留
# ---------------------------------------------------------------------------

def test_enabled_bank_card_redacts_after_keyword():
    """开启后：账号/账户/卡号 关键词后的 16-19 位数字被脱敏。"""
    out = _run_with_bank_card(True, "redact")
    for k, v in out.items():
        assert "6222021234567890123" not in v, f"{k} 未脱敏：{v}"
        assert "6222021234567890" not in v, f"{k} 未脱敏：{v}"
    # 关键词前缀必须保留（否则语义丢失，变成裸占位符）
    assert out["账号"].startswith("账号"), out["账号"]
    assert out["卡号全角冒号"].startswith("卡号："), out["卡号全角冒号"]
    assert out["账户为"].startswith("账户为"), out["账户为"]


def test_enabled_bank_card_keeps_non_context_numbers():
    """开启后：无上下文的裸长数字串**不得**被脱敏（避免误伤订单号）。"""
    out = _run_with_bank_card(True, "nocontext")
    assert out["裸串"] == "6222021234567890123", out["裸串"]
    assert out["订单号"] == "订单号6222021234567890123", out["订单号"]


def test_enabled_labels_include_bank_card_entry():
    """开启后：标签表同步恢复 BANK_CARD 条目（标签表 ⇔ 生效规则一致）。"""
    out = _run_with_bank_card(True, "labels")
    assert "BANK_CARD" in out["labels"], out["labels"]
    assert out["labels"]["BANK_CARD"] == "银行卡号"
    # 计数口径须归到「银行卡号」而非「手机」
    assert out["counts"].get("银行卡号") == 1, out["counts"]
    assert "手机" not in out["counts"], out["counts"]


def test_phone_and_idcard_labels_unaffected():
    """开启银行卡规则**不得**改变手机/身份证的计数归类。"""
    out = _run_with_bank_card(True, "otherlabels")
    assert out["phone"] == {"手机": 1}, out["phone"]
    assert out["idcard"] == {"手机": 1}, out["idcard"]


def test_switch_is_configurable_at_runtime():
    """开关读取自配置，非硬编码常量。"""
    assert cr._bank_card_enabled({"enable_bank_card": True}) is True
    assert cr._bank_card_enabled({"enable_bank_card": False}) is False
    assert cr._bank_card_enabled({}) is False, "缺省必须为 false"


# ---------------------------------------------------------------------------
# ③ 文档：不脱敏清单条目含启用方式提示 + 登记已知限制
# ---------------------------------------------------------------------------

_DOCS = [
    os.path.join(_ROOT, "SKILL.md"),
    os.path.join(_ROOT, "README.md"),
    os.path.join(_ROOT, "references", "redaction_spec.md"),
    os.path.join(_ROOT, "references", "redaction_rules.md"),
]


def test_docs_mention_switch_name():
    """文档须写出开关名 enable_bank_card（否则用户无从开启）。"""
    for p in _DOCS:
        text = open(p, encoding="utf-8").read()
        assert "enable_bank_card" in text, f"{p} 未提及 enable_bank_card 开关"


def test_docs_bank_card_entry_has_enable_hint():
    """「银行卡号」条目附近须含启用方式提示。

    检查「银行卡号」首次出现后的 1200 字符窗口内是否提及开关名——
    文档里启用说明可能紧跟在条目下方（表格 / 引用块 / 小节），
    不一定与条目同行。
    """
    for p in _DOCS:
        text = open(p, encoding="utf-8").read()
        assert "银行卡" in text, f"{p} 未提及银行卡能力"
        # 必须出现明确的"不脱敏"口径声明
        assert re.search(r"银行卡.{0,40}不脱敏|不脱敏.{0,40}银行卡", text), (
            f"{p} 缺少'银行卡不脱敏'的明确口径声明"
        )
        idx = text.find("银行卡")
        window = text[idx:idx + 1200]
        assert "enable_bank_card" in window, (
            f"{p} 的银行卡条目附近缺启用方式提示（enable_bank_card）"
        )


def test_docs_register_known_limitation():
    """已知限制须显式登记（避免以 #46 为验收依据产生争议）。"""
    targets = [
        os.path.join(_ROOT, "SKILL.md"),
        os.path.join(_ROOT, "README.md"),
    ]
    for p in targets:
        text = open(p, encoding="utf-8").read()
        assert re.search(r"已知限制", text), f"{p} 未登记已知限制"
        # 已知限制段落附近必须提到银行卡
        assert re.search(r"已知限制[\s\S]{0,2000}银行卡", text), (
            f"{p} 的已知限制段落未包含银行卡条目"
        )


def test_issue46_cross_reference_present():
    """须与 #46 建立交叉引用（口径追溯）。"""
    for p in (os.path.join(_ROOT, "SKILL.md"),
              os.path.join(_ROOT, "README.md")):
        text = open(p, encoding="utf-8").read()
        assert "#46" in text, f"{p} 未与 #46 建立交叉引用"


# ---------------------------------------------------------------------------
# ④ 配置 Schema：开关字段已声明
# ---------------------------------------------------------------------------

def test_schema_declares_switch():
    """config_schema.json 须声明 enable_bank_card（否则启动校验会拒配置）。"""
    schema = json.loads(
        open(os.path.join(_ROOT, "scripts", "config_schema.json"),
             encoding="utf-8").read()
    )
    props = schema.get("properties", {})
    assert "enable_bank_card" in props, "schema 未声明 enable_bank_card"
    assert props["enable_bank_card"].get("type") == "boolean"
    # 占位符也须可配
    rep_props = props.get("replacement", {}).get("properties", {})
    assert "BANK_CARD" in rep_props, "schema 未声明 BANK_CARD 占位符"


def test_real_config_validates():
    """仓库真实配置须通过 schema 校验。"""
    import config_loader
    cfg = config_loader.load_config()
    errs = config_loader.validate_config(cfg)
    assert not errs, f"配置校验失败：{errs}"


# ---------------------------------------------------------------------------
# ④ 进程内覆盖：让 coverage 能采到启用态分支
# ---------------------------------------------------------------------------
# 说明：②③ 的启用态探针刻意走子进程以隔离规则缓存，但 coverage 只统计
# 主进程，导致 `_bank_card_sub` / 启用态 `active_redaction_labels` 在覆盖率
# 报告里显示为未覆盖（尽管功能已被子进程用例验证）。下面用 in-process
# 方式（备份并注入 _CONFIG_CACHE + reset_patterns）补采这些行，既守住
# 覆盖率门槛，也让关键分支在主进程内被真实执行一遍。

def _in_process_enabled(fn):
    """在进程内以 enable_bank_card=true 执行 fn，结束恢复全部全局状态。"""
    saved_cache = cr._CONFIG_CACHE
    try:
        cfg = json.loads(
            open(os.path.join(_ROOT, "scripts", "config.json"),
                 encoding="utf-8").read()
        )
        cfg["enable_bank_card"] = True
        cr._CONFIG_CACHE = cfg
        cr.reset_patterns()
        return fn()
    finally:
        cr._CONFIG_CACHE = saved_cache
        cr.reset_patterns()


def test_inprocess_bank_card_sub_replaces_digits():
    """进程内：关键词后卡号的数字段被替换为等长 X，前缀保留。"""
    def probe():
        return cr.apply_redactions("账号6222021234567890123")
    out = _in_process_enabled(probe)
    assert out.startswith("账号"), out
    assert "6222021234567890123" not in out, out
    assert "X" * 19 in out, out


def test_inprocess_bank_card_sub_id_guard():
    """进程内：卡号替换函数对 18 位身份证形态数字串原样返回（不遮盖）。

    这里直接取 `_build_patterns()` 里注册的 callable 替换器调用，而不是走
    `apply_redactions()`——因为通用身份证规则会先把 18 位数字串遮掉，
    卡号替换器根本拿不到它，也就覆盖不到其防误伤分支。
    """
    def probe():
        patterns = cr._build_patterns()
        hits = [(pat, rep) for pat, rep in patterns
                if "{16,19}" in pat.pattern and callable(rep)]
        assert len(hits) == 1, f"应恰好注册 1 个卡号替换器，实为 {len(hits)}"
        pat, rep = hits[0]
        # 110101199003072345 → 区划110101 + 1990 03 07 + 2345，合法日期
        m = pat.search("账号110101199003072345")
        assert m, "卡号正则未匹配到该数字串"
        return rep(m)
    out = _in_process_enabled(probe)
    assert out == "账号110101199003072345", "身份证形态数字被误当卡号遮盖"


def test_inprocess_labels_enabled_branch():
    """进程内：开关开启时 active_redaction_labels 追加 BANK_CARD 条目。"""
    def probe():
        return cr.active_redaction_labels()
    labels = _in_process_enabled(probe)
    assert labels.get("BANK_CARD") == "银行卡号", labels
