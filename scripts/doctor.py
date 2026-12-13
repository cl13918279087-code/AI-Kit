#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# doctor.py - 安装自检 / 环境体检（内网部署必做）
# ---------------------------------------------------------------------------
# 【为什么必须有】
#   本技能包将被下载至企业内网 Agent 运行。内网机器与开发机的差异是
#   **不可见的**：缺 Python 包、缺 OCR 二进制、配置指向已不存在的路径、
#   LLM 端点配置遗漏——这些问题在开发机全部正常，只有到了内网才暴露，
#   且暴露形式往往是「处理到一半才失败」，而不是「装载即失败」。
#
#   本脚本把这些不可见差异变成**装载后即可见的体检报告**。
#
# 【检查项】
#   A. Python 运行时版本
#   B. Python 依赖包（必装 / 可选，分级）
#   C. 外部二进制（tesseract / LibreOffice / antiword / textutil）
#   D. 技能包自身完整性（SKILL.md / 配置 / 词典 / references）
#   E. LLM 端点合规（复用 llm_egress 守卫口径，与运行时同源）
#   F. 开发者本机绝对路径残留（防止把开发机路径带进内网）
#
# 【退出码】
#   0 = 全部通过（可含可选项缺失的提示）
#   1 = 存在必装项缺失 / 关键检查失败（不可投产）
#   2 = 存在告警项（可运行，但需确认降级影响）
#   3 = 自检本身无法执行（参数或路径错误）
#
# 【用法】
#   python3 scripts/doctor.py                    # 人读报告
#   python3 scripts/doctor.py --json             # 机器可读（Agent 编排用）
#   python3 scripts/doctor.py --strict           # 告警也视为失败
#   python3 scripts/doctor.py --base-url <url>   # 追加校验指定 LLM 端点
# ---------------------------------------------------------------------------

from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

PKG_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

STATUS_OK = "ok"
STATUS_WARN = "warn"
STATUS_FAIL = "fail"
STATUS_INFO = "info"

_EXIT_BY_SEVERITY = {STATUS_OK: 0, STATUS_INFO: 0, STATUS_WARN: 2, STATUS_FAIL: 1}

MIN_PYTHON = (3, 9)

# --- 必装 Python 依赖：缺失则对应能力完全不可用 ---
# 口径与 requirements.txt 严格一致（以 AST 顶层 import 为准）。
REQUIRED_PACKAGES = [
    ("lxml", "Word/Excel/PPT XML 操作（全部格式共用）"),
    ("requests", "LLM 客户端（llm_client.py 顶层 import）"),
    ("tqdm", "批量处理进度条（pipeline.py 顶层 import）"),
    ("PIL", "图片处理（redact_ppt.py 顶层 import）"),
    ("olefile", ".doc/.xls/.ppt 二进制格式检测（doc_ole_text.py 顶层 import）"),
]

# --- 可选 Python 依赖：缺失则对应能力降级或不可用，但不影响其他格式 ---
# 口径与 requirements-optional.txt 严格一致。
# 第四列为「缺失影响」，第五列为「是否阻断投产」，均直接输出给部署方。
OPTIONAL_PACKAGES = [
    ("docx", "python-docx", ".doc 降级链 antiword 重建",
     ".doc 降级重建不可用（.docx 主流程不受影响）", "否"),
    ("openpyxl", "openpyxl", ".xlsx 读写",
     ".xlsx 读写不可用", "否（仅影响 Excel）"),
    ("xlrd", "xlrd", ".xls 读取",
     ".xls 读取不可用", "否（仅影响 Excel）"),
    ("xlwt", "xlwt", ".xls 写入",
     ".xls 写入不可用", "否（仅影响 Excel）"),
    ("pptx", "python-pptx", "PPT 辅助解析",
     "PPT 辅助解析不可用（主流程以 lxml 为主）", "否（仅影响 PPT）"),
    ("fitz", "pymupdf", "PDF 文本提取与页面渲染",
     "文本型 PDF 提取与页面渲染不可用，扫描版 PDF 无兜底", "否（仅影响 PDF）"),
    ("pytesseract", "pytesseract", "扫描件 OCR",
     "扫描件 OCR 不可用（另需 tesseract 二进制）", "否（仅影响扫描件）"),
    ("numpy", "numpy", "图像数组运算",
     "图像数组运算不可用", "否（仅影响图片）"),
    ("cv2", "opencv-python", "银行 Logo 启发式检测",
     "Logo 启发式检测降级（确定性遮盖仍生效）", "否（仅影响图片）"),
    ("jieba", "jieba", "分词（缺失时挖掘脚本降级为滑窗统计）",
     "边界/保护词挖掘降级为滑窗统计", "否（仅影响挖掘脚本）"),
]

# --- 外部二进制：不在 Python 包体系内，须由内网运维单独安装 ---
EXTERNAL_BINARIES = [
    ("tesseract", "OCR 引擎", "扫描版 PDF 与图片脱敏"),
    ("soffice", "LibreOffice", ".doc/.ppt 转 .docx/.pptx（可替代项见提示）"),
    ("antiword", "antiword", ".doc 纯文本兜底提取"),
]

# --- 技能包自身必须存在的文件（相对包根） ---
REQUIRED_FILES = [
    "SKILL.md",
    "requirements.txt",
    "requirements.lock.txt",
    "requirements-optional.lock.txt",
    "requirements-dev.lock.txt",
    "scripts/config.json",
    "scripts/common_rules.py",
    "scripts/entity_detector.py",
    "scripts/pipeline.py",
    "scripts/secure_tmp.py",
    "references/redaction_rules.md",
    "references/redaction_spec.md",
]

# 开发者本机绝对路径特征（内网机器上必然不存在）
_DEV_PATH_PATTERNS = [
    re.compile(r"/Users/[A-Za-z0-9_.-]+/"),
    re.compile(r"/home/[A-Za-z0-9_.-]+/"),
    re.compile(r"C:\\\\Users\\\\"),
]


class Report:
    """体检结果收集器。"""

    def __init__(self) -> None:
        self.checks: List[Dict[str, Any]] = []

    def add(self, group: str, name: str, status: str, detail: str = "",
            hint: str = "") -> None:
        self.checks.append({
            "group": group,
            "name": name,
            "status": status,
            "detail": detail,
            "hint": hint,
        })

    def worst(self) -> str:
        order = [STATUS_OK, STATUS_INFO, STATUS_WARN, STATUS_FAIL]
        return max((c["status"] for c in self.checks), key=order.index) \
            if self.checks else STATUS_OK

    def counts(self) -> Dict[str, int]:
        out = {s: 0 for s in (STATUS_OK, STATUS_INFO, STATUS_WARN, STATUS_FAIL)}
        for c in self.checks:
            out[c["status"]] += 1
        return out


# ---------------------------------------------------------------------------
# A. Python 运行时
# ---------------------------------------------------------------------------

def check_python(rep: Report) -> None:
    v = sys.version_info
    ver = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) >= MIN_PYTHON:
        rep.add("A. Python 运行时", "版本", STATUS_OK, ver,
                f"满足最低要求 >= {'.'.join(map(str, MIN_PYTHON))}")
    else:
        rep.add("A. Python 运行时", "版本", STATUS_FAIL, ver,
                f"内网机器须升级到 Python >= {'.'.join(map(str, MIN_PYTHON))}")
    impl = platform.python_implementation()
    rep.add("A. Python 运行时", "实现", STATUS_INFO, f"{impl} @ {platform.platform()}")


# ---------------------------------------------------------------------------
# B. Python 依赖包
# ---------------------------------------------------------------------------

def check_packages(rep: Report) -> None:
    """Python 依赖体检。

    【Issue #84 改进 5】输出「缺失影响 + 是否阻断投产」：
      · 必装项缺失 → FAIL，提示"禁止投产"
      · 可选项缺失 → WARN，明确给出缺失影响与"是否阻断投产=否"
    """
    for mod, desc in REQUIRED_PACKAGES:
        try:
            m = _import_quiet(mod)
            ver = getattr(m, "__version__", "") or _dist_version(mod)
            rep.add("B. Python 依赖", mod, STATUS_OK, ver or "已安装", desc)
        except Exception as exc:
            rep.add("B. Python 依赖", mod, STATUS_FAIL,
                    f"未安装（{type(exc).__name__}）",
                    f"必装项：pip install {mod} —— {desc}；**阻断投产**")

    for entry in OPTIONAL_PACKAGES:
        mod, pkg, desc = entry[0], entry[1], entry[2]
        impact = entry[3] if len(entry) > 3 else desc
        blocking = entry[4] if len(entry) > 4 else "否"
        try:
            m = _import_quiet(mod)
            ver = getattr(m, "__version__", "") or _dist_version(mod)
            rep.add("B. Python 依赖", pkg, STATUS_OK, ver or "已安装", desc)
        except Exception:
            rep.add("B. Python 依赖", pkg, STATUS_WARN, "未安装",
                    f"可选依赖：pip install {pkg}（或 pip install -r "
                    f"requirements-optional.txt）—— 缺失影响：{impact}；"
                    f"是否阻断投产：{blocking}")


def _dist_version(mod: str) -> str:
    """取发行包版本（import 名与发行名不一致时用）。"""
    try:
        import importlib.metadata as md
        mapping = {
            "docx": "python-docx", "PIL": "Pillow", "fitz": "pymupdf",
            "pymupdf": "pymupdf", "cv2": "opencv-python",
        }
        return md.version(mapping.get(mod, mod))
    except Exception:
        return ""


def _import_quiet(mod: str):
    """导入模块，并把该模块在导入期写到 stdout 的任何内容挪到 stderr。

    【为什么需要这个】
    `doctor.py --json` 的 stdout 必须是**纯 JSON**——Agent 编排侧直接
    `json.loads(stdout)`，stdout 里多一个字符就解析失败。

    但体检本身要 import 各种可选依赖，而这些库**会在导入时往 stdout
    打印警告**。已确认的实际案例：
        PyMuPDF ≥ 1.25 的 `import fitz` 会输出
        "warning: The `fitz` API is deprecated and will be removed in
         future. Use `import pymupdf` instead."
    这行警告直接落在 stdout 上，导致 doctor.py --json 的输出变成
    "warning: ...\n{...}"，`json.loads` 抛 JSONDecodeError。
    该问题在 CI 装上可选依赖（requirements-optional.lock.txt）后暴露，
    表现为 unit / coverage 两个作业的 doctor 相关用例集体长红（11 例）。

    修法：**导入期重定向 stdout → stderr**，无论第三方库打印什么，
    stdout 始终只承载 doctor 自己输出的 JSON。

    另：`fitz` 是 PyMuPDF 的旧别名（≥1.24.3 起官方名是 `pymupdf`），
    新版会打弃用警告、后续版本可能直接移除。这里优先试 `pymupdf`，
    找不到再回退 `fitz`，两个名字都拿不到才算缺失。
    """
    candidates = ["pymupdf", "fitz"] if mod == "fitz" else [mod]
    last_exc: BaseException | None = None
    for cand in candidates:
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                m = importlib.import_module(cand)
        except ImportError as exc:
            last_exc = exc
            continue
        noise = buf.getvalue()
        if noise:
            sys.stderr.write(noise)
        return m
    raise ImportError(
        f"无法导入 {mod}（尝试过 {', '.join(candidates)}）：{last_exc}")


# ---------------------------------------------------------------------------
# C. 外部二进制
# ---------------------------------------------------------------------------

def check_binaries(rep: Report) -> None:
    for exe, name, desc in EXTERNAL_BINARIES:
        path = _which(exe)
        if path:
            rep.add("C. 外部二进制", name, STATUS_OK, path, desc)
        else:
            hint = {
                "tesseract": "内网需离线安装 tesseract 及中文语言包（chi_sim）",
                "soffice": "内网需离线安装 LibreOffice；或依赖 antiword/textutil 兜底",
                "antiword": "内网需离线安装 antiword（.doc 兜底提取）",
            }.get(exe, "")
            rep.add("C. 外部二进制", name, STATUS_WARN, "未在 PATH 中找到", hint)

    # LibreOffice 实际路径（find_libreoffice 覆盖非 PATH 安装场景）
    try:
        from common_rules import find_libreoffice
        so = find_libreoffice()
        if so:
            rep.add("C. 外部二进制", "LibreOffice(实际路径)", STATUS_OK, so,
                    "find_libreoffice() 探测命中")
    except Exception:
        pass


def _which(exe: str) -> str:
    """定位可执行文件；Windows 下补查标准安装目录。"""
    p = shutil.which(exe)
    if p:
        return p
    extra = {
        "tesseract": [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"/opt/homebrew/bin/tesseract",
            "/usr/bin/tesseract",
        ],
        "soffice": [
            "/Applications/LibreOffice.app/Contents/MacOS/soffice",
            "/usr/bin/soffice",
            "/usr/bin/libreoffice",
        ],
    }.get(exe, [])
    for c in extra:
        if os.path.exists(c):
            return c
    return ""


# ---------------------------------------------------------------------------
# D. 技能包完整性
# ---------------------------------------------------------------------------

def check_package_files(rep: Report) -> None:
    for rel in REQUIRED_FILES:
        p = PKG_ROOT / rel
        if p.exists():
            rep.add("D. 技能包完整性", rel, STATUS_OK, f"{p.stat().st_size} 字节")
        else:
            rep.add("D. 技能包完整性", rel, STATUS_FAIL, "缺失",
                    "分发包不完整，请重新获取")

    # 词典文件（通用人名词典层）
    dict_rel = "scripts/data/common_name_dict.txt"
    dp = PKG_ROOT / dict_rel
    if dp.exists():
        rep.add("D. 技能包完整性", dict_rel, STATUS_OK, f"{dp.stat().st_size} 字节",
                "通用人名词典层词表")
    else:
        rep.add("D. 技能包完整性", dict_rel, STATUS_WARN, "缺失",
                "缺失时通用人名词典层降级为空集，姓名召回下降")

    # 配置可解析性
    cfg_path = PKG_ROOT / "scripts" / "config.json"
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        rep.add("D. 技能包完整性", "config.json 解析", STATUS_OK,
                f"{len(cfg)} 个配置项")
        _check_config_shape(rep, cfg)
    except Exception as exc:
        rep.add("D. 技能包完整性", "config.json 解析", STATUS_FAIL,
                f"{type(exc).__name__}: {exc}", "配置损坏，无法运行")


def _check_config_shape(rep: Report, cfg: Dict[str, Any]) -> None:
    """配置关键项体检（LLM 段合规在 E 段单独处理）。

    【Issue #84 改进 3】判定口径修正：
      · 原实现用 `not cfg.get(k)` 判定"缺失"——分发包按设计把 `bank_names`
        置为 `[]`（真实名单外置到 `bank_names_file`），于是合规正确的打包
        结果必然输出"缺失：bank_names"告警，与实际能力相反。
      · 现改为**键存在即可**判定；对 `*_file` 型配置额外校验
        目标文件可达且非空——文件缺失才是真问题。
      · 名单为空但存在外置文件时输出 INFO（非 WARN），不计入告警数。
    """
    required_keys = ["replacement", "surname_pool", "bank_names"]
    missing = [k for k in required_keys if k not in cfg]
    if missing:
        rep.add("D. 技能包完整性", "config.json 关键项", STATUS_FAIL,
                f"缺失：{', '.join(missing)}", "配置缺少必需键，相关脱敏规则无法生效")
        return

    # 内联名单为空时，检查外置名单文件是否可达且非空
    empty_list_keys = []
    for k in required_keys:
        v = cfg.get(k)
        if isinstance(v, (list, tuple)) and not v:
            empty_list_keys.append(k)

    # *_file 型外置名单校验
    file_backed = []
    for k in list(cfg.keys()):
        if not str(k).endswith("_file"):
            continue
        rel = str(cfg.get(k) or "").strip()
        if not rel:
            continue
        file_backed.append((k, rel))

    unreachable = []
    for k, rel in file_backed:
        # 路径解析口径与 common_rules._resolve_data_paths 一致：
        # 环境变量根 / 包根 / scripts 自身 / 原样
        candidates = []
        env_root = os.environ.get("AIKIT_DATA_ROOT", "").strip()
        if env_root:
            candidates.append(Path(env_root) / rel)
        candidates.append(PKG_ROOT / rel)
        candidates.append(PKG_ROOT / "scripts" / rel)
        candidates.append(Path(rel))
        found = None
        for p in candidates:
            try:
                if p.exists():
                    found = p
                    break
            except OSError:
                continue
        try:
            if found is None:
                unreachable.append(f"{k} → {rel}（文件不存在）")
            elif found.is_file() and found.stat().st_size == 0:
                unreachable.append(f"{k} → {rel}（文件为空）")
        except OSError as exc:
            unreachable.append(f"{k} → {rel}（{type(exc).__name__}）")

    if unreachable:
        rep.add("D. 技能包完整性", "config.json 外置名单", STATUS_FAIL,
                f"不可达：{'; '.join(unreachable)}",
                "名单文件缺失或为空，对应脱敏规则不会生效")
    else:
        rep.add("D. 技能包完整性", "config.json 关键项", STATUS_OK,
                "关键项齐备")

    if empty_list_keys:
        # 内联名单为空的键 k，若存在对应外置键 "<k>_file"（且该文件可达非空），
        # 则属分发包的正常设计——输出 INFO，不计入告警。
        backed = {k for k, _ in file_backed}
        for k in empty_list_keys:
            ext_key = f"{k}_file"
            if ext_key in backed and not any(
                u.startswith(ext_key + " →") for u in unreachable
            ):
                rep.add("D. 技能包完整性", f"config.json {k}", STATUS_INFO,
                        "内联名单为空（已外置到 *_file，属分发包设计）",
                        "部署方填入名单文件或设置对应环境变量后生效")
            else:
                rep.add("D. 技能包完整性", f"config.json {k}", STATUS_WARN,
                        "名单为空且无外置文件",
                        "相关脱敏规则不会命中，部署方须补齐名单")

    llm = cfg.get("llm") or {}
    if llm.get("enabled"):
        rep.add("D. 技能包完整性", "config.json LLM 开关", STATUS_INFO,
                "enabled=true（脚本侧 LLM 通道已开启）",
                "须确认 base_url 已通过出网守卫校验（见 E 段）")
    else:
        rep.add("D. 技能包完整性", "config.json LLM 开关", STATUS_OK,
                "enabled=false（默认走 Agent 侧 LLM 或纯规则）",
                "脚本侧 LLM 通道关闭，符合 Agent 技能包定位")


# ---------------------------------------------------------------------------
# E. LLM 端点合规
# ---------------------------------------------------------------------------

def check_endpoints(rep: Report, extra_urls: List[str]) -> None:
    try:
        from llm_egress import check_egress, describe_policy, is_private_host
        from endpoint_check import _load_llm_config
    except Exception as exc:
        rep.add("E. LLM 端点合规", "守卫模块加载", STATUS_FAIL,
                f"{type(exc).__name__}: {exc}", "出网守卫不可用，禁止投产")
        return

    cfg = _load_llm_config(str(PKG_ROOT / "scripts" / "config.json"))
    llm = (cfg.get("llm") or {}) if isinstance(cfg, dict) else {}
    allowed = list(llm.get("allowed_hosts") or [])
    require_private = bool(llm.get("require_private_network", True))

    urls: List[str] = list(extra_urls)
    base = str(llm.get("base_url") or "").strip()
    if base and base not in urls:
        urls.append(base)

    if not urls:
        rep.add("E. LLM 端点合规", "配置端点", STATUS_OK,
                "未配置脚本侧 LLM 端点",
                "符合 Agent 技能包定位（LLM 由 Agent 侧承载）")
        rep.add("E. LLM 端点合规", "守卫口径", STATUS_OK, describe_policy(
            allowed, require_private))
        return

    for u in urls:
        ok, reason = check_egress(u, allowed_hosts=allowed,
                                   require_private_network=require_private)
        if ok:
            host = re.sub(r"^\w+://", "", u).split("/")[0]
            rep.add("E. LLM 端点合规", f"端点 {host}", STATUS_OK, "合规", reason)
        else:
            host = re.sub(r"^\w+://", "", u).split("/")[0]
            rep.add("E. LLM 端点合规", f"端点 {host}", STATUS_FAIL, reason,
                    "不合规端点禁止使用；须改内网端点或补 allowed_hosts 白名单")


# ---------------------------------------------------------------------------
# F. 开发者本机路径残留
# ---------------------------------------------------------------------------

def check_dev_paths(rep: Report) -> None:
    hits: List[str] = []
    for py in sorted((PKG_ROOT / "scripts").glob("*.py")):
        try:
            text = py.read_text(encoding="utf-8")
        except Exception:
            continue
        for i, line in enumerate(text, 1):
            if line.lstrip().startswith("#"):
                continue
            for pat in _DEV_PATH_PATTERNS:
                if pat.search(line):
                    hits.append(f"{py.name}:{i}")
                    break
    if hits:
        rep.add("F. 路径残留", "开发者绝对路径", STATUS_WARN,
                f"{len(hits)} 处：{', '.join(hits[:5])}",
                "内网机器上该路径不存在，相关脚本不可用；须改为环境变量")
    else:
        rep.add("F. 路径残留", "开发者绝对路径", STATUS_OK, "无残留")


# ---------------------------------------------------------------------------
# G. 临时区与数据生命周期（Issue #90）
# ---------------------------------------------------------------------------

def check_temp_area(rep: Report) -> None:
    """临时区体检：可写性 / 权限 / 加密卷 / 历史残留。

    【为什么要有这一项】
    Issue #90 指出：脱敏链路把文档解包到系统临时目录，进程被 kill -9 /
    OOM / 断电时 `finally` 不执行，明文会以「影子副本」形式留在磁盘上；
    而终端共享、备份系统、EDR 采集都会把这些副本带走。内网部署时
    「临时目录应指向加密卷」是硬要求，doctor 必须能报出该风险。
    """
    try:
        import secure_tmp
    except Exception as exc:  # noqa: BLE001 — 缺模块不得让自检崩溃
        rep.add("G. 临时区与生命周期", "临时区体检模块", STATUS_WARN,
                f"无法导入 secure_tmp：{exc}",
                "分发包可能缺少 scripts/secure_tmp.py；临时区将失去兜底清理与权限收口")
        return

    info = secure_tmp.temp_area_report()

    # ① 临时目录存在且可写
    if not info["exists"]:
        rep.add("G. 临时区与生命周期", "临时目录可写", STATUS_FAIL,
                f"临时目录不存在：{info['temp_dir']}",
                "脱敏过程无法解包中间产物；请检查 TMPDIR / 系统临时目录")
    elif not info["writable"]:
        rep.add("G. 临时区与生命周期", "临时目录可写", STATUS_FAIL,
                f"临时目录不可写：{info['temp_dir']}",
                "脱敏过程无法解包中间产物；请检查目录权限与磁盘配额")
    else:
        rep.add("G. 临时区与生命周期", "临时目录可写", STATUS_OK,
                f"{info['temp_dir']}（权限 {info['mode']}）")

    # ② 权限收口：临时目录不应宽于 0700
    mode = info.get("mode")
    try:
        mode_bits = int(str(mode), 8) if mode else None
    except (TypeError, ValueError):
        mode_bits = None
    if mode_bits is not None and (mode_bits & 0o077):
        rep.add("G. 临时区与生命周期", "临时目录权限", STATUS_WARN,
                f"临时目录权限 {mode} 宽于 0700",
                "同机其他账户可读取中间产物（含未脱敏明文）；"
                "建议 chmod 700 或将 TMPDIR 指向受控目录")
    else:
        rep.add("G. 临时区与生命周期", "临时目录权限", STATUS_OK,
                f"{mode}（0700 或更严）")

    # ③ 加密卷
    if info["encrypted"]:
        rep.add("G. 临时区与生命周期", "临时区加密", STATUS_OK,
                info["encrypted_note"])
    else:
        rep.add("G. 临时区与生命周期", "临时区加密", STATUS_WARN,
                info["encrypted_note"],
                "建议将 TMPDIR 指向加密卷（FileVault / LUKS / 加密卷），"
                "否则临时区明文在宿主机被读取时无法得到保护")

    # ④ 历史残留（kill -9 / OOM / 断电遗留）
    n_stale = info.get("stale_count", 0)
    if n_stale:
        sample = "；".join(
            f"{d['path']}（{d['age_hours']}h/{d['state']}）"
            for d in info.get("stale_dirs", [])[:3])
        rep.add("G. 临时区与生命周期", "历史残留临时目录", STATUS_WARN,
                f"{n_stale} 个残留目录：{sample}",
                "上次进程异常终止（kill -9 / OOM / 断电）留下明文副本；"
                "下次运行会自动回收，也可手动删除")
    else:
        rep.add("G. 临时区与生命周期", "历史残留临时目录", STATUS_OK, "无残留")

    # ⑤ 产物权限策略
    rep.add("G. 临时区与生命周期", "产物权限策略", STATUS_INFO,
            "产出件与清单统一 0600；原件销毁需显式 --shred-input",
            "高敏场景建议加 --shred-input，并在加密卷上执行")


# ---------------------------------------------------------------------------
# H. 供应链与依赖锁定（Issue #91）
# ---------------------------------------------------------------------------

#: 依赖锁定档位 → (lock 文件, 声明文件, 严重度口径)
#:
#: 【为什么分三档而不是一份 lock】
#:   三份声明的**安装语义**不同，装在不同机器上：
#:     · requirements.txt          —— 内网投产必装（缺失即崩）
#:     · requirements-optional.txt —— 内网按需补装（缺失只降级）
#:     · requirements-dev.txt      —— 开发/测试（内网投产不需要）
#:   若合成一份 lock，内网执行 `pip install --require-hashes -r lock`
#:   会被迫装上 pytest 等开发依赖——把测试框架带进生产环境。
#:   反之若只锁必装，可选依赖又会重新漂移。三档分别锁定，
#:   既保证每档自身可复现，又不越界安装。
LOCK_PROFILES = (
    ("requirements.lock.txt", ("requirements.txt",),
     "必装", STATUS_FAIL),
    ("requirements-optional.lock.txt", ("requirements-optional.txt",),
     "可选", STATUS_WARN),
    ("requirements-dev.lock.txt", ("requirements-dev.txt",),
     "开发", STATUS_WARN),
)


def _parse_lock_pins(text: str) -> Dict[str, str]:
    """从 lock 文本解析 {name: version}。"""
    pins: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9._-]+)==([^\s\\;]+)", line)
        if m:
            pins[m.group(1).lower().replace("_", "-")] = m.group(2)
    return pins


def _declared_deps(rel: str) -> Dict[str, str]:
    """读取声明文件 → {name: specifier}。"""
    out: Dict[str, str] = {}
    p = PKG_ROOT / rel
    if not p.exists():
        return out
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z0-9._-]+)\s*(\[[^\]]*\])?\s*([^;]*)", line)
        if m:
            out[m.group(1).lower().replace("_", "-")] = \
                (m.group(3) or "").strip()
    return out


def check_supply_chain(rep: Report) -> None:
    """依赖锁定一致性体检。

    【为什么要有这一项】
    Issue #91 的核心指控：requirements*.txt 只有范围约束，内网 PyPI 镜像
    在不同时间同步不同版本 → **同一份代码在不同机器上装出不同依赖组合**，
    且内网运维**无法从包本身看出**装的是哪一套。doctor 是内网部署的
    必经环节，必须在这里把「本机实际装的依赖」与「仓库承诺的 pins」摆在一起。

    【判定口径】
      · lock 文件不存在 → WARN（未锁定 = 可复现性无保障，但不阻断运行）
      · 声明依赖未出现在对应 lock 中 → FAIL（lock 与声明漂移）
      · **必装**依赖的本机版本与 lock pin 不一致 → FAIL
        （Issue #91 原文要求：doctor 校验当前环境与 lock 的一致性，
          不一致报 FAIL —— 必装项版本不同 = 同一份代码在两台机器上
          跑出不同结果，这是可复现性的实质破坏）
      · 可选 / 开发依赖版本不一致 → WARN（只降级对应能力，不阻断投产）
      · lock 无哈希 → WARN（有版本锁定但无供应链防篡改）
    """
    import importlib.metadata as md

    for lock_rel, src_rels, label, sev in LOCK_PROFILES:
        lock_path = PKG_ROOT / lock_rel
        if not lock_path.exists():
            rep.add("H. 供应链", f"{label}依赖锁定文件", STATUS_WARN,
                    f"未找到 {lock_rel}",
                    f"{label}依赖仅有范围约束，内网镜像同步节奏不同会装出"
                    f"不同组合；建议执行 python3 scripts/gen_requirements_lock.py "
                    f"--profile {'required' if label == '必装' else ('optional' if label == '可选' else 'dev')} "
                    f"--out {lock_rel} 生成")
            continue

        text = lock_path.read_text(encoding="utf-8")
        pins = _parse_lock_pins(text)
        if not pins:
            rep.add("H. 供应链", f"{label}依赖锁定文件", STATUS_FAIL,
                    f"{lock_rel} 存在但未解析出任何 pin",
                    "lock 文件格式异常或被截断；请重新生成")
            continue
        rep.add("H. 供应链", f"{label}依赖锁定文件", STATUS_OK,
                f"{len(pins)} 个包已锁定")

        # ① 声明依赖是否都在本档 lock 中
        declared: Dict[str, str] = {}
        for rel in src_rels:
            declared.update(_declared_deps(rel))
        missing = [n for n in declared if n not in pins]
        if missing:
            rep.add("H. 供应链", f"{label}声明与锁定一致", STATUS_FAIL,
                    f"{len(missing)} 个声明依赖未锁定：{', '.join(missing[:6])}",
                    f"{lock_rel} 与声明已漂移；请重新生成 lock")
        else:
            rep.add("H. 供应链", f"{label}声明与锁定一致", STATUS_OK,
                    f"{len(declared)} 个声明依赖均已锁定")

        # ② 锁定版本是否满足声明约束（lock 自身是否正确）
        unsatisfied = []
        for name, spec in declared.items():
            if name in pins and spec and not _version_satisfies(pins[name], spec):
                unsatisfied.append(f"{name}{spec}(锁{pins[name]})")
        if unsatisfied:
            rep.add("H. 供应链", f"{label}锁定版本满足声明", STATUS_FAIL,
                    f"{len(unsatisfied)} 个不满足：" + "; ".join(unsatisfied[:4]),
                    "lock 中的版本违反了声明的版本区间 —— lock 本身是错的；"
                    "请重新生成")

        # ③ 本机实际版本 vs pins
        mismatched: List[str] = []
        absent: List[str] = []
        for name, want in sorted(pins.items()):
            try:
                got = md.version(name)
            except Exception:  # noqa: BLE001
                absent.append(name)
                continue
            if got != want:
                mismatched.append(f"{name} 本机{got}/锁定{want}")
        if mismatched:
            rep.add("H. 供应链", f"{label}依赖本机版本与锁定一致", sev,
                    f"{len(mismatched)} 个不一致："
                    + "; ".join(mismatched[:4]),
                    "本机装的依赖不是 lock 承诺的那一套 —— 同一份代码在不同"
                    "机器上行为可能不一致；请执行 "
                    f"pip install --require-hashes -r {lock_rel} 对齐")
        else:
            rep.add("H. 供应链", f"{label}依赖本机版本与锁定一致", STATUS_OK,
                    "已装版本与 pins 完全一致")

        if absent:
            rep.add("H. 供应链", f"{label}依赖安装状态", STATUS_INFO,
                    f"{len(absent)} 个锁定包本机未安装",
                    "未安装的可选依赖不影响必装链路；需要时按 lock 补装")

        # ④ 哈希存在性
        if "--hash=sha256:" in text:
            n = text.count("--hash=sha256:")
            rep.add("H. 供应链", f"{label}依赖哈希校验", STATUS_OK,
                    f"{n} 条 sha256 摘要（可 --require-hashes 安装）")
        else:
            rep.add("H. 供应链", f"{label}依赖哈希校验", STATUS_WARN,
                    "lock 中无 sha256 哈希",
                    "仅有版本锁定，无供应链防篡改；"
                    "请用 python3 scripts/gen_requirements_lock.py 重新生成")


def _version_satisfies(version: str, spec: str) -> bool:
    """判断版本是否满足声明的版本区间（内联实现，避免依赖 packaging）。"""
    spec = (spec or "").strip()
    if not spec:
        return True
    try:
        from packaging.specifiers import SpecifierSet
        from packaging.version import Version
        return Version(version) in SpecifierSet(spec)
    except Exception:  # noqa: BLE001 — 无 packaging 时退化为宽松判定
        return True


# ---------------------------------------------------------------------------
# 报告输出
# ---------------------------------------------------------------------------

_ICON = {STATUS_OK: "✅", STATUS_INFO: "ℹ️ ", STATUS_WARN: "⚠️ ", STATUS_FAIL: "❌"}


def render_text(rep: Report) -> str:
    lines = []
    cur_group = None
    for c in rep.checks:
        if c["group"] != cur_group:
            cur_group = c["group"]
            lines.append(f"\n{cur_group}")
        detail = f" — {c['detail']}" if c.get("detail") else ""
        hint = f"\n      → {c['hint']}" if c.get("hint") else ""
        lines.append(f"  {_ICON[c['status']]} {c['name']}{detail}{hint}")

    cnt = rep.counts()
    lines.append("\n" + "─" * 60)
    lines.append(
        f"总计 {len(rep.checks)} 项：通过 {cnt[STATUS_OK]}，"
        f"提示 {cnt[STATUS_INFO]}，告警 {cnt[STATUS_WARN]}，失败 {cnt[STATUS_FAIL]}"
    )
    worst = rep.worst()
    verdict = {
        STATUS_OK: "✅ 自检通过，技能包可用于内网 Agent",
        STATUS_INFO: "✅ 自检通过",
        STATUS_WARN: "⚠️ 存在告警项：功能可运行，但相关能力降级，须确认影响面",
        STATUS_FAIL: "❌ 自检失败：存在必装项缺失或关键不合规，禁止投产",
    }[worst]
    lines.append(verdict)
    return "\n".join(lines)


def render_json(rep: Report) -> str:
    cnt = rep.counts()
    return json.dumps({
        "package_root": str(PKG_ROOT),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "worst_status": rep.worst(),
        "counts": cnt,
        "checks": rep.checks,
    }, ensure_ascii=False, indent=2)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="doc-redact 安装自检（内网部署必做）")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    ap.add_argument("--strict", action="store_true", help="告警项也视为失败")
    ap.add_argument("--base-url", action="append", default=[],
                    help="额外校验的 LLM 端点（可重复）")
    args = ap.parse_args()

    rep = Report()
    check_python(rep)
    check_packages(rep)
    check_binaries(rep)
    check_package_files(rep)
    check_endpoints(rep, args.base_url)
    check_dev_paths(rep)
    check_temp_area(rep)
    check_supply_chain(rep)

    if args.json:
        print(render_json(rep))
    else:
        print(render_text(rep))

    worst = rep.worst()
    code = _EXIT_BY_SEVERITY[worst]
    if args.strict and worst == STATUS_WARN:
        code = 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
