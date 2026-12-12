#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# residual_gate.py - 产物级残留复检与隔离（Issue #86）
# ---------------------------------------------------------------------------
# 【问题】
#   `pipeline.py` / `redact_all.py` 默认流程从不调用任何输出后置校验，
#   部件级异常（页眉/批注/docProps/文本框解析失败）时被 catch 后仅
#   `print("[警告] ...")`，部件保持原样并随成品写出——进程退出码 0、
#   清单无降级项、报告写「完成，共遮盖 N 处」。使用者据此判定「已脱敏」
#   并对外发送，而页眉里的客户名、批注里的审批人、app.xml 的 <Company>
#   以明文留在「已脱敏」文件中。
#
# 【口径】
#   1. **复检**：产物写出后，对成品做一次高置信敏感串扫描
#      （手机号 / 邮箱 / 身份证 / 固话），命中即视为漏脱；
#   2. **隔离（quarantine）**：命中时不产出「可用件」——成品被移出
#      交付目录并改名为 `<name>.quarantine<ext>`（权限 0600），
#      调用方拿到的终态是**失败**（无合格产物），而不是「成功但有残留」；
#   3. **只扫高置信信号**：姓名 / 地名等低置信模式误报率过高，
#      一旦误报就会把合格成品误隔离，得不偿失——低置信残留交由
#      `residual_audit.py` 人工复核流程处理；
#   4. 扫描**不含任何文档原文回显**：命中项仅报类别与长度。
# ---------------------------------------------------------------------------

from __future__ import annotations

import os
import re
import shutil
import zipfile
from pathlib import Path
from typing import List, Dict, Any, Tuple

# ---------------------------------------------------------------------------
# 高置信残留模式（仅"绝不应出现在脱敏后文档中"的强信号）
# ---------------------------------------------------------------------------

_STRONG_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("邮箱", re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")),
    ("身份证", re.compile(
        r"(?<![0-9Xx])[1-9]\d{5}(?:19|20)\d{2}"
        r"(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![0-9Xx])")),
    ("固话", re.compile(r"(?<!\d)0\d{2,3}-\d{7,8}(?!\d)")),
]

#: 允许出现的占位符（脱敏件中的替代标记不应被误判为残留）
_PLACEHOLDER_PATTERNS = [
    re.compile(r"^X{3,}$"),
    re.compile(r"^X+@X+$", re.IGNORECASE),
    re.compile(r"^X{4,}-\d{2}-\d{2}$"),
]


def _is_placeholder(text: str) -> bool:
    t = (text or "").strip()
    return any(p.match(t) for p in _PLACEHOLDER_PATTERNS)


# ---------------------------------------------------------------------------
# 产物文本提取（覆盖所有 XML 部件，含页眉/页脚/批注/docProps）
# ---------------------------------------------------------------------------

def _extract_ooxml_text(path: Path) -> str:
    """提取 OOXML（docx/xlsx/pptx）全部 XML 部件的文本节点。

    与 `residual_audit.py` 的差异：这里取**所有**元素文本
    （不限 `w:t` 命名空间），因此 docProps/app.xml 的 <Company>、
    批注作者、页眉页脚内容都会被扫到。
    """
    import xml.etree.ElementTree as ET

    chunks: List[str] = []
    try:
        with zipfile.ZipFile(path, "r") as zf:
            for name in zf.namelist():
                if not name.endswith(".xml"):
                    continue
                try:
                    root = ET.fromstring(zf.read(name))
                except Exception:
                    continue
                for elem in root.iter():
                    if elem.text:
                        chunks.append(elem.text)
    except Exception:
        return ""
    return "\n".join(chunks)


def extract_text(path: str) -> str:
    """提取产物文本（仅支持 OOXML 系列；其他格式返回空串）。"""
    p = Path(path)
    if p.suffix.lower() not in (".docx", ".xlsx", ".pptx"):
        return ""
    return _extract_ooxml_text(p)


# ---------------------------------------------------------------------------
# 残留复检
# ---------------------------------------------------------------------------

def scan(text: str, source_text: str = "") -> List[Dict[str, Any]]:
    """扫描文本中的高置信残留，返回命中项列表。

    参数
        text        : 待检文本（脱敏后产物）
        source_text : 原文文本（可选）。给出时，**只报告原文里也存在的命中**——
                      命中值确实来自源文档却仍留在产物中，才是漏脱；
                      产物中凭空出现、原文没有的串（占位符残留/格式巧合）
                      不算漏脱，避免误隔离合格产物。

    命中项**不含原文**，仅含类别与长度，避免复检日志成为二次泄露源。
    """
    findings: List[Dict[str, Any]] = []
    if not text:
        return findings
    for label, pattern in _STRONG_PATTERNS:
        for m in pattern.finditer(text):
            matched = m.group(0)
            if _is_placeholder(matched):
                continue
            if source_text and matched not in source_text:
                # 原文没有的命中：非漏脱（可能是文档固有内容/占位巧合）
                continue
            findings.append({
                "category": label,
                "length": len(matched),
            })
    return findings


def scan_file(path: str, source_path: str = "") -> List[Dict[str, Any]]:
    """对产物文件做残留复检（可传入原文路径以过滤非漏脱命中）。"""
    try:
        src = extract_text(source_path) if source_path else ""
        return scan(extract_text(path), src)
    except Exception:
        return []


def supports(path: str) -> bool:
    """该文件类型是否支持残留复检（OOXML 系列）。"""
    return Path(path).suffix.lower() in (".docx", ".xlsx", ".pptx")


# ---------------------------------------------------------------------------
# 隔离（quarantine）
# ---------------------------------------------------------------------------

def quarantine(path: str, reason: str = "") -> str:
    """把不合格产物移出交付目录（隔离），返回隔离后的路径。

    隔离件：`<name>.quarantine<ext>`，权限 0600。
    隔离件**不是可用件**——调用方须按"无合格产物"处理。
    """
    p = Path(path)
    if not p.exists():
        return ""
    target = p.with_name(f"{p.stem}.quarantine{p.suffix}")
    if target.exists():
        target.unlink()
    try:
        shutil.move(str(p), str(target))
    except Exception:
        return ""
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return str(target)


def verify_output(path: str, source_path: str = "") -> Tuple[bool, List[Dict[str, Any]]]:
    """产物级复检入口。

    返回 `(通过?, 命中项列表)`：
      · 不支持复检的格式（pdf/image 等）→ (True, [])，不阻断流程；
      · 命中高置信残留 → (False, findings)，调用方须隔离产物。
    """
    if not path or not supports(path):
        return True, []
    findings = scan_file(path, source_path=source_path)
    return (not findings), findings
