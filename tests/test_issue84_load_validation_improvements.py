#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# Issue #84 回归测试（批次十三）
#
# 覆盖装载验证改进项清单 5 条：
#   改进 1（P1）银行卡能力一致性：文档口径 + 标签表死条目
#   改进 2（P2）分发包 zip 条目名 ASCII + UTF-8 标志位
#   改进 3（P2）doctor.py 对 --strip-pii 产物的 bank_names 误报
#   改进 4（P2）semver 与 main 同步
#   改进 5（P3）必装 / 可选依赖分组 + doctor 输出缺失影响
# ---------------------------------------------------------------------------

import os
import re
import sys
import zipfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import build_package as bp  # noqa: E402
import common_rules as cr  # noqa: E402
import doctor as doc  # noqa: E402


# ---------------------------------------------------------------------------
# 改进 1：银行卡能力一致性
# ---------------------------------------------------------------------------

def test_bank_card_label_removed():
    """标签表不得保留永不命中的 BANK_CARD 死条目。"""
    assert "BANK_CARD" not in cr.REDACTION_LABELS, (
        "BANK_CARD 规则整块禁用，标签表保留该键会让统计口径失真"
    )


def test_bank_card_rule_still_disabled():
    """标准版口径：银行卡号不脱敏（保持原文）。"""
    text = "6222021234567890123"
    assert cr.apply_redactions(text) == text, "标准版不应脱敏银行卡号"


def test_bank_card_capability_documented_consistently():
    """SKILL.md / README.md / references 均须声明"银行卡不脱敏"。"""
    targets = [
        os.path.join(_ROOT, "SKILL.md"),
        os.path.join(_ROOT, "README.md"),
        os.path.join(_ROOT, "references", "redaction_spec.md"),
        os.path.join(_ROOT, "references", "redaction_rules.md"),
    ]
    for p in targets:
        text = open(p, encoding="utf-8").read()
        assert "银行卡" in text, f"{p} 未提及银行卡能力"
        # 必须出现明确的"不脱敏"口径声明
        assert re.search(r"银行卡.{0,40}不脱敏|不脱敏.{0,40}银行卡", text), (
            f"{p} 缺少'银行卡不脱敏'的明确口径声明"
        )


def test_bank_card_not_in_active_patterns():
    """生效规则中不得出现 16-19 位纯数字的银行卡兜底正则。"""
    pats = cr.get_redaction_map()
    for pat, _repl in pats:
        src = pat.pattern
        # 只检查"无上下文兜底"的超长纯数字规则（带关键词的不算）
        if re.search(r"\\d\{16,19\}", src):
            assert not re.search(r"\(\?:.*(?:账号|账户|卡号)", src), (
                f"生效规则含银行卡号规则: {src}"
            )


# ---------------------------------------------------------------------------
# 改进 2：zip 条目名 ASCII + UTF-8 标志位
# ---------------------------------------------------------------------------

def test_readme_dist_entry_is_ascii():
    """分发包说明文件条目名必须是 ASCII（macOS unzip 兼容要求）。"""
    assert bp.README_DIST.isascii(), (
        f"条目名含非 ASCII 字符: {bp.README_DIST!r}"
    )


def test_zip_write_rejects_non_ascii_and_keeps_ascii_entries_clean():
    """
    _zip_write：非 ASCII 条目名必须报错（构建期早失败）；
    ASCII 条目名不得携带 UTF-8 标志位——该标志位会让 macOS 自带
    Info-ZIP 6.0 的 unzip 走进其有缺陷的解码分支。
    """
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        bp._zip_write(zf, "install-notes/README.md", b"hello")
    buf.seek(0)
    with zipfile.ZipFile(buf) as z:
        info = z.infolist()[0]
        assert info.filename == "install-notes/README.md"
        assert not (info.flag_bits & 0x800), (
            "ASCII 条目名不应携带 UTF-8 标志位 0x800"
        )
        assert z.read(info.filename) == b"hello"

    # 非 ASCII 条目名必须被拒绝（构建期早失败）
    buf2 = io.BytesIO()
    try:
        with zipfile.ZipFile(buf2, "w", zipfile.ZIP_DEFLATED) as zf:
            bp._zip_write(zf, "安装说明.md", b"x")
    except ValueError:
        pass
    else:
        raise AssertionError("非 ASCII 条目名应被拒绝")


def test_all_package_entries_ascii():
    """待打包文件清单中不得含非 ASCII 条目名。"""
    for _src, rel in bp.collect_files(False):
        assert rel.isascii(), f"非 ASCII 条目名: {rel!r}"


def test_parse_requirements_strips_inline_comments():
    """依赖解析须忽略行尾注释。"""
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                     encoding="utf-8") as f:
        f.write("# comment\nlxml>=4.9,<6   # XML\ntqdm>=4.64,<5\n")
        path = f.name
    try:
        deps = bp._parse_requirements(bp.Path(path))
        assert deps == {"lxml": ">=4.9,<6", "tqdm": ">=4.64,<5"}, deps
    finally:
        os.unlink(path)


# ---------------------------------------------------------------------------
# 改进 3：doctor 对 bank_names 的误报
# ---------------------------------------------------------------------------

class _FakeReport:
    """最小 Report 替身，只收集 add() 调用。"""

    def __init__(self):
        self.items = []

    def add(self, section, name, status, value, note=""):
        self.items.append((section, name, status, value, note))


def test_doctor_no_false_alarm_for_externalized_bank_names():
    """
    分发包按设计把 bank_names 置为 []、名单外置到 bank_names_file，
    doctor 不得因此报"缺失：bank_names"告警。
    """
    cfg = {
        "replacement": {"NAME": "XXX"},
        "surname_pool": "赵钱孙李",
        "bank_names": [],
        "bank_names_file": "scripts/data/bank_names.txt",
    }
    rep = _FakeReport()
    doc._check_config_shape(rep, cfg)
    warns = [it for it in rep.items if it[2] == doc.STATUS_WARN]
    assert not any("bank_names" in it[3] for it in warns), (
        f"仍误报 bank_names 缺失: {rep.items}"
    )


def test_doctor_reports_true_missing_key_as_fail():
    """键确实缺失时必须报 FAIL（而非 WARN）。"""
    cfg = {"replacement": {"NAME": "XXX"}, "surname_pool": "赵钱孙李"}
    rep = _FakeReport()
    doc._check_config_shape(rep, cfg)
    fails = [it for it in rep.items if it[2] == doc.STATUS_FAIL]
    assert fails and "bank_names" in fails[0][3], (
        f"缺失键应报 FAIL: {rep.items}"
    )


def test_doctor_detects_unreachable_bank_names_file():
    """外置名单文件不存在时必须报 FAIL（文件缺失才是真问题）。"""
    cfg = {
        "replacement": {"NAME": "XXX"},
        "surname_pool": "赵钱孙李",
        "bank_names": [],
        "bank_names_file": "scripts/data/__not_exist__.txt",
    }
    rep = _FakeReport()
    doc._check_config_shape(rep, cfg)
    fails = [it for it in rep.items if it[2] == doc.STATUS_FAIL]
    assert fails, f"外置名单文件缺失应报 FAIL: {rep.items}"


def test_doctor_empty_bank_names_is_info_not_warn():
    """内联名单为空但已外置时输出 INFO，不计入告警。"""
    cfg = {
        "replacement": {"NAME": "XXX"},
        "surname_pool": "赵钱孙李",
        "bank_names": [],
        "bank_names_file": "scripts/data/bank_names.txt",
    }
    rep = _FakeReport()
    doc._check_config_shape(rep, cfg)
    infos = [it for it in rep.items if it[2] == doc.STATUS_INFO]
    assert any("bank_names" in it[1] for it in infos), (
        f"空名单应输出 INFO: {rep.items}"
    )


# ---------------------------------------------------------------------------
# 改进 4：semver 与 main 同步
# ---------------------------------------------------------------------------

def test_skill_version_is_semver_and_advanced():
    """SKILL.md 的 version 须为可解析 semver，且不低于 1.5.0。"""
    text = open(os.path.join(_ROOT, "SKILL.md"), encoding="utf-8").read()
    m = re.search(r"^version:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$", text, re.M)
    assert m, "SKILL.md frontmatter 缺少 version 字段"
    ver = m.group(1)
    parts = [int(x) for x in ver.split(".")]
    assert parts >= [1, 5, 0], f"version 未随整改批次递增: {ver}"


def test_changelog_records_main_lead():
    """CHANGELOG 须记录 main 领先 Release 的说明。"""
    text = open(os.path.join(_ROOT, "CHANGELOG.md"), encoding="utf-8").read()
    assert "main 领先 Release" in text, "CHANGELOG 未说明 main 领先量"


# ---------------------------------------------------------------------------
# 改进 5：依赖分组
# ---------------------------------------------------------------------------

def test_requirements_split():
    """必装/可选依赖文件须存在且分组清晰。"""
    req = os.path.join(_ROOT, "requirements.txt")
    opt = os.path.join(_ROOT, "requirements-optional.txt")
    assert os.path.exists(opt), "缺少 requirements-optional.txt"
    req_text = open(req, encoding="utf-8").read()
    opt_text = open(opt, encoding="utf-8").read()
    # 必装文件不得含可选包
    for pkg in ("opencv-python", "jieba", "pytesseract", "numpy",
                "openpyxl", "xlrd", "xlwt", "python-docx", "python-pptx",
                "pymupdf"):
        assert pkg not in req_text, f"{pkg} 不应出现在必装依赖中"
    # 可选文件须含这三项（Issue #84 点名的）
    for pkg in ("opencv-python", "jieba"):
        assert pkg in opt_text, f"{pkg} 应在可选依赖中"


def test_antiword_is_external_binary_not_pip_dependency():
    """antiword 是外部二进制，不应出现在 pip 依赖里。"""
    for f in ("requirements.txt", "requirements-optional.txt"):
        text = open(os.path.join(_ROOT, f), encoding="utf-8").read()
        assert not re.search(r"^antiword", text, re.M), (
            f"{f} 不应把 antiword 作为 pip 依赖"
        )


def test_doctor_required_packages_match_ast_top_level_imports():
    """
    doctor 的必装清单须与 AST 顶层 import 实测一致——
    防止新增顶层 import 后忘记把依赖加入必装清单。
    """
    import ast
    import glob

    stdlib = set(sys.stdlib_module_names)
    local = {os.path.basename(p)[:-3]
             for p in glob.glob(os.path.join(_ROOT, "scripts", "*.py"))}
    # 测试脚本自身的依赖（pytest 等）不属于运行时依赖清单
    local |= {"test_common_rules"}
    found = set()
    for path in glob.glob(os.path.join(_ROOT, "scripts", "*.py")):
        if os.path.basename(path).startswith("test_"):
            continue
        try:
            tree = ast.parse(open(path, encoding="utf-8").read())
        except SyntaxError:
            continue
        for node in tree.body:
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    mods = [node.module.split(".")[0]]
            for m in mods:
                if m in stdlib or m in local:
                    continue
                found.add(m)

    declared = {mod for mod, _ in doc.REQUIRED_PACKAGES}
    optional = {e[0] for e in doc.OPTIONAL_PACKAGES}
    missing = found - declared - optional
    assert not missing, f"顶层 import 未纳入 doctor 依赖清单: {missing}"


def test_doctor_optional_reports_impact_and_blocking():
    """可选依赖检查项须给出「缺失影响 + 是否阻断投产」。"""
    for entry in doc.OPTIONAL_PACKAGES:
        assert len(entry) >= 5, f"可选依赖缺少影响说明: {entry}"
        assert entry[3].strip(), f"缺失影响为空: {entry}"
        assert entry[4].strip(), f"是否阻断投产为空: {entry}"


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
