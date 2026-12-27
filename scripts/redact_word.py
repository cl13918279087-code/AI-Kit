from typing import Optional
#!/usr/bin/env python3
"""
redact_word.py - Word 文档脱敏脚本
支持 .docx（OOXML）和 .doc（Word 97-2003 OLE2 格式）

核心策略：直接操作 ZIP/XML（lxml + zipfile），完全绕开 python-docx 的
         保存时 run 合并问题，100% 保留 Word 样式（标题/表格/页眉/页脚/格式）。

处理范围：
  - 正文段落、表格单元格、页眉页脚、文本框
  - 批注、修订痕迹、文档属性（作者/最后修改人）
  - 嵌入图片文件名（银行 Logo 检测）

依赖: lxml
安装: pip install lxml
注意: .doc 格式通过 LibreOffice 转换为 .docx 再处理
"""

import sys
import re
import difflib
import zipfile
import shutil
import subprocess
import tempfile
import threading
import platform
import os
import logging as _logging
from pathlib import Path

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
from common_rules import apply_redactions, protect_iso_datetimes, restore_iso_datetimes, find_libreoffice, redact_filename_stem, load_agent_decisions
from common_rules import apply_redactions_xml_aware
from entity_detector import build_llm_detector
from workdir import work_dir
import secure_tmp
import zip_guard
import degradation
import run_context

_llm_logger = _logging.getLogger("redact_word.llm")

# ---------------------------------------------------------------------------
# Agent 评审决策上下文（方式一：分阶段交互）
# 由 redact_all.py 的 --agent-decisions 参数在调用时设置
# ---------------------------------------------------------------------------
_MANIFEST_OVERRIDE_PATH: str = None  # 类型提示用，实际为 str | None


def _set_manifest_override(path: str) -> None:
    """设置 Agent 评审决策文件路径（由 redact_all.py 调用前设置）"""
    global _MANIFEST_OVERRIDE_PATH
    _MANIFEST_OVERRIDE_PATH = path


def _get_skip_texts() -> set:
    """从决策文件加载需跳过的实体文本集合"""
    if not _MANIFEST_OVERRIDE_PATH:
        return set()
    decisions = load_agent_decisions(_MANIFEST_OVERRIDE_PATH)
    return {t for t, d in decisions.items() if d == "skip"}


# Word XML 命名空间
NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{NS}}}"


def _iter_text_nodes(tree):
    """迭代所有 w:t 文本节点（跨 runs）"""
    return tree.iter(f"{W}t")


def _iter_all_text_elements(body):
    """迭代 body 内所有含文本的 w:r 或 w:t 元素"""
    for elem in body.iter(f"{W}r", f"{W}hyperlink", f"{W}smartTag"):
        yield elem


# ---------------------------------------------------------------------------
# .docx 处理（XML 级别直接编辑）
# ---------------------------------------------------------------------------

def redact_docx(input_path: str, output_path: str, detector=None) -> dict:
    """
    处理 .docx 文件：解压 → XML 遍历替换 → 重新打包。
    特点：完全保留 Word 所有内置样式、主题、宏、OLE 对象。
    """
    tmp_dir = secure_tmp.mkdtemp_secure("redact_docx_")
    counts = {}
    # R7：每次处理重置人工检查清单
    # 【Issue #86】改用会话级上下文（线程/任务级隔离），
    # 杜绝批量/并发下"A 文件异常被记到 B 文件名下"的串味。
    run_context.reset(run_id=Path(input_path).name)

    try:
        # ① 解压
        with zipfile.ZipFile(input_path, "r") as zf:
            # 【Issue #94】解压前资源保护体检（zip bomb 防护）：
            # 越界即拒绝，不产生任何磁盘写入。
            zip_guard.safe_extractall(zf, tmp_dir, config=zip_guard.current_config())

        # ② 处理 word/document.xml（正文）
        doc_xml = tmp_dir / "word" / "document.xml"
        if doc_xml.exists():
            reset_confirmed_names()
            c = _process_word_xml_with_llm(doc_xml, detector, "正文")
            _merge_counts(counts, c)

        # ②b R-㉘（v1.3.9，响应 Issue #15-C9，赵辉）：表头驱动列脱敏
        # 表头含"变更人/修改人/审核人/修订人"等关键词的列 → 整列人名脱敏
        _process_table_columns(doc_xml, counts)
        # ②c 表单式表格（标签格 + 值格）：主持人/记录人/与会人员等
        _process_table_form_names(doc_xml, counts)

        # ②d R14：已确认姓名的全文传播（含文本框/页眉页脚里的孤立出现）
        #   姓名判定证据常在局部（姓名列/名单块），出现却散布全文；
        #   实测「石艳平」在文本框单独成段处与正文叙述处双重漏遮。
        try:
            _propagate_confirmed_names(doc_xml, counts)
        except Exception as e:  # aikit-bare-except: 预期=XML解析失败 兜底=跳过传播 降级=是
            _mark_part_failure("姓名传播 正文", e)

        # ③ 处理页眉页脚（*.xml）
        # 【Issue #86】每个部件独立包裹：某部件异常不再中断整篇处理，
        # 但必须登记为 critical 降级（该部件未脱敏，须人工复核），
        # 并最终反映到退出码——杜绝"仅 print 警告却输出成功件"。
        for xml_file in sorted((tmp_dir / "word").glob("header*.xml")):
            _safe_process_part(
                f"页眉 {xml_file.name}",
                lambda p=xml_file: _process_word_xml_with_llm(p, detector,
                                                            f"页眉 {p.name}"),
            )
        for xml_file in sorted((tmp_dir / "word").glob("footer*.xml")):
            _safe_process_part(
                f"页脚 {xml_file.name}",
                lambda p=xml_file: _process_word_xml_with_llm(p, detector,
                                                            f"页脚 {p.name}"),
            )

        # ④ 处理批注
        comments_xml = tmp_dir / "word" / "comments.xml"
        if comments_xml.exists():
            _safe_process_part(
                "批注",
                lambda: _process_word_xml_with_llm(comments_xml, detector, "批注"),
            )

        # ⑤ 处理文本框（wps:txbx / wpg:txbx）
        # 注意：document.xml 已由 step ② 处理，跳过避免双重处理破坏 XML 结构
        for xml_file in sorted((tmp_dir / "word").glob("*.xml")):
            if xml_file.name == "document.xml":
                continue
            _process_txbx_xml(xml_file, counts)

        # ⑥ R-㉑（v1.3.9，响应 Issue #15-C2，赵辉）：嵌入附件（OLE Package）递归脱敏
        # word/embeddings/oleObject*.bin → olefile 定位 package 流 → 按内容类型路由
        _process_embeddings(tmp_dir, detector, counts)

        # ⑦ 文档属性（作者、标题、最后修改人）
        core_xml = tmp_dir / "docProps" / "core.xml"
        if core_xml.exists():
            _process_xml_file(core_xml, "文档属性")

        # ⑦b R-C（Issue #3 漏4，v1.3.0）：补齐 app.xml / custom.xml
        # app.xml 的 <Company> 字段常泄露银行名；custom.xml 含自定义属性
        # （如"发文单位""密级"），均为真实泄露点
        for prop_name, label in (("app.xml", "应用属性"), ("custom.xml", "自定义属性")):
            prop_xml = tmp_dir / "docProps" / prop_name
            if prop_xml.exists():
                _process_xml_file(prop_xml, label)

        # ⑧ 银行 Logo 图片（文件名含敏感关键词 → 纯黑图）
        # R6：页眉/页脚 .rels 引用的图片一律确定性遮盖，不赌 OCR/尺寸检测
        media_dir = tmp_dir / "word" / "media"
        if media_dir.exists():
            _redact_bank_logos(media_dir, force_names=_header_footer_image_names(tmp_dir))

        # ⑧ 重新打包
        _repack_docx(tmp_dir, output_path)

    finally:
        secure_tmp.unregister(tmp_dir)
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return counts


# R14（2026-12-27）：文档级「已确认姓名」— 任一处被判定为姓名后，
# 全文其余出现处一并遮盖。
# 【实测背景】尖刀组UAT3测试规划：「石艳平」在文本框里单独成段（无上下文，
#   规则够不着），但在正文「由运营零售的石艳平收集」处同样漏遮；
#   人名的判定证据往往是**局部的**（某一处是姓名列），而出现是**全局的**。
_DOC_CONFIRMED_NAMES: set = set()


def reset_confirmed_names() -> None:
    """每次文档处理开始前清空（避免跨文件串味）。"""
    _DOC_CONFIRMED_NAMES.clear()


def _record_confirmed_names(original: str, masked: str) -> None:
    """把「原文 → 遮盖后」的差异片段登记为已确认姓名。"""
    if not original or masked == original or not _DOC_CONFIRMED_NAMES.__class__:
        return
    from name_region_detector import is_name_shaped

    try:
        from common_rules import _segment_name_chain, _get_gated_surnames, _get_name_pool_set
        import difflib
    except ImportError:  # aikit-bare-except: 预期=导入失败 兜底=跳过登记 降级=是
        return
    sm = difflib.SequenceMatcher(None, original, masked, autojunk=False)
    for tag, i1, i2, _j1, _j2 in sm.get_opcodes():
        if tag not in ("replace", "delete") or i2 <= i1:
            continue
        frag = original[i1:i2].strip()
        if not frag:
            continue
        if 2 <= len(frag) <= 4 and is_name_shaped(frag, allow_extra_surnames=True):
            _DOC_CONFIRMED_NAMES.add(frag)
            continue
        # 连写姓名串：切分成单个姓名后逐个登记
        if len(frag) >= 6:
            toks = _segment_name_chain(frag, set(_get_gated_surnames()),
                                       _get_name_pool_set())
            if toks:
                for tk in toks:
                    if is_name_shaped(tk, allow_extra_surnames=True):
                        _DOC_CONFIRMED_NAMES.add(tk)


def _propagate_confirmed_names(path: Path, counts: dict) -> None:
    """把已确认姓名在（同一部件内的）所有出现处一并遮盖。"""
    if not _DOC_CONFIRMED_NAMES:
        return
    from lxml import etree

    parser = etree.XMLParser(remove_blank_text=False, recover=True)
    tree = etree.parse(str(path), parser)
    root = tree.getroot()
    changed = False
    for p in root.iter(f"{W}p"):
        t_nodes = [t for r in p.iter(f"{W}r") for t in r.iter(f"{W}t")]
        if not t_nodes:
            continue
        texts = [t.text or "" for t in t_nodes]
        combined = "".join(texts)
        if not combined:
            continue
        new_combined = combined
        for name in _DOC_CONFIRMED_NAMES:
            if len(name) < 3 or name not in new_combined:
                continue
            # 只传播 3 字以上姓名（2 字与地名/机构词同形，实测把
            # 「南平自来水」「洪山支行」误遮成「XXX自来水」「XXX支行」）
            pos = new_combined.find(name)
            while pos != -1:
                tail = new_combined[pos + len(name):pos + len(name) + 3]
                if tail.startswith(("支行", "分行", "银行", "公司", "自来水",
                                    "大学", "学院", "政府", "医院")):
                    pos = new_combined.find(name, pos + 1)
                    continue
                new_combined = (new_combined[:pos] + "XXX"
                                + new_combined[pos + len(name):])
                pos = new_combined.find(name, pos + 3)
        if new_combined == combined:
            continue
        new_texts = _redistribute_paragraph(texts, new_combined)
        for t, nt in zip(t_nodes, new_texts):
            if (t.text or "") != nt:
                t.text = nt
        changed = True
        counts["姓名传播"] = counts.get("姓名传播", 0) + 1
    if changed:
        tree.write(str(path), xml_declaration=True, encoding="UTF-8", standalone=True)


def _redistribute_text_nodes(t_nodes: list, redacted: str) -> None:
    """
    将 redacted 文本正确分配到同 run 的所有 w:t 节点。

    策略：按原始各 w:t 节点的长度精确计算字符区间，
    将 redacted 文本直接按区间切片分配。
    避免 round() 累加导致的舍入误差导致的节点间字符错位。

    修复记录（v3 - 2026-09-05）：
      旧逻辑用 round() 累加计算配额，当 redacted 文本与 original 长度
      不等时（如日期 YYYY年MM月DD日 替换 2015年3月29日），round()
      累加误差会在节点间扩散，导致后续节点内容错位。
      新逻辑：精确按节点原始起止位置分配 redacted 区间，零舍入误差。
    """
    if not t_nodes:
        return

    if len(t_nodes) == 1:
        t_nodes[0].text = redacted
        return

    # 多 t_node：收集每个 t_node 的原始长度
    original_lens = [len(t.text or "") for t in t_nodes]
    total_original = sum(original_lens)

    if total_original == 0:
        t_nodes[0].text = redacted
        for t in t_nodes[1:]:
            t.text = None
        return

    # 精确位置分配：按节点原始起止位置，直接切片 redacted
    for i, tn in enumerate(t_nodes):
        n_start = sum(original_lens[:i])
        n_end = n_start + original_lens[i]
        # 最后一个节点拿 redacted 剩余全部（处理舍入）
        chunk = redacted[n_start:n_end]
        if i == len(t_nodes) - 1:
            chunk = redacted[n_start:]
        tn.text = chunk


# R-⑥（v1.3.3）：段落级差异回写工具上移至 common_rules（DOCX/PPTX 共用），
# 此处保留别名以兼容既有调用。
from common_rules import redistribute_paragraph as _redistribute_paragraph


def _extract_full_text(root) -> tuple:
    """
    提取 XML 树中所有 w:t 文本（文档顺序，跨 run 拼接）。
    返回 (拼接文本, w:t 节点列表, 每个节点的字符区间列表)。
    区间与节点一一对应，供 LLM offset 精确替换使用。

    【Issue #83 修复】ranges 与 nodes 必须**严格一一对应**：
    段落分隔符 "\\n" 只计入 full_text 的 offset（保证全文偏移正确），
    但**不得**为它单独占一个 ranges 槽位——否则 ranges 与 nodes 整体错位
    一位，跨段 span 会被写进错误段落（实测：身份证号被写入"张三"的 span
    打断成 XXX + 15 位明文残留）。
    """
    # 按段落（</w:p>）分组 w:t 节点，并在段落末尾加换行符
    paras_nodes = []
    para_nodes = []
    for node in root.iter(f"{W}p"):
        para_nodes = list(node.iter(f"{W}t"))
        if para_nodes:
            paras_nodes.append(para_nodes)
    # 按文档顺序平铺，为每段末尾加 \n（最后一端除外）
    parts, nodes, ranges = [], [], []
    offset = 0
    for pi, pnodes in enumerate(paras_nodes):
        for node in pnodes:
            t = node.text or ""
            parts.append(t)
            nodes.append(node)
            ranges.append((offset, offset + len(t)))
            offset += len(t)
        if pi < len(paras_nodes) - 1:
            # 分隔符只进文本，不进 ranges（保持 ranges 与 nodes 对齐）
            parts.append("\n")
            offset += 1
    assert len(nodes) == len(ranges)
    return "".join(parts), nodes, ranges


def _build_llm_offset_map(full_text: str, llm_input: str) -> list:
    """
    建立 llm_input 字符偏移 → full_text 字符偏移的逐字符映射。

    【Issue #83 修复】LLM 层收到的文本是**预筛后的子集** llm_input
    （仅含疑似人名的段落），而回写用的是 full_text 坐标系。
    两者不是同一坐标系，直接套用 LLM 返回的 start/end 必然漂移
    （把实体写进错误位置，打断同段的其它实体）。
    llm_input 由 full_text 的若干**整行按原顺序**拼接而成，
    因此可逐行在 full_text 中顺序定位，建立精确映射。

    返回长度 len(llm_input) 的列表：元素为该字符在 full_text 中的绝对偏移；
    无法定位处为 -1。
    """
    if not llm_input:
        return []
    # full_text 按行拆，记录每行在全文中的起始偏移
    full_lines = full_text.split("\n")
    full_line_starts = []
    off = 0
    for ln in full_lines:
        full_line_starts.append(off)
        off += len(ln) + 1  # +1 为换行符

    # llm_input 的行 → full_text 中的行（按顺序贪心匹配）
    llm_lines = llm_input.split("\n")
    mapping = [-1] * len(llm_input)
    cursor = 0  # full_lines 游标
    llm_off = 0
    for lline in llm_lines:
        # 在 full_lines 中自 cursor 起顺序查找该行
        hit = -1
        for i in range(cursor, len(full_lines)):
            if full_lines[i] == lline:
                hit = i
                break
        if hit < 0:
            # 容错：整行匹配失败则退化为子串查找
            for i in range(cursor, len(full_lines)):
                if lline and lline in full_lines[i]:
                    hit = i
                    break
        if hit < 0:
            llm_off += len(lline) + 1
            continue
        base = full_line_starts[hit]
        # 逐字符映射（子串兜底时按出现位置对齐）
        sub_off = full_lines[hit].find(lline) if lline else 0
        if sub_off < 0:
            sub_off = 0
        for k in range(len(lline)):
            if llm_off + k < len(mapping):
                mapping[llm_off + k] = base + sub_off + k
        # 行分隔符 "\n" 同样映射（指向 full_text 中该行的换行位置）
        sep_pos = llm_off + len(lline)
        if sep_pos < len(mapping):
            nl_pos = base + len(full_lines[hit])
            if nl_pos < len(full_text) and full_text[nl_pos] == "\n":
                mapping[sep_pos] = nl_pos
            else:
                mapping[sep_pos] = -1
        llm_off += len(lline) + 1
        cursor = hit + 1
    return mapping


def _manifest_to_spans(full_text: str, manifest, node_texts: list = None,
                       offset_map: list = None) -> list:
    """
    将检测清单转换为 (start, end, text, replacement, source) 区间列表。
    使用字符偏移在 full_text 中定位，区间与 _extract_full_text 的 ranges 完全对应。

    offset_map: llm_input → full_text 的偏移映射（见 _build_llm_offset_map）。
    传入时，manifest 中的 start/end 会先经该映射转换到 full_text 坐标系，
    避免"预筛文本偏移"与"全文偏移"混用造成的位置漂移。
    """
    spans = []
    search_from = 0
    skip_texts = _get_skip_texts()
    for ent in manifest.entities:
        text = (ent.text or "").strip()
        if not text or len(text) < 2:
            continue  # 跳过单字（避免误匹配"时/我/行"）
        if skip_texts and text in skip_texts:
            continue  # Agent 标记跳过，不遮盖
        source = getattr(ent, "source", "") or ""
        # Issue #22 修复：优先使用检测方返回的精确字符偏移（start/end）
        pos = getattr(ent, "start", None)
        end = getattr(ent, "end", None)
        if pos is not None and end is not None and 0 <= pos < end:
            # 偏移基准转换：预筛文本坐标系 → 全文坐标系
            if offset_map:
                if end > len(offset_map):
                    pos = end = None
                else:
                    new_pos = offset_map[pos]
                    new_end = offset_map[end - 1] + 1 if end - 1 < len(offset_map) else -1
                    if new_pos < 0 or new_end <= new_pos:
                        pos = end = None
                    else:
                        pos, end = new_pos, new_end
            if pos is not None and end is not None and 0 <= pos < end <= len(full_text):
                # 校验：偏移处必须确实是该实体文本，否则视为漂移，回退文本搜索
                if full_text[pos:end] != text:
                    pos = end = None
        if pos is not None and end is not None and 0 <= pos < end <= len(full_text):
            # 偏移在文本范围内，直接使用（位置级精确对齐）
            spans.append((pos, end, text, ent.replacement or "XXX", source))
            search_from = end
        else:
            # 回退：文本搜索（兼容无偏移的旧 manifest）
            pos = full_text.find(text, search_from)
            match_len = len(text)
            if pos < 0:
                # 容错：忽略空格差异（如 run 间有空格）
                fuzzy = re.compile(re.escape(text).replace(r"\ ", r"\s*"))
                m = fuzzy.search(full_text, search_from)
                if m:
                    pos = m.start()
                    match_len = m.end() - m.start()
            if pos < 0:
                continue
            search_from = pos + match_len
            spans.append((pos, pos + match_len, text, ent.replacement or "XXX", source))

    # 排序并合并重叠区间
    spans.sort(key=lambda x: (x[0], -x[1]))
    merged = []
    for sp in spans:
        if merged and sp[0] < merged[-1][1]:
            last = merged[-1]
            if sp[1] > last[1]:
                merged[-1] = (last[0], sp[1], last[2], last[3], last[4])
        else:
            merged.append(sp)
    return merged


def _apply_spans_to_nodes(nodes, ranges, spans) -> int:
    """
    按 offset 区间把替换写入对应 w:t 节点（支持实体跨多个 run 拆分）。
    使用 bisect 精确定位每个子区间属于哪个节点，从右往左应用。
    spans 格式: (start, end, text, replacement[, source])

    【Issue #83 修复】
      1. spans 现为 5 元组（末尾带 source），解包需兼容 4/5 元组。
      2. 节点定位改用**节点起始偏移**二分（原实现用 node_ends 二分，
         在存在空节点（len=0）时会定位到错误节点）。
      3. 跨节点 span（实体被 Word 拆进多个 run）不再整体跳过：
         替换串写入首个受影响节点，其余节点删除被覆盖的字符。
         原实现"跨节点即跳过"，会让跨 run 的身份证/邮箱彻底漏脱。
    """
    import bisect
    replaced = 0
    if not nodes or not ranges:
        return 0
    # node_starts[i] = ranges[i][0]，用于二分定位 span 所属节点
    node_starts = [r[0] for r in ranges]

    for sp in reversed(spans):
        start, end = sp[0], sp[1]
        repl = sp[3]
        if start >= end:
            continue
        # 找最后一个 node_start <= start 的节点
        idx = bisect.bisect_right(node_starts, start) - 1
        if idx < 0:
            idx = 0
        # 该节点是否覆盖 span 起点（空节点会跳过）
        n_start, n_end = ranges[idx]
        if not (n_start <= start < n_end):
            # 起点落在空节点上：向前找最近的非空覆盖节点
            j = idx
            found = False
            while j >= 0:
                ns, ne = ranges[j]
                if ns <= start < ne:
                    idx, found = j, True
                    break
                j -= 1
            if not found:
                continue

        # 收集 span 覆盖到的所有节点
        affected = [idx]
        k = idx + 1
        while k < len(ranges) and ranges[k][0] < end:
            affected.append(k)
            k += 1

        if len(affected) == 1:
            n_start, n_end = ranges[idx]
            node_text = nodes[idx].text or ""
            local_s = max(0, min(start - n_start, len(node_text)))
            local_e = max(0, min(end - n_start, len(node_text)))
            if local_s >= local_e:
                continue
            nodes[idx].text = node_text[:local_s] + repl + node_text[local_e:]
            replaced += 1
        else:
            # 跨节点：替换串写入首个节点，其余节点删除被覆盖部分
            first = affected[0]
            n_start = ranges[first][0]
            node_text = nodes[first].text or ""
            local_s = max(0, min(start - n_start, len(node_text)))
            nodes[first].text = node_text[:local_s] + repl
            for j in affected[1:]:
                ns, ne = ranges[j]
                nt = nodes[j].text or ""
                ls = max(0, min(start - ns, len(nt))) if j == affected[1] else 0
                le = max(0, min(end - ns, len(nt)))
                if ls < le:
                    nodes[j].text = nt[:ls] + nt[le:]
            replaced += 1

    return replaced


def _process_word_xml_with_llm(path: Path, detector=None, label: str = "") -> dict:
    """
    对 Word XML 文件执行脱敏（LLM 智能检测 + regex 兜底）。

    流程：
      1. _extract_full_text() 提取全量文本（跨 run 拼接，含表格单元格）
      2. 检测器识别敏感实体 → 转 offset 区间
      3. 优先按 offset 精确替换（支持实体跨多个 run）
      4. regex 兜底（保留原有逻辑，保证覆盖率）

    detector 为 None 或检测失败时，自动退化为纯 regex 脱敏（不抛异常）。

    修复记录（v2 - 2026-08-23）：
      - 修复双加工问题：LLM步骤修改节点后，regex步骤跳过已处理节点，避免
        重复修改导致文本分配错位（XML腐败根因之一）
      - 修复多t节点文本分配错误：regex步骤现在正确将redacted文本分配到
        同run的所有w:t节点，而非只写ts[0]后清空其余
    """
    from lxml import etree

    counts = {}
    parser = etree.XMLParser(remove_blank_text=False, recover=True)
    tree = etree.parse(str(path), parser)
    root = tree.getroot()

    full_text, nodes, ranges = _extract_full_text(root)

    # 追踪LLM已修改的节点（用于避免regex步骤双加工）
    llm_modified_nodes = set()

    # ① LLM 智能检测（失败静默降级，不阻断脱敏）
    # 策略：只把含姓名特征的段落送 LLM（regex 预筛），避免全量超时
    spans = []
    if detector is not None and full_text.strip() and len(full_text.strip()) >= 8:
    
        try:
            # 预筛：提取含"负责人"/"联系人"/"支持人员"等角色词的段落
            # 这些段落最可能含人名，是 regex 的盲区
            # 预筛：收集所有可能含人名的段落（扩大覆盖，不止角色词）
            role_word_lines = []
            para_list = full_text.split("\n")
            # 1) 含角色词的段落
            for para in para_list:
                if any(kw in para for kw in ["负责人", "联系人", "支持人员", "联系人：", "负责人：", "系统负责人", "项目负责人", "编写人", "审核人", "批准人"]):
                    role_word_lines.append(para)
            # 2) 含已知姓氏紧接汉字的段落（人名特征）
            # 从 config 加载姓氏池，避免硬编码
            import json as _json
            try:
                _cfg = _json.load(open(Path(__file__).parent.parent / "config.json", encoding="utf-8"))
                _surname_pool = _cfg.get("surname_pool", "")
            except Exception:  # aikit-bare-except: 预期=OSError/JSONDecodeError 兜底=用内置姓氏池 降级=否
                _surname_pool = "赵钱孙杨戈藏吴郑王冯陈褚卫蒋沈曾符朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳酆鲍史唐费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁钟徐骆高夏蔡田樊胡凌霍虞万支柯昝管卢莫经房裘缪干解应宗丁宣邓单洪包诸左石崔吉钮龚林门龙段郑孔牛童浦施零厉刘卓曾廖"
            for para in para_list:
                if 2 <= len(para) <= 300:
                    for i, ch in enumerate(para):
                        if ch in _surname_pool and i + 2 < len(para):
                            c2 = para[i+1]
                            if "一" <= c2 <= "鿿":
                                role_word_lines.append(para)
                                break
            # 去重
            llm_input = "\n".join(dict.fromkeys(role_word_lines))[:15000]  # 最多15K字符
            # 【Issue #83 修复】建立 llm_input → full_text 的偏移映射，
            # 否则 LLM/检测器返回的 start/end（预筛文本坐标系）直接套用到
            # full_text（全文坐标系）会漂移，实体被写进错误位置。
            offset_map = _build_llm_offset_map(full_text, llm_input)
            if llm_input.strip():
                result_holder = [None, None]
                def _llm_call():
                    try:
                        result_holder[0] = detector.detect(llm_input)
                    except Exception as e:  # aikit-bare-except: 预期=检测器任意异常 兜底=记录异常由主流程降级为纯规则 降级=是
                        result_holder[1] = e
                t = threading.Thread(target=_llm_call)
                t.daemon = True
                t.start()
                t.join(timeout=300)
                if t.is_alive():
                    _llm_logger.warning("[%s] LLM 检测超时（>300s），跳过 LLM 层", label or path.name)
                elif result_holder[1]:
                    _llm_logger.warning("[%s] LLM 检测失败: %s", label or path.name, result_holder[1])
                elif result_holder[0]:
                    manifest = result_holder[0]
                    spans = _manifest_to_spans(full_text, manifest, offset_map=offset_map)
                    # 【Issue #83 修复】offset 精确回写层**只承载 LLM 实体**。
                    # 检测器 manifest 中的 role_word / regex 层实体属于
                    # "粗粒度提示"：role_word 用 2-4 字滑窗抓中文，
                    # 会把"汇报进展"一类业务短语当人名（实测 #21 用例
                    # 「需求组张经理汇报进展」被误脱为「需求组XXXXXX」），
                    # 且先于 regex 兜底写入会破坏段落结构，
                    # 使 common_rules 更精细的 #52 称谓口径失效。
                    # 这些实体一律交给段落级 regex 兜底处理。
                    llm_spans = [sp for sp in spans if len(sp) > 4 and sp[4] == "llm"]
                    if llm_spans:
                        _llm_logger.info("[%s] LLM 识别到 %d 个实体", label or path.name, len(llm_spans))
                    spans = llm_spans
        except Exception as e:
            _llm_logger.exception("[%s] LLM 检测异常，继续 regex 脱敏: %s", label or path.name, e)

    # ② offset 精确替换（优先）
    changed = False
    if spans:
        # 追踪哪些节点被LLM修改了
        before_texts = {node: (node.text or "") for node in nodes}
        n_replaced = _apply_spans_to_nodes(nodes, ranges, spans)
        for node in nodes:
            if node.text != before_texts.get(node):
                llm_modified_nodes.add(node)
        if n_replaced:
            changed = True
            # 【Issue #83 修复】计数口径：区分实体来源。
            # 纯规则模式（LLM 不可用）下由角色词/正则层产生的实体，
            # 原先被计入"LLM实体"，统计与实际能力相反（实测误报 1 处）。
            # 现按 source 归类：llm → LLM实体，其余 → 规则实体。
            n_llm = sum(1 for sp in spans if len(sp) > 4 and sp[4] == "llm")
            n_rule = n_replaced - n_llm
            if n_llm > 0:
                counts["LLM实体"] = counts.get("LLM实体", 0) + n_llm
            if n_rule > 0:
                counts["规则实体"] = counts.get("规则实体", 0) + n_rule

    # ③ regex 兜底（R-A：段落级处理，含 LLM 已处理节点）
    # v1.3.0 修复（Issue #3 漏1/漏3/漏5）：Word 常把一句话拆进多个 run，
    # per-run 处理会漏掉跨 run 实体（"2015年4月"+"3日"、跨run邮箱/分行名）。
    # 现按段落聚合当前文本（含 LLM 已替换部分，占位符幂等）整段跑规则，
    # 差异区间用 _redistribute_paragraph 精确回写，未变更 run 文本原样保留。
    # 此前跳过 LLM 已修改节点会导致同段落剩余部分失去跨 run 上下文
    #（如 LLM 替换"方宫"后，同段"2015年4月|3日"无法整段匹配）。
    for p in root.iter(f"{W}p"):
        t_nodes = [t for r in p.iter(f"{W}r") for t in r.iter(f"{W}t")]
        if not t_nodes:
            continue

        texts = [t.text or "" for t in t_nodes]
        combined = "".join(texts)
        if not combined:
            continue

        redacted = apply_redactions(combined)
        if redacted == combined:
            continue
        _record_confirmed_names(combined, redacted)

        new_texts = _redistribute_paragraph(texts, redacted)
        for t, nt in zip(t_nodes, new_texts):
            if (t.text or "") != nt:
                t.text = nt
                # 文本首尾含空格时需保留空格声明，避免 Word 打开丢空格
                if nt != nt.strip():
                    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        changed = True
        counts["段落/单元格"] = counts.get("段落/单元格", 0) + 1

    if changed:
        # 写回文件（保持原有编码声明）
        tree.write(str(path), xml_declaration=True, encoding="UTF-8", standalone=True)
        print(f"  [更新] {label or path.name}")

    return counts


def _process_txbx_xml(path: Path, counts: dict) -> None:
    """
    处理文本框（wps:txbx / wpg:txbx）内的 XML。
    这些元素内嵌了完整的 <w:document> 片段。
    使用 lxml 解析 XML，只对 w:t 文本节点执行 apply_redactions，避免破坏 XML 结构。

    【Issue #78】改为**段落级聚合**（与正文通道 `_process_word_xml_with_llm` 一致）：
      · 原实现按 `w:t` **逐节点**脱敏 → Word/WPS 把一句话拆进多个 run 时
        （"演"+"练"、"张"+"三丰"），跨 run 的通用词无法命中整词保护表
        （通用词被整段吞掉 → 过度脱敏），跨 run 的实体无法识别（漏脱）；
      · 现按 `w:p` 聚合其下所有 `w:t` → 整段 `apply_redactions`
        → 用 `redistribute_paragraph` 做差异级精确回写（未变更 run 原样保留）；
      · 不在任何 `w:p` 内的游离 `w:t` 回退到逐节点处理（兼容异常结构）。
    """
    from lxml import etree

    try:
        parser = etree.XMLParser(remove_blank_text=False, recover=True)
        tree = etree.parse(str(path), parser)
        root = tree.getroot()

        changed = False

        # 一次性取出全部 w:t 节点并**保持强引用**——lxml 的元素代理在存活期内
        # 身份稳定，故可用 id() 精确标记「已按段落处理」的节点，
        # 避免第二遍回退处理时重复脱敏。
        all_t = list(root.iter(f"{W}t"))
        in_para_ids = set()
        for t_elem in all_t:
            anc = t_elem.getparent()
            while anc is not None:
                if anc.tag == f"{W}p":
                    in_para_ids.add(id(t_elem))
                    break
                anc = anc.getparent()

        # ① 段落级通道（跨 run 拼接 + 差异回写）
        for p in root.iter(f"{W}p"):
            t_nodes = [t for t in p.iter(f"{W}t")]
            if not t_nodes:
                continue
            texts = [t.text or "" for t in t_nodes]
            combined = "".join(texts)
            if not combined:
                continue
            redacted = apply_redactions(combined)
            if redacted == combined:
                continue
            new_texts = _redistribute_paragraph(texts, redacted)
            for t, nt in zip(t_nodes, new_texts):
                if (t.text or "") != nt:
                    t.text = nt
                    # 文本首尾含空格时需保留空格声明，避免 Word 打开丢空格
                    if nt != nt.strip():
                        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            changed = True
            counts["段落/单元格"] = counts.get("段落/单元格", 0) + 1

        # ② 游离节点回退（不在任何段落内的 w:t）
        for t_elem in all_t:
            if id(t_elem) in in_para_ids:
                continue
            original = t_elem.text or ""
            if not original:
                continue
            redacted = apply_redactions(original)
            if redacted != original:
                t_elem.text = redacted
                changed = True

        if changed:
            tree.write(str(path), xml_declaration=True, encoding="UTF-8", standalone=True)
            print(f"  [更新] 文本框 {path.name}")
            counts["文本框"] = counts.get("文本框", 0) + 1
    except Exception as e:
        # 【Issue #86】部件级失败：文本框内容保持原样（可能仍含明文），
        # 必须登记为 critical 降级 → manifest.degradations + 退出码非 0。
        _mark_part_failure(f"文本框 {path.name}", e)


def _process_xml_file(path: Path, label: str = "") -> None:
    """通用 XML 文件脱敏（不含 Word runs 结构）"""
    try:
        content = path.read_text("utf-8")
        # R-⑤（v1.3.2）：core.xml 的 ISO 8601 时间戳原样保留，防止日期规则
        # 命中日期部分产出非法时间戳（损坏文档属性）
        tokens = []
        if path.name == "core.xml":
            content, tokens = protect_iso_datetimes(content)
        # P0：XML 感知——只替换文本节点，标签与属性原样保留。
        # 否则 XML 属性名可能命中脱敏规则，产出非法 XML、损坏文档。
        redacted, _c = apply_redactions_xml_aware(content)
        if tokens:
            redacted = restore_iso_datetimes(redacted, tokens)
        if redacted != content:
            path.write_text(redacted, "utf-8")
            print(f"  [更新] {label or path.name}")
    except Exception as e:
        # 【Issue #86】部件级失败：docProps（作者/Company/自定义属性）
        # 或通用 XML 部件保持原样 —— 可能仍含明文敏感值，
        # 必须登记为 critical 降级（不再仅 print 警告）。
        _mark_part_failure(f"{label or path.name}", e)


# R7（2026-09-06）：静默失败治理 —— 所有无法自动处理/处理失败的媒体项
# 显式收集到人工检查清单，处理结束时统一汇报，绝不默默放过。
#
# 【Issue #86】原为模块级可变全局 `_MANUAL_CHECK_ITEMS`，跨调用共享 →
# 批量/并发场景下出现"A 文件的异常被记到 B 文件名下"的串味。
# 现改为**会话级状态**（run_context.RunContext，线程/任务级隔离），
# 每次处理开始 reset()，处理结束随结果 snapshot() 回传。
_MANUAL_CHECK_ITEMS: list = []   # 兼容旧引用（仅作只读镜像，不再是唯一来源）


def _manual_check_items() -> list:
    """当前运行的工检查项列表（会话级隔离）。"""
    return run_context.current().manual_check


class MetafileParseError(RuntimeError):
    """矢量图（WMF / EMF）解析失败（Issue #93）。

    【为什么要有这个异常】
      历史实现里 `_redact_wmf_buffer` / `_redact_emf_buffer` 解析失败时
      `except Exception: return buf` —— **静默返回原缓冲区**。后果是：
        · 图片内嵌的姓名/手机号原样留在产物里；
        · 无告警、不计降级、不进 manifest 的 degradations 段；
        · 外部无法区分「该图没有文字」与「该图文字没被处理」——
          这正是 Issue #86/#93 反复强调的 fail-open。
      现改为抛出本异常，由调用方统一登记人工检查 + 降级事件，
      使「未脱敏」在 manifest / 批量报告 / 退出码三处审计链上如实可见。
    """


def _mark_manual_check(item: str, reason: str) -> None:
    """记录一项需人工检查的媒体/处理异常。"""
    run_context.current().add_manual_check(str(item), str(reason))
    # 【审计链 P0-3】人工检查项同步登记为降级事件，
    # 使其进入 manifest / 批量报告 / 退出码三处审计链。
    degradation.record(
        "manual_check", degradation.LEVEL_WARN,
        detail=str(item)[:80], note=str(reason)[:200],
    )
    print(f"  [人工检查] {item}: {reason}", file=sys.stderr)


def _mark_part_failure(part: str, error: str) -> None:
    """登记**部件级失败**（Issue #86）。
    部件（页眉/页脚/批注/docProps/文本框等）处理异常时，该部件内容
    **保持原样**——即可能仍含明文敏感值。历史实现仅 `print("[警告] ...")`
    到 stderr，流程继续、产物照样写出、退出码 0，清单无降级项，
    使用者据此判定"已脱敏"并对外发送——这是典型的静默漏脱敏。

    现统一登记为 critical 级降级事件 → 进入 manifest.degradations、
    批量报告「降级产物清单」，并使退出码非 0（须人工复核）。
    """
    ctx = run_context.current()
    ctx.add_part_failure(part, error)
    degradation.record(
        "part_failure", degradation.LEVEL_CRITICAL,
        detail=str(part)[:80],
        note=f"部件处理失败，该部件内容未脱敏，须人工复核: {str(error)[:150]}",
    )
    print(f"  [部件失败] {part}: {error}", file=sys.stderr)


def _safe_process_part(part: str, fn) -> None:
    """执行单个部件的脱敏，异常时登记部件级失败（不中断整篇处理）。

    【Issue #86】历史实现里部件级异常要么 `print` 警告后静默跳过
    （页眉/批注/docProps/文本框），要么直接抛出中断整篇——
    前者是静默漏脱敏，后者虽安全但无法定位是哪一部件出错。
    现统一：捕获异常 → 登记 critical 降级 → 继续处理其它部件，
    退出码与 manifest 如实反映"该部件未脱敏"。
    """
    try:
        fn()
    except Exception as e:
        _mark_part_failure(part, e)


def _header_footer_image_names(tmp_dir: Path) -> set:
    """
    R6（2026-09-06）：收集被页眉/页脚 .rels 引用的图片文件名。
    页眉/页脚图片（银行 Logo/艺术字）一律确定性遮盖，不走"无命中→保留"分支。
    """
    names = set()
    rels_dir = tmp_dir / "word" / "_rels"
    if not rels_dir.exists():
        return names
    image_exts = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tiff", ".tif", ".webp", ".emf")
    rels_files = list(rels_dir.glob("header*.xml.rels")) + list(rels_dir.glob("footer*.xml.rels"))
    for rels in rels_files:
        try:
            content = rels.read_text("utf-8", errors="replace")
        except Exception as e:
            _mark_manual_check(rels.name, f"页眉/页脚关系文件读取失败: {e}")
            continue
        for target in re.findall(r'Target="([^"]+)"', content):
            base = target.split("/")[-1]
            if base.lower().endswith(image_exts):
                names.add(base)
    return names


# ---------------------------------------------------------------------------
# EMF/WMF 矢量图内嵌文字字节级等长脱敏
# R-⑳（v1.3.9）+ E4 跨记录配对（图标内文本漏脱）+ E5 紧凑日期串占位
# 响应 Issue #15-C1 / Issue G，赵辉
# ---------------------------------------------------------------------------

# 紧凑日期时间串正则（E5）
# 匹配整段连续的 YYYYMMDD / YYYYMMDDHHmm / YYYYMMDDHHmmss
# 刻意排除含斜杠/连字符的日期（项目信息）和孤立年份
_EMF_WMF_COMPACT_DT_RE = re.compile(
    r"^(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
    r"(?:(?:[01]\d|2[0-3])[0-5]\d(?:[0-5]\d)?)?$"
)


def _mask_compact_datetime(text: str) -> str:
    """
    E5（_mask_compact_datetime）：将 WMF/EMF 内紧凑日期时间串等长替换为占位符。
    必须在年份规则之前执行——否则 `20250120` 被切为 `YYYY0120`。

    规则（仅覆盖文本记录区间，已由 _wmf_text_spans / _emf_text_spans 限定）：
      8  位 YYYYMMDD   → YYYYMMDD（占 8 符）
      12 位 YYYYMMDDHHmm → YYYYMMDDHHmm
      14 位 YYYYMMDDHHmmss → YYYYMMDDHHmmss

    刻意不处理：斜杠日期 `2025/10/17`、孤立年份 `2025`。
    """
    result = []
    i = 0
    while i < len(text):
        # 从当前位置尝试最长匹配
        remaining = text[i:]
        for end in range(len(remaining), 0, -1):
            if _EMF_WMF_COMPACT_DT_RE.match(remaining[:end]):
                n = len(remaining[:end])
                if n == 8:
                    result.append("YYYYMMDD")
                elif n == 12:
                    result.append("YYYYMMDDHHmm")
                elif n == 14:
                    result.append("YYYYMMDDHHmmss")
                # else: shouldn't happen given regex anchors
                i += end
                break
        else:
            # 无匹配，单字符透传
            result.append(text[i])
            i += 1
    return "".join(result)


def _wmf_text_spans(buf: bytes):
    """
    E4（_wmf_text_spans）：解析 WMF 二进制，返回文本记录载荷区间列表。

    WMF record: [rdType=WORD 2B][rdSize=WORD 2B][data...]

    rdSize 以"字"计（1 word = 2 bytes），总字节数 = rdSize * 2。

    支持两种文本记录：
      - META_TEXTOUT     (0x0521)：字符串紧跟记录头，无长度前缀
      - META_EXTTEXTOUT  (0x0A32)：若有 ETO_CLIPPED(0x0004) 或 ETO_OPAQUE(0x0002)，
                                    记录头后有 8 字节 rclBounds（跳 4 words = 8 bytes）

    返回: list[tuple(offset_bytes, length_bytes, str)]
    第一步尝试 GBK 解码（WMF 中文编码），失败则跳过该记录。
    """
    import struct

    spans = []
    off = 0

    # placeable WMF 头：22 字节；若检测到 AKZ magic 则跳过
    if len(buf) >= 22:
        key = struct.unpack_from("<I", buf, 0)[0]
        if key == 0x9AC6CDDB:
            off = 22

    while off + 4 <= len(buf):
        rec_type, rec_size_words = struct.unpack_from("<HH", buf, off)
        rec_size_bytes = rec_size_words * 2
        if rec_size_words < 3 or off + rec_size_bytes > len(buf):
            break
        if rec_type == 0x0000:  # META_EOF
            break

        if rec_type == 0x0521:  # META_TEXTOUT
            text_off = off + 4          # 2B rdType + 2B rdSize
            # rdSize = 2 + ceil(n/2)，n 为文本字节数（含 null 终止符）；
            # rdSize 含 rdType+rdSize 自身（2 words）
            n_text_bytes = rec_size_bytes - 4
            text_end_soft = text_off
            while text_end_soft < off + rec_size_bytes and buf[text_end_soft] != 0:
                text_end_soft += 1
            text_bytes = buf[text_off:text_end_soft]
            try:
                s = text_bytes.decode("gbk", errors="strict")
                if s:
                    spans.append((text_off, len(text_bytes), s))
            except (UnicodeDecodeError, ValueError):
                pass

        elif rec_type == 0x0A32:  # META_EXTTEXTOUT
            # rclBounds 跳项：若 Options & 0x0006 != 0 则 rclBounds 存在（8 bytes）
            opts_off = off + 4 + 8      # after rdType+rdSize(4) + nXStart+nYStart(8)
            if opts_off + 2 <= off + rec_size_bytes:
                fu_opts = struct.unpack_from("<H", buf, opts_off)[0]
                skip = 8 if (fu_opts & 0x0006) else 0
            else:
                skip = 0
            text_off = opts_off + 2 + skip   # after fuOptions(2) + optional rclBounds(8)
            # WMF EXTTEXTOUT: 2-byte length prefix (WORD cb)
            if text_off + 2 > off + rec_size_bytes:
                off += rec_size_bytes
                continue
            cb_chars = struct.unpack_from("<H", buf, text_off)[0]
            str_off = text_off + 2
            str_end = str_off + cb_chars
            if str_end > off + rec_size_bytes:
                str_end = off + rec_size_bytes
            text_bytes = buf[str_off:str_end]
            try:
                s = text_bytes.decode("gbk", errors="strict")
                if s:
                    spans.append((str_off, str_end - str_off, s))
            except (UnicodeDecodeError, ValueError):
                pass

        off += rec_size_bytes

    return spans


def _emf_text_spans(buf: bytes):
    """
    E4（_emf_text_spans）：解析 EMF 二进制，返回文本记录载荷区间列表。

    EMF record: [iType=DWORD 4B][nSize=DWORD 4B][data...]

    支持四种文本记录（iType）：
      EMR_EXTTEXTOUTA   (83): ANSI 编码
      EMR_EXTTEXTOUTW   (84): UTF-16LE 编码
      EMR_POLYTEXTOUTA  (96): ANSI 编码
      EMR_POLYTEXTOUTW  (97): UTF-16LE 编码

    emrtext 结构（各记录共用）：
      [rclBounds: 16B][cbText: 4B][offString: 4B][fuOptions: 4B] + extra + string

    offString 相对记录头，cbText 以字符计（UTF-16LE 时 2 字节/字符）。

    编码判定：先尝试 UTF-16LE，失败则用 ANSI/GBK。

    返回: list[tuple(offset_bytes, length_bytes, str)]
    """
    import struct

    spans = []

    # EMF 头：固定 80 字节（EMFPLUS_RECORD_HEADER 前 4+4）
    header_size = 80
    if len(buf) < header_size + 8:
        return spans
    off = header_size

    while off + 8 <= len(buf):
        rec_type, rec_size = struct.unpack_from("<II", buf, off)
        if rec_size < 8 or off + rec_size > len(buf):
            break
        if rec_type == 0x0000000E:  # EMR_EOF
            break

        # emrtext base starts at off+8
        off_text = off + 8
        # rclBounds = 16B, cbText = 4B, offString = 4B, fuOptions = 4B = 28 bytes
        if off_text + 28 > off + rec_size:
            off += rec_size
            continue
        cb_text, off_string = struct.unpack_from("<II", buf, off_text + 16)

        # offString 相对记录头
        str_off = off + off_string
        str_len = cb_text * 2          # UTF-16LE: 2 bytes per char

        if str_off < off_text or str_off + str_len > off + rec_size:
            off += rec_size
            continue
        # EMF 规范：offString 相对记录头（含 type+size = 8 字节）
        str_off_abs = off + 8 + off_string

        if str_off_abs < off_text or str_off_abs + str_len > off + rec_size:
            off += rec_size
            continue

        text_bytes = buf[str_off_abs:str_off_abs + str_len]

        # Unicode 变体（0x53/0x60）：EMR_EXTTEXTOUTW / EMR_POLYTEXTOUTW → UTF-16LE
        # ANSI 变体（0x54/0x61）：EMR_EXTTEXTOUTA / EMR_POLYTEXTOUTA → GBK
        # 注意：ANSI bytes 对 UTF-16LE 不抛异常（有效但错误），不能 try/except fallback
        if rec_type in (0x00000053, 0x00000060):          # W → UTF-16LE
            try:
                s = text_bytes.decode("utf-16-le", errors="strict")
                if s:
                    spans.append((str_off_abs, str_len, s))
            except (UnicodeDecodeError, ValueError):
                pass
        elif rec_type in (0x00000054, 0x00000061):        # A → GBK
            try:
                s = text_bytes.decode("gbk", errors="strict")
                if s:
                    spans.append((str_off_abs, str_len, s))
            except (UnicodeDecodeError, ValueError):
                pass

        off += rec_size

    return spans


def _redact_record_split_words(spans, is_utf16le: bool):
    """
    E4（_redact_record_split_words）：跨记录片段配对——解决 WMF/EMF 把同一个词
    拆进两条文本记录的漏脱问题。

    现象示例（QRCB 图标 WMF）：
      记录1 → "QRCB_秦"（末尾 "秦" 是人名首字）
      记录2 → "领工程..."（"领" 是人名尾字，与记录1末尾构成 "秦领"）

    策略：按原始字节序拼接全量文本（保留 span 边界），对含中文的 span 做：
      1. 跨 span 配对（上一 span 末 1~2 字符 + 当前 span 首 1~2 字符），
         检查拼接后是否为敏感词，若是则对两段各自等长打码；
      2. span 内部全词匹配打码（GBK/UTF-16LE 等长替换）。

    参数:
      spans: list[tuple(offset, length_bytes, str_text)]，已按文件顺序排列
      is_utf16le: True → UTF-16LE（EMF），每字符 2 字节；False → GBK（WMF）

    返回: list[tuple(offset, length_bytes, str_text)]，已打码的 span
    """
    if not spans:
        return spans

    # 阶段一：跨 span 配对——用 common_rules 姓名/机构规则检测
    # 导入放在函数内部避免循环依赖
    try:
        import common_rules as cr
    except ImportError:
        try:
            from scripts import common_rules as cr
        except ImportError:
            return spans

    new_spans = []
    for i, (off, nbytes, s) in enumerate(spans):
        if i == 0:
            new_spans.append((off, nbytes, s))
            continue

        prev_off, prev_nbytes, prev_s = new_spans[-1]
        prev_tail = prev_s[-4:] if len(prev_s) >= 4 else prev_s
        curr_head = s[:4] if len(s) >= 4 else s

        # 尝试 1+1、2+2、1+2、2+1 组合
        paired = False
        for tail_n in range(1, min(len(prev_tail), 3) + 1):
            for head_n in range(1, min(len(curr_head), 3) + 1):
                candidate = prev_tail[-tail_n:] + curr_head[:head_n]
                if len(candidate) < 2:
                    continue
                # 用 common_rules 的 apply_redactions 检测是否为敏感词
                # 若返回与输入不同，说明被规则命中
                masked = cr.apply_redactions(candidate)
                if masked != candidate:
                    # 命中！对 prev span 末尾 tail_n 字符打码
                    if is_utf16le:
                        # UTF-16LE：每字符 2 字节，等长替换
                        prev_tail_bytes = tail_n * 2
                        replacement = "X" * (prev_tail_bytes // 2)
                        new_prev = prev_s[:-tail_n] + replacement
                    else:
                        # GBK：变长，但打码到等长字节数
                        # 取 prev_s 末尾 tail_n 个字符的 GBK 字节数，打成等长 'X'
                        prev_tail_str = prev_s[-tail_n:]
                        tail_bytes = len(prev_tail_str.encode("gbk", errors="replace"))
                        replacement = "X" * tail_bytes
                        new_prev = prev_s[:-tail_n] + replacement
                    # 对 curr span 开头 head_n 字符打码
                    if is_utf16le:
                        curr_head_bytes = head_n * 2
                        replacement2 = "X" * (curr_head_bytes // 2)
                        new_curr = replacement2 + s[head_n:]
                    else:
                        curr_head_str = s[:head_n]
                        head_bytes = len(curr_head_str.encode("gbk", errors="replace"))
                        replacement2 = "X" * head_bytes
                        new_curr = replacement2 + s[head_n:]
                    new_spans[-1] = (prev_off, len(new_prev.encode(
                        "utf-16-le" if is_utf16le else "gbk", errors="replace")), new_prev)
                    s = new_curr
                    paired = True
                    break
            if paired:
                break

        if not paired:
            new_spans[-1] = (prev_off, len(prev_s.encode(
                "utf-16-le" if is_utf16le else "gbk", errors="replace")), prev_s)

        new_spans.append((off, nbytes, s))

    # 阶段二：span 内部全词匹配（通用规则）
    final_spans = []
    for off, nbytes, s in new_spans:
        masked = cr.apply_redactions(s)
        if masked != s:
            s = masked
        final_spans.append((off, nbytes, s))

    return final_spans


def _redact_emf_buffer(buf: bytes) -> bytes:
    """
    对 EMF（Enhanced Metafile）二进制缓冲区执行字节级等长脱敏。

    E4（_wmf_text_spans / _emf_text_spans / _redact_record_split_words）：
      - 解析所有文本记录（EMR_EXTTEXTOUTA/W、EMR_POLYTEXTOUTA/W）
      - 对跨记录切分的敏感词做前缀/后缀配对，等长打码
    E5（_mask_compact_datetime）：
      - 在年份规则之前，将紧凑日期串（YYYYMMDD 等）替换为占位符
    中文替换：UTF-16LE 字节级等长 X 替换（0x5800）

    返回等长 bytes。

    【Issue #93】解析失败**不再静默返回原 buf**——静默返回意味着「图片里的
    文字没被处理」与「图片里没有文字」在外部完全不可区分（fail-open）。
    现改为抛 MetafileParseError，由调用方登记人工检查 + 降级事件。
    """
    import struct

    try:
        # 步骤1：提取文本记录 span（UTF-16LE）
        spans = _emf_text_spans(buf)
        if not spans:
            return buf

        # 步骤2：跨记录配对 + 内部规则打码（E4）
        spans = _redact_record_split_words(spans, is_utf16le=True)

        # 步骤3：紧凑日期时间串等长占位（E5，必须在年份规则之后）
        # 注意：E5 在跨记录配对后执行，这样完整文本才可匹配
        spans = [(off, nbytes, _mask_compact_datetime(s)) for off, nbytes, s in spans]

        # 步骤4：写回字节数组
        result = bytearray(buf)
        for off, nbytes, s in spans:
            if s.encode("utf-16-le", errors="replace") != buf[off:off + nbytes]:
                # 逐字符写回（等长替换：中文 2 字节 ASCII 1 字节）
                # UTF-16LE：'X' = 0x0058 (L, then 0x00 as second byte)
                encoded = s.encode("utf-16-le", errors="replace")
                for i in range(min(len(encoded), nbytes)):
                    result[off + i] = encoded[i]

        return bytes(result)

    except Exception as exc:  # aikit-bare-except: 预期=任意解析异常 兜底=转抛 MetafileParseError 由调用方登记降级 降级=是
        # 【Issue #93】不再静默返回原缓冲区（fail-open）
        raise MetafileParseError(f"EMF 解析失败: {exc}") from exc


def _redact_wmf_buffer(buf: bytes) -> bytes:
    """
    对 WMF（Windows Metafile）二进制缓冲区执行字节级等长脱敏。

    E4（_wmf_text_spans / _redact_record_split_words）：
      - 解析所有文本记录（META_TEXTOUT、META_EXTTEXTOUT）
      - 对跨记录切分的敏感词做前缀/后缀配对，等长打码
    E5（_mask_compact_datetime）：
      - 紧凑日期串（YYYYMMDD 等）替换为占位符（在年份规则之前）
    中文替换：GBK 字节级等长 X 替换（双字节高bit置1 → 0x58 0x00）

    编码判定：先按 WMF 解析（GBK），失败则按 EMF 解析（UTF-16LE）。
    这处理了"扩展名为 .emf 但实际是 WMF"的情况（农芯 image19.emf）。

    返回等长 bytes。

    【Issue #93】解析失败**不再静默返回原 buf**（同上，fail-open 治理）。
    """
    import struct

    try:
        # 步骤1：尝试 WMF 解析（GBK）
        spans = _wmf_text_spans(buf)

        if not spans:
            # 步骤1b：WMF 解析无文本记录，尝试 EMF 解析
            spans = _emf_text_spans(buf)
            if not spans:
                return buf
            is_utf16le = True
        else:
            is_utf16le = False

        # 步骤2：跨记录配对 + 内部规则打码（E4）
        spans = _redact_record_split_words(spans, is_utf16le=is_utf16le)

        # 步骤3：紧凑日期时间串等长占位（E5）
        spans = [(off, nbytes, _mask_compact_datetime(s)) for off, nbytes, s in spans]

        # 步骤4：写回字节数组
        result = bytearray(buf)
        for off, nbytes, s in spans:
            if is_utf16le:
                encoded = s.encode("utf-16-le", errors="replace")
            else:
                encoded = s.encode("gbk", errors="replace")
            # 等长替换：若新编码与原字节数相同，直接写入
            if len(encoded) == nbytes:
                for i in range(nbytes):
                    result[off + i] = encoded[i]
            else:
                # 编码长度变化（罕见，如纯 ASCII → 变短），逐字节写入
                # GBK/UTF-16LE：中文变短（2字节→1字节），仅在边界安全时写入
                for i in range(min(len(encoded), nbytes)):
                    result[off + i] = encoded[i]

        return bytes(result)

    except Exception as exc:  # aikit-bare-except: 预期=任意解析异常 兜底=转抛 MetafileParseError 由调用方登记降级 降级=是
        # 【Issue #93】不再静默返回原缓冲区（fail-open）
        raise MetafileParseError(f"WMF 解析失败: {exc}") from exc


def _redact_bank_logos(media_dir: Path, force_names: set = None) -> None:
    """
    将银行 Logo 图片替换为纯黑图。

    检测策略：
      0. R6：被页眉/页脚 .rels 引用的图片 → 确定性遮盖（force_names）
      1. 文件名含银行相关关键词（精确匹配）
      2. 小面积图片（宽 x 高 <= 60000 px，且宽>高，典型logo比例）
         用于检测页眉/页脚中的银行标识图片
    """
    from PIL import Image
    import tempfile, os

    keywords = ["bank", "logo", "银行", "brand"]
    force_names = force_names or set()
    for img_file in media_dir.iterdir():
        redact = False
        reason = ""

        # 策略0：页眉/页脚引用（确定性路径）
        if img_file.name in force_names:
            redact = True
            reason = "页眉/页脚引用图片（确定性遮盖）"

        # 策略1：文件名含银行相关关键词
        if not redact and any(k in img_file.name.lower() for k in keywords):
            redact = True
            reason = "文件名含关键词"

        # 策略2：小面积横向图片（典型logo特征：宽>高，面积适中）
        if not redact:
            try:
                with Image.open(img_file) as img:
                    w, h = img.size
                    area = w * h
                    # logo典型：宽高比大(>2:1)，面积适中(1万~10万px)
                    # image3.jpeg: 362x33=11946px, ratio~11:1 → logo
                    if 5000 <= area <= 100000 and w > h * 2:
                        redact = True
                        reason = f"尺寸{w}x{h}(面积{area})符合logo特征"
            except Exception:  # aikit-bare-except: 预期=图片尺寸读取失败 兜底=跳过该图特征判定 降级=否
                pass

        if redact:
            try:
                with Image.open(img_file) as img:
                    w, h = img.size
                    # 创建纯黑图，保留原始尺寸
                    black = Image.new("RGB", (w, h), (0, 0, 0))
                    # 先写到临时文件，再覆盖原文件（避免文件句柄冲突）
                    tmp = tempfile.NamedTemporaryFile(suffix=img_file.suffix, delete=False)
                    tmp.close()
                    black.save(tmp.name, format=img.format or "PNG")
                    # R-⑫（v1.3.6，响应 Issue #12）：shutil.move 替代 os.replace——
                    # os.replace 跨文件系统必败（Windows WinError 17 / POSIX EXDEV）
                    shutil.move(tmp.name, str(img_file))
                    print(f"  [银行Logo遮盖] {img_file.name}（{reason}）→ 纯黑图")
            except Exception as e:
                # R7：失败不再静默——EMF 等无法解析的格式显式标记人工检查
                _mark_manual_check(img_file.name, f"遮盖失败（{reason}）: {e}")
        elif img_file.suffix.lower() == ".emf":
            # E4（编码判定）：先按 WMF 解析，失败再按 EMF 解析。
            # 实测有".emf"扩展名的文件实际是 WMF（农芯 image19.emf）。
            try:
                orig_bytes = img_file.read_bytes()
                # 先尝试 WMF 解析（含 GBK）
                redacted = _redact_wmf_buffer(orig_bytes)
                if redacted == orig_bytes:
                    # WMF 无命中，再尝试 EMF 原生解析
                    redacted = _redact_emf_buffer(orig_bytes)
                if redacted != orig_bytes:
                    tmp = tempfile.NamedTemporaryFile(suffix=".emf", delete=False)
                    tmp.close()
                    Path(tmp.name).write_bytes(redacted)
                    shutil.move(tmp.name, str(img_file))
                    print(f"  [EMF脱敏] {img_file.name} → 内嵌文字已打码")
                else:
                    _mark_manual_check(img_file.name, "EMF解析后无变化（可能无内嵌文字或格式不支持）")
            except MetafileParseError as e:
                # 【Issue #93】矢量图解析失败 → 显式降级登记（不再静默放行）
                degradation.record(
                    "metafile_parse", degradation.LEVEL_WARN,
                    detail=img_file.name[:80],
                    note=f"矢量图内嵌文字未脱敏（解析失败），须人工复核: {str(e)[:150]}",
                )
                _mark_manual_check(
                    img_file.name,
                    f"矢量图解析失败（内嵌文字未脱敏，须人工复核）: {e}",
                )
            except Exception as e:
                _mark_manual_check(img_file.name, f"EMF处理失败: {e}")
        elif img_file.suffix.lower() == ".wmf":
            # R-⑳（v1.3.9，响应 Issue #15-C1，赵辉）：
            # WMF 矢量图内嵌文字字节级等长脱敏（GBK）
            try:
                orig_bytes = img_file.read_bytes()
                redacted = _redact_wmf_buffer(orig_bytes)
                if redacted != orig_bytes:
                    tmp = tempfile.NamedTemporaryFile(suffix=".wmf", delete=False)
                    tmp.close()
                    Path(tmp.name).write_bytes(redacted)
                    shutil.move(tmp.name, str(img_file))
                    print(f"  [WMF脱敏] {img_file.name} → 内嵌文字已打码")
                else:
                    _mark_manual_check(img_file.name, "WMF解析后无变化（可能无内嵌文字或格式不支持）")
            except MetafileParseError as e:
                # 【Issue #93】矢量图解析失败 → 显式降级登记（不再静默放行）
                degradation.record(
                    "metafile_parse", degradation.LEVEL_WARN,
                    detail=img_file.name[:80],
                    note=f"矢量图内嵌文字未脱敏（解析失败），须人工复核: {str(e)[:150]}",
                )
                _mark_manual_check(
                    img_file.name,
                    f"矢量图解析失败（内嵌文字未脱敏，须人工复核）: {e}",
                )
            except Exception as e:
                _mark_manual_check(img_file.name, f"WMF处理失败: {e}")


# ---------------------------------------------------------------------------
# 表头驱动列脱敏（R-㉘，v1.3.9，响应 Issue #15-C9，赵辉）
#
# N-C 层（Issue #50 §4.6）：Word 表格接入补齐
#
# 【改造前的问题】
#   1. 表头词表仅 14 词，**不含「姓名」「成员」「组员」「联系人」「参会人」**
#      → Word 表格的「姓名」列根本不触发列级脱敏，只能靠规则A 在正文里
#        逐字乱抓——这使 Word 成为规则A 误伤的主要放大器。
#   2. 逐 `<w:t>` 节点调用 apply_redactions → **跨 run 拆分的姓名漏脱**
#      （实测「樊霖」被拆成「樊」+「霖」两个 run，节点级处理看不到完整姓名，
#       导致脱敏失败）。
#
# 【改造后】
#   1. 表头词表统一走 N-C 的 T1 共用函数 `detect_name_columns()`：
#      **表头角色词 + 值列形态一致性**双重判定（§4.2）。
#   2. 姓名列的单元格按**整格文本**脱敏，再用 `redistribute_paragraph`
#      把差异精确回写到各 run 节点 → 跨 run 姓名不再漏脱。
# ---------------------------------------------------------------------------

# 保留旧表头词表（兼容既有行为与外部引用）；新增词由 N-C 锚点词表提供
_TABLE_HEADER_COL_KEYWORDS = (
    "变更人", "修改人", "审核人", "复核人", "修订人", "编写人", "编制人",
    "审批人", "批准人", "登记人", "操作人", "经办人", "责任人", "负责人",
)


def _mask_confirmed_name_cell(text: str) -> str:
    """在**已确认是姓名列/姓名格**的上下文里做姓名遮盖。

    三级兜底（2026-12-24 实测背景）：
      1. 全局规则 `apply_redactions`；
      2. `redact_name_cell(relaxed=True)` —— 放宽字频闸门；
      3. 仍然不动时（如「柯建伟」「商毅」被 name evidence 闸门拦下），
         只要 `is_name_shaped` 成立就按形态强制遮盖。
    列头/标签已声明"这里是人名"，上下文本身就是证据，不必再过字频闸门。
    """
    from common_rules import apply_redactions
    from name_region_detector import redact_name_cell, is_name_shaped
    import re as _re

    out = apply_redactions(text)
    # 全局规则可能只遮了括号内名单、漏掉主格名（「许浩（王艳丽、黄司政）」→
    # 「许浩（XXX、XXX）」）。因此不因「已有改动」就提前返回，继续往下兜底。
    out2 = redact_name_cell(out, relaxed=True)
    if out2 != out:
        out = out2
    changed = out != text
    parts = _re.split(r"([、，,；;（）()/\s]+)", out)
    for i, part in enumerate(parts):
        if i % 2 == 1:
            continue
        token = part.strip()
        if token and is_name_shaped(token):
            parts[i] = part.replace(token, "XXX")
            changed = True
    return "".join(parts) if changed else text


def _process_table_form_names(doc_xml: Path, counts: dict) -> None:
    """「标签+值」型表格里的姓名脱敏（表单式表格）。

    【为什么需要它】2026-12-23 实测：会议纪要这类表格不是「列式」表，
    而是「标签格 + 值格」的表单布局，例如一行里依次是：

        主持人 | 舒萍 | 记录人 | 杨平 | ...

    列式检测（`_process_table_columns`）看表头词，永远判不出姓名列；
    而全局规则只认「锚词 + 中文冒号」，`主持人 舒萍` 中间没有冒号 → 全漏。
    实测「差异分析启动会」漏 5 处（舒萍、杨平×3、韩慧丽），本条通道即为此而设。

    规则：某格文本命中人角色标签（`is_person_header` 或锚点词）时，
    对其**右侧相邻格**做姓名脱敏（支持顿号/逗号/空格分隔的名单）。
    """
    if not doc_xml or not doc_xml.exists():
        return
    try:
        from lxml import etree as ET
        tree = ET.parse(str(doc_xml))
        root = tree.getroot()
        W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

        from name_region_detector import is_person_header, is_name_shaped
        from common_rules import redistribute_paragraph

        # 角色标签里还有一批「非人角色但常用于表单」的词，一并纳入
        _FORM_LABELS = {
            "主持人", "记录人", "参会人", "参加人", "与会人员", "参会人员",
            "姓名", "成员", "组员", "联系人", "接口人", "负责人", "经办人",
            "审核人", "复核人", "编制人", "拟稿人", "批准人", "签字人",
        }

        def _cell_text(cell) -> str:
            return "".join(t.text or "" for t in cell.iter(f"{W}t"))

        def _is_label(txt: str) -> bool:
            t = txt.strip().rstrip("：:")
            if not t or len(t) > 8:
                return False
            if t in _FORM_LABELS:
                return True
            try:
                return bool(is_person_header(t))
            except Exception:  # noqa: BLE001
                return False

        def _split_tokens(txt: str):
            """按常见分隔符切名单，保留分隔符以便原样回填。"""
            import re as _re
            return _re.split(r"([、，,；;/\s]+)", txt)

        modified = False
        for tbl in root.iter(f"{W}tbl"):
            for row in tbl.iter(f"{W}tr"):
                cells = list(row.iter(f"{W}tc"))
                for idx, cell in enumerate(cells):
                    if not _is_label(_cell_text(cell)):
                        continue
                    # 右侧相邻格是值格
                    if idx + 1 >= len(cells):
                        continue
                    val_cell = cells[idx + 1]
                    if _is_label(_cell_text(val_cell)):
                        continue  # 连续标签（合并表头），跳过
                    t_nodes = list(val_cell.iter(f"{W}t"))
                    if not t_nodes:
                        continue
                    node_texts = [t.text or "" for t in t_nodes]
                    combined = "".join(node_texts)
                    if not combined.strip():
                        continue
                    parts = _split_tokens(combined)
                    changed = False
                    for pi, part in enumerate(parts):
                        token = part.strip()
                        if not token or pi % 2 == 1:  # 奇数位是分隔符
                            continue
                        if not is_name_shaped(token):
                            continue
                        masked = _mask_confirmed_name_cell(token)
                        if masked and masked != token:
                            parts[pi] = part.replace(token, masked)
                            changed = True
                    if not changed:
                        continue
                    new_combined = "".join(parts)
                    new_texts = redistribute_paragraph(node_texts, new_combined)
                    # noqa 理由：requires_python >=3.9，zip(strict=) 3.10 才支持
                    for t_elem, old, new in zip(  # noqa: B905
                            t_nodes, node_texts, new_texts):
                        if old != new:
                            t_elem.text = new
                            modified = True
                            counts["表格表单姓名"] = counts.get("表格表单姓名", 0) + 1

        if modified:
            tree.write(str(doc_xml), encoding="UTF-8", xml_declaration=True)
    except Exception as e:  # noqa: BLE001
        print(f"  [警告] 表单式表格姓名脱敏失败: {e}", file=sys.stderr)


def _process_table_columns(doc_xml: Path, counts: dict) -> None:
    """
    遍历 document.xml 中的所有表格，对判定为「姓名列」的列执行姓名脱敏。

    N-C 改造（Issue #50 §4.6）：
      - 姓名列判定改用 T1 共用函数 `detect_name_columns()`
        （表头角色词 + 值列形态一致性），表头词表统一到 N-C 锚点词表，
        补齐「姓名/成员/组员/联系人/参会人」等词；
      - 单元格按整格文本脱敏，跨 run 姓名不再漏脱；
      - 回写用 `redistribute_paragraph` 做差异级精确分配，未变更 run 原样保留。

    策略：遍历 <w:tbl>，收集表头行（<w:tr> 首行）的各单元格文本；
    含关键词的列，对该列所有单元格执行姓名规则替换。跳过纯数字表头（如"序号"）。
    """
    if not doc_xml or not doc_xml.exists():
        return
    try:
        from lxml import etree as ET
        tree = ET.parse(str(doc_xml))
        root = tree.getroot()
        W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

        from name_region_detector import detect_name_columns

        modified = False
        for tbl in root.iter(f"{W}tbl"):
            rows = list(tbl.iter(f"{W}tr"))
            if not rows:
                continue
            # 收集表头行（取前2行作为候选表头行）
            # N-C（§4.6）：表头可能跨多行 → 逐行**聚合**而非覆盖，
            # 否则第 2 行（实为首个数据行）会覆盖真表头，导致列判定失效
            header_rows = rows[:2]
            header_cols = []  # List of (col_idx, header_text)
            for row in header_rows:
                cells = list(row.iter(f"{W}tc"))
                for ci, cell in enumerate(cells):
                    cell_text = "".join(
                        t.text or "" for t in cell.iter(f"{W}t")
                    ).strip()
                    # 跳过纯数字表头（"序号"/"金额"等）
                    if cell_text and not cell_text.isdigit():
                        header_cols.append((ci, cell_text))

            # N-C T1：表头角色词 + 值列形态一致性 → 姓名列
            # （旧逻辑仅按表头词匹配，且词表缺「姓名」类词）
            #
            # 【表头行数自适应】Word 表格的表头可能是 1 行也可能是 2 行，
            # 固定取前 2 行会把首个数据行误当表头（实测「樊霖」行被吞，
            # 导致该行未被脱敏）。故按 1→2 顺序尝试，取**首个能判定出
            # 姓名列**的表头行数。
            redact_cols: set = set()
            header_count = 2
            for hcount in (1, 2):
                if hcount > len(rows):
                    break
                cand_header_cols = []
                for row in rows[:hcount]:
                    for ci, cell in enumerate(row.iter(f"{W}tc")):
                        cell_text = "".join(
                            t.text or "" for t in cell.iter(f"{W}t")
                        ).strip()
                        if cell_text and not cell_text.isdigit():
                            cand_header_cols.append((ci, cell_text))
                if not cand_header_cols:
                    continue
                max_cols = max((ci for ci, _ in cand_header_cols), default=-1) + 1
                header_texts = [""] * max_cols
                for ci, htext in cand_header_cols:
                    # 聚合多行表头（用换行分隔，供 T1 逐行匹配）
                    if header_texts[ci]:
                        header_texts[ci] = header_texts[ci] + "\n" + htext
                    else:
                        header_texts[ci] = htext
                data_rows = []
                for row in rows[hcount:]:
                    cells = list(row.iter(f"{W}tc"))
                    data_rows.append([
                        "".join(t.text or "" for t in cell.iter(f"{W}t")).strip()
                        for cell in cells
                    ])
                cand_cols = set(detect_name_columns(header_texts, data_rows))
                # 兼容旧行为：旧表头词表命中的列也纳入
                for ci, htext in cand_header_cols:
                    for kw in _TABLE_HEADER_COL_KEYWORDS:
                        if kw in htext:
                            cand_cols.add(ci)
                            break
                if cand_cols:
                    redact_cols = cand_cols
                    header_count = hcount
                    break
                if hcount == 1:
                    header_count = 2  # 1 行表头未判定出姓名列，保留 2 行表头语义

            # 【2026-12-24 补强】行内表头扫描：Word 表格常把一个表里塞进多个段落，
            # 表头不在第 1 行而在中间（如「决议事项」表头在 r13，前 13 行是基本信息）。
            # 只取前 2 行做表头必然漏判。这里自上而下滚动维护"当前生效的姓名列"。
            from name_region_detector import is_person_header as _is_person_header

            def _cell_plain(cell) -> str:
                return "".join(t.text or "" for t in cell.iter(f"{W}t")).strip()

            active_cols: set = set()
            for _ri, row in enumerate(rows):
                cells = list(row.iter(f"{W}tc"))
                row_headers = {}
                for ci, cell in enumerate(cells):
                    txt = _cell_plain(cell)
                    if not txt or txt.isdigit() or len(txt) > 8:
                        continue
                    bare = txt.rstrip("：:").split("\n")[0]
                    hit = bare in _TABLE_HEADER_COL_KEYWORDS
                    if not hit:
                        try:
                            hit = bool(_is_person_header(bare))
                        except Exception:  # noqa: BLE001
                            hit = False
                    if hit:
                        row_headers[ci] = bare
                if row_headers:
                    # 表头行本身不动，其声明的列对其后所有行生效
                    active_cols |= set(row_headers)
                    continue
                if not active_cols:
                    continue
                for ci in active_cols:
                    if ci >= len(cells):
                        continue
                    t_nodes = list(cells[ci].iter(f"{W}t"))
                    if not t_nodes:
                        continue
                    node_texts = [t.text or "" for t in t_nodes]
                    combined = "".join(node_texts)
                    if not combined.strip():
                        continue
                    from common_rules import redistribute_paragraph as _rd
                    from name_region_detector import is_name_shaped as _shaped
                    if not _shaped(combined.strip()):
                        continue
                    new_combined = _mask_confirmed_name_cell(combined)
                    if new_combined == combined:
                        continue
                    new_texts = _rd(node_texts, new_combined)
                    for t_elem, old, nw in zip(  # noqa: B905
                            t_nodes, node_texts, new_texts):
                        if old != nw:
                            t_elem.text = nw
                            modified = True
                            counts["表头列脱敏"] = counts.get("表头列脱敏", 0) + 1

            if not redact_cols:
                continue

            # 对非表头行（含数据行）的指定列执行姓名脱敏
            for row in rows[header_count:]:  # 跳过表头行
                cells = list(row.iter(f"{W}tc"))
                for ci in redact_cols:
                    if ci >= len(cells):
                        continue
                    cell = cells[ci]
                    # N-C：整格文本脱敏 → 差异回写各 run
                    t_nodes = list(cell.iter(f"{W}t"))
                    if not t_nodes:
                        continue
                    node_texts = [t.text or "" for t in t_nodes]
                    combined = "".join(node_texts)
                    if not combined.strip():
                        continue
                    from common_rules import redistribute_paragraph
                    new_combined = _mask_confirmed_name_cell(combined)
                    if new_combined == combined:
                        continue
                    new_texts = redistribute_paragraph(node_texts, new_combined)
                    # noqa 理由：requires_python >=3.9，zip(strict=) 3.10 才支持
                    for t_elem, old, new in zip(  # noqa: B905
                            t_nodes, node_texts, new_texts):
                        if old != new:
                            t_elem.text = new
                            modified = True
                            counts["表头列脱敏"] = counts.get("表头列脱敏", 0) + 1

        if modified:
            tree.write(str(doc_xml), encoding="UTF-8", xml_declaration=True)
    except Exception:
        pass  # 表格解析失败不影响主流程



# ---------------------------------------------------------------------------
# OLE 嵌入附件递归脱敏（R-㉑，v1.3.9，响应 Issue #15-C2，赵辉）
# ---------------------------------------------------------------------------

def _process_embeddings(tmp_dir: Path, detector, counts: dict) -> None:
    """
    遍历 word/embeddings/ 目录，对每个 oleObject*.bin 执行递归脱敏。

    策略：olefile 解析 OLE 结构，定位 package 流（CLSID = 0x...
    0000FFEE-0000-0010-8000-00AA00311B0B），读取实际内容；
    按内容 MIME type 或 magic bytes 路由到对应引擎递归处理。
    legacy 二进制 .xls（非 ZIP package）明确声明不处理并标记人工检查。
    """
    emb_dir = tmp_dir / "word" / "embeddings"
    if not emb_dir.exists():
        return

    try:
        import olefile
    except ImportError:
        print("  [嵌入附件] olefile 未安装，无法处理嵌入附件（pip install olefile）", file=sys.stderr)
        for f in emb_dir.iterdir():
            if f.suffix in (".bin", ".ole"):
                _mark_manual_check(f.name, "olefile 未安装，无法自动处理")
        return

    # 已知 OLE 内容类型 magic
    _MAGIC_DOCX = b"PK\x03\x04"   # ZIP / OOXML
    _MAGIC_XLSX = b"PK\x03\x04"   # ZIP / OOXML
    _MAGIC_PPTX = b"PK\x03\x04"   # ZIP / OOXML

    for ole_file in sorted(emb_dir.iterdir()):
        if ole_file.suffix.lower() not in (".bin", ".ole"):
            continue
        try:
            if not olefile.OleFileIO(ole_file).exists:
                continue
            with olefile.OleFileIO(ole_file) as ole:
                # 尝试定位 package 流
                try:
                    pkg_stream = ole.openstream("Package")
                    pkg_data = pkg_stream.read()
                except Exception:
                    # 非 package 流（嵌入的是 Office 文档对象如嵌入Excel图表等）
                    _mark_manual_check(ole_file.name, "非Package流嵌入对象，跳过")
                    continue

                # 判断内容类型
                if pkg_data[:4] == _MAGIC_DOCX:
                    # .docx 内容 → 递归调用 redact_docx 引擎（仅 XML 部分）
                    _redact_ole_docx_inplace(ole_file, pkg_data)
                elif pkg_data[:4] == b"PK\x03\x04":
                    # 通 用 ZIP → 尝试 docx/pptx 递归
                    _redact_ole_zip_inplace(ole_file, pkg_data)
                else:
                    # 无法识别格式，标记人工检查
                    _mark_manual_check(ole_file.name, f"嵌入附件格式未知（magic: {pkg_data[:8].hex()}），请人工检查")

        except Exception as e:
            _mark_manual_check(ole_file.name, f"OLE解析失败: {e}")


def _redact_ole_docx_inplace(ole_file: Path, pkg_data: bytes) -> None:
    """对嵌入的 .docx 内容（ZIP bytes）原地执行脱敏后写回"""
    import io
    import zipfile as _zf

    try:
        # 解压 pkg_data 到临时目录
        import tempfile as _tempfile
        _tmp = secure_tmp.mkdtemp_secure("ole_docx_")
        with _zf.ZipFile(io.BytesIO(pkg_data)) as zf:
            # 【Issue #94】嵌套压缩包同样做资源保护体检
            zip_guard.safe_extractall(zf, _tmp, config=zip_guard.current_config())

        # 递归处理 document.xml（复用 redact_docx 的 XML 处理逻辑）
        doc_xml = _tmp / "word" / "document.xml"
        if doc_xml.exists():
            with open(doc_xml, "rb") as f:
                content = f.read().decode("utf-8", errors="ignore")
            # 直接用 common_rules 处理
            from common_rules import apply_redactions
            redacted = apply_redactions(content)
            if redacted != content:
                doc_xml.write_bytes(redacted.encode("utf-8"))
                print(f"  [嵌入附件脱敏] {ole_file.name} → document.xml 已处理")

        # 重新打包为 ZIP 并写回原 ole bin
        out_buf = io.BytesIO()
        with _zf.ZipFile(out_buf, "w", _zf.ZIP_DEFLATED) as zf:
            for fp in sorted(_tmp.rglob("*")):
                # 排除 secure_tmp 属主标记文件（见 _repack_docx 注释）
                if fp.name == secure_tmp.OWNER_FILE_NAME:
                    continue
                if fp.is_file():
                    zf.write(fp, str(fp.relative_to(_tmp)))
        ole_file.write_bytes(out_buf.getvalue())

        secure_tmp.unregister(_tmp)
        shutil.rmtree(_tmp, ignore_errors=True)
    except Exception as e:
        _mark_manual_check(ole_file.name, f"嵌入docx递归脱敏失败: {e}")


def _redact_ole_zip_inplace(ole_file: Path, pkg_data: bytes) -> None:
    """对嵌入的通用 ZIP 内容（.xlsx/.pptx）原地执行脱敏后写回"""
    import io, zipfile, tempfile as _tempfile
    try:
        _tmp = secure_tmp.mkdtemp_secure("ole_zip_")
        with zipfile.ZipFile(io.BytesIO(pkg_data)) as zf:
            # 【Issue #94】嵌套压缩包同样做资源保护体检
            zip_guard.safe_extractall(zf, _tmp, config=zip_guard.current_config())

        changed = False
        # .xlsx → xl/sharedStrings.xml + xl/worksheets/*.xml
        if (_tmp / "xl").exists():
            for xf in _tmp.glob("xl/sharedStrings.xml"):
                txt = xf.read_text(encoding="utf-8", errors="ignore")
                from common_rules import apply_redactions
                red = apply_redactions(txt)
                if red != txt:
                    xf.write_text(red, encoding="utf-8")
                    changed = True
            for xf in _tmp.glob("xl/worksheets/*.xml"):
                txt = xf.read_text(encoding="utf-8", errors="ignore")
                from common_rules import apply_redactions
                red = apply_redactions(txt)
                if red != txt:
                    xf.write_text(red, encoding="utf-8")
                    changed = True
        # .pptx → ppt/slides/*.xml
        elif (_tmp / "ppt").exists():
            for xf in _tmp.glob("ppt/slides/*.xml"):
                txt = xf.read_text(encoding="utf-8", errors="ignore")
                from common_rules import apply_redactions
                red = apply_redactions(txt)
                if red != txt:
                    xf.write_text(red, encoding="utf-8")
                    changed = True

        if changed:
            print(f"  [嵌入附件脱敏] {ole_file.name} → 表格/幻灯片 XML 已处理")

        out_buf = io.BytesIO()
        with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for fp in sorted(_tmp.rglob("*")):
                if fp.is_file():
                    zf.write(fp, str(fp.relative_to(_tmp)))
        ole_file.write_bytes(out_buf.getvalue())
        shutil.rmtree(_tmp, ignore_errors=True)
    except Exception as e:
        _mark_manual_check(ole_file.name, f"嵌入ZIP递归脱敏失败: {e}")


def _repack_docx(tmp_dir: Path, output_path: str) -> None:
    """将解压后的目录重新打包为 .docx

    原子替换（os.replace）失败时降级为「直接复制内容」：某些受限环境
    （只读挂载 / 安全策略拦截 unlink 或跨设备 rename）会拒绝原子替换，
    但内容本身已打包完毕，不应因此丢失整个脱敏产物。
    """
    work_path = output_path + ".tmp"
    try:
        with zipfile.ZipFile(work_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for fp in sorted(tmp_dir.rglob("*")):
                if not fp.is_file():
                    continue
                # 排除 secure_tmp 的属主标记文件——它只是临时目录的内部
                # 簿记（PID + 创建时间），不该混进交付产物，更不该泄露
                # 处理机的 PID。
                if fp.name == secure_tmp.OWNER_FILE_NAME:
                    continue
                arcname = str(fp.relative_to(tmp_dir))
                zf.write(fp, arcname)
    except Exception:
        if Path(work_path).exists():
            try:
                Path(work_path).unlink()
            except Exception:
                pass
        raise
    # 原子替换（避免读到不完整文件）
    try:
        os.replace(work_path, output_path)
    except Exception:
        # 降级：直接复制内容（不依赖删除/重命名原语）
        shutil.copyfile(work_path, output_path)
        try:
            Path(work_path).unlink()
        except Exception:
            pass


def _merge_counts(base: dict, new: dict) -> None:
    for k, v in new.items():
        base[k] = base.get(k, 0) + v


# ---------------------------------------------------------------------------
# .doc 处理（多级备用转换链）
# ---------------------------------------------------------------------------

def _find_converter() -> Optional[str]:
    """查找 LibreOffice 路径。

    R-⑪（v1.3.5，响应 Issue #11）：逻辑上移 common_rules.find_libreoffice()
    供 DOCX/PPTX 通道共用——shutil.which 替代外部 which 命令，
    消除 Windows 原生/Alpine 等环境无 which 时的未捕获 FileNotFoundError，
    并补充常见安装路径兜底与 SOFFICE_PATH 环境变量覆盖。
    """
    return find_libreoffice()


# R-㊸（Issue #33）：.doc 转换备用通道
# ---------------------------------------------------------------------------
# 【缺口】.doc（Word 97-2003 OLE2）脱敏此前**只有一条**通道：LibreOffice。
#   实测问题：
#     ① LibreOffice 未安装 → .doc 全部无法脱敏（#9 已定性为硬失败，但无兜底）
#     ② LibreOffice 已安装但转换失败（DeploymentException / 文档损坏 /
#       profile 占用）→ 直接 raise RuntimeError，该文件彻底无法处理
#   两种情况下，用户只能手工「另存为 .docx」再重跑，批量作业直接中断。
#
# 【方案】三级备用转换链，逐级降级：
#   L1 LibreOffice（保真最好，保留表格/页眉/页脚）——首选
#   L2 textutil（macOS 系统自带，可转 .doc → .docx；保真略逊但可用）
#   L3 antiword（Linux 常见，仅提取纯文本）→ 用 python-docx 重建 .docx
#      （**仅保正文文字**，表格/格式丢失；作为最后兜底）
#   全链失败 → 明确的错误信息 + 强制列入人工检查清单（沿用 #9 的安全口径：
#   严禁以任何形式复制原文件充当输出，防「假脱敏」泄漏路径）。
#
# 【安全约束】L3 重建的 .docx **只含提取到的正文文字**，
#   表格结构与格式信息会丢失。因此降级使用 L3 时必须：
#     ① 在返回值中标记 degraded_level，供上层提示人工复核；
#     ② 在人工检查清单中登记「格式信息丢失，需人工比对」。
# ---------------------------------------------------------------------------

def _convert_doc_via_libreoffice(input_path: str, tmp_dir: Path) -> Optional[Path]:
    """L1：LibreOffice 转换。成功返回 .docx 路径，失败返回 None。"""
    converter = _find_converter()
    if not converter:
        return None
    try:
        result = subprocess.run(
            [
                converter,
                # R-⑪连带加固（v1.3.5）：独立用户 profile——
                # 规避 GUI 实例占用/系统 profile 损坏导致的
                # DeploymentException 偶发转换失败（本机实测复现）
                "-env:UserInstallation=" + (tmp_dir / "lo_profile").as_uri(),
                "--headless",
                "--convert-to", "docx",
                "--outdir", str(tmp_dir),
                str(Path(input_path).resolve()),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"  [降级] LibreOffice 转换异常: {type(exc).__name__}: {exc}")
        return None
    if result.returncode != 0:
        print(f"  [降级] LibreOffice 转换失败(returncode={result.returncode}): "
              f"{(result.stderr or '')[:200]}")
        return None
    converted = next(tmp_dir.glob("*.docx"), None)
    if converted is None:
        print("  [降级] LibreOffice 未产出 .docx 文件")
        return None
    return converted


def _convert_doc_via_textutil(input_path: str, tmp_dir: Path) -> Optional[Path]:
    """L2：macOS 系统自带 textutil 转换 .doc → .docx。

    textutil 属于 macOS 基础系统工具（/usr/bin/textutil），不需额外安装；
    在 Linux/Windows 上不存在，直接跳过。
    """
    textutil = shutil.which("textutil")
    if not textutil:
        return None
    out_dir = tmp_dir / "textutil"
    out_dir.mkdir(exist_ok=True)
    try:
        result = subprocess.run(
            [textutil, "-convert", "docx", "-output",
             str(out_dir / "converted.docx"), str(Path(input_path).resolve())],
            capture_output=True, text=True, timeout=120,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"  [降级] textutil 转换异常: {type(exc).__name__}: {exc}")
        return None
    if result.returncode != 0:
        print(f"  [降级] textutil 转换失败: {(result.stderr or '')[:200]}")
        return None
    converted = out_dir / "converted.docx"
    if not converted.exists() or converted.stat().st_size == 0:
        print("  [降级] textutil 未产出有效 .docx 文件")
        return None
    return converted


def _convert_doc_via_antiword(input_path: str, tmp_dir: Path) -> Optional[Path]:
    """L3：antiword 提取纯文本 → python-docx 重建 .docx（最后兜底）。

    ⚠️ 本级**丢失全部格式与表格结构**，仅保留正文文字。
       调用方必须据此标记 degraded_level 并提示人工复核。
    """
    antiword = shutil.which("antiword")
    if not antiword:
        return None
    try:
        result = subprocess.run(
            [antiword, "-m", "UTF-8.txt", str(Path(input_path).resolve())],
            capture_output=True, timeout=120,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"  [降级] antiword 提取异常: {type(exc).__name__}: {exc}")
        return None
    if result.returncode != 0 or not result.stdout:
        print("  [降级] antiword 提取失败或无内容")
        return None
    try:
        import docx as _docx
    except ImportError:
        print("  [降级] python-docx 不可用，无法重建 .docx")
        return None
    try:
        text = result.stdout.decode("utf-8", errors="replace")
    except Exception:  # pragma: no cover - 防御
        print("  [降级] antiword 输出解码失败")
        return None
    try:
        document = _docx.Document()
        # 按空行切段，保留基本段落结构（段落级文字仍会进入脱敏流程）
        for para in [p.strip() for p in text.split("\n")]:
            if para:
                document.add_paragraph(para)
        out = tmp_dir / "antiword_rebuilt.docx"
        document.save(str(out))
    except Exception as exc:  # pragma: no cover - 防御
        print(f"  [降级] python-docx 重建失败: {type(exc).__name__}: {exc}")
        return None
    return out


def _convert_doc_via_ole_python(input_path: str, tmp_dir: Path) -> Optional[Path]:
    """L2.5：纯 Python 解析 OLE2/FIB 片段表 → 重建 .docx（内网离线兜底）。

    ⚠️ 本级**丢失全部格式与表格结构**，仅保留正文文字，
       调用方必须据此标记 degraded_level 并提示人工复核。

    【为什么需要这一级】
    LibreOffice 在内网离线环境 / 受限沙箱中常因 profile 不可写而
    DeploymentException；textutil / antiword 又依赖外部二进制。
    本级无外部进程、无临时目录依赖，是「一个 .doc 都不能脱敏」的最后防线。
    """
    try:
        import docx as _docx
    except ImportError:
        print("  [降级] python-docx 不可用，无法重建 .docx")
        return None
    try:
        from doc_ole_text import extract_doc_text, is_ole2
    except ImportError:
        print("  [降级] doc_ole_text 模块不可用")
        return None
    path = Path(input_path)
    try:
        if not is_ole2(path):
            return None
        text = extract_doc_text(path)
    except Exception as exc:  # pragma: no cover - 防御
        print(f"  [降级] 纯 Python 解析 .doc 异常: {type(exc).__name__}: {exc}")
        return None
    if not text.strip():
        print("  [降级] 纯 Python 解析 .doc 未提取到正文")
        return None
    try:
        document = _docx.Document()
        for para in [p.strip() for p in text.split("\n")]:
            if para:
                document.add_paragraph(para)
        out = tmp_dir / "ole_python_rebuilt.docx"
        document.save(str(out))
    except Exception as exc:  # pragma: no cover - 防御
        print(f"  [降级] python-docx 重建失败: {type(exc).__name__}: {exc}")
        return None
    return out


# 备用转换链：按保真度从高到低逐级尝试
_DOC_CONVERTERS = (
    ("LibreOffice", _convert_doc_via_libreoffice),
    ("textutil", _convert_doc_via_textutil),
    ("antiword", _convert_doc_via_antiword),
    ("ole-python", _convert_doc_via_ole_python),
)


def redact_doc_to_docx(input_path: str, output_docx: str, detector=None) -> dict:
    """
    将 .doc 转换为 .docx 后处理（多级备用转换链，Issue #33）。

    转换链：LibreOffice → textutil（macOS）→ antiword 纯文本重建。
    逐级降级，每级失败自动进入下一级；全链失败则终止并列入人工检查清单
    （沿用 Issue #9 安全口径：**严禁复制原文件充当输出**）。

    返回值额外含 `degraded_level`（None 表示未降级，取值为转换器名），
    上层据此提示人工复核——L3（antiword）会丢失格式与表格结构。
    """
    tmp_dir = secure_tmp.mkdtemp_secure("doc_convert_")

    try:
        converted = None
        used_converter = None
        for name, fn in _DOC_CONVERTERS:
            converted = fn(input_path, tmp_dir)
            if converted is not None:
                used_converter = name
                if name != "LibreOffice":
                    print(f"  [降级] 已使用备用转换器 {name} 完成 .doc → .docx 转换")
                break
            print(f"  [降级] {name} 通道不可用，尝试下一级")

        if converted is None:
            # R-④（v1.3.2，响应 Issue #9）：全链失败时 .doc 无法脱敏。
            # 严禁以任何形式复制原文件充当输出（防"假脱敏"泄漏路径），
            # 改为终止处理并强制列入人工检查清单。
            _mark_manual_check(
                Path(input_path).name,
                ".doc 转换全链失败（LibreOffice / textutil / antiword / 纯 Python 解析均不可用或失败），"
                "文件未脱敏。请安装 LibreOffice "
                "(https://www.libreoffice.org/) 后重跑，或先在 Word/WPS 中"
                "另存为 .docx 再处理。处理完成前该文件须按未脱敏文件管理。",
            )
            raise RuntimeError(
                ".doc 转换全链失败（已尝试 LibreOffice / textutil / antiword / 纯 Python 解析），"
                ".doc 文件无法脱敏（已拒绝生成输出文件）。"
                "请安装 LibreOffice 或将文件另存为 .docx 后重试。"
            )

        shutil.copy2(converted, output_docx)

        result = redact_docx(output_docx, output_docx, detector=detector)
        # 记录实际使用的转换器，供上层提示人工复核
        degraded = None if used_converter == "LibreOffice" else used_converter
        if isinstance(result, dict):
            result["doc_converter"] = used_converter
            result["degraded_level"] = degraded
            if degraded:
                result["degraded_note"] = (
                    f".doc 经 {degraded} 转换，格式/表格结构可能丢失，"
                    f"需人工比对确认脱敏完整。"
                )
                # 【审计链 P0-3】降级事件统一登记，确保 manifest / 报告 / 退出码三处可见
                degradation.record(
                    "doc_converter",
                    degradation.LEVEL_CRITICAL if degraded == "antiword"
                    else degradation.LEVEL_WARN,
                    detail=used_converter,
                    note=result.get("degraded_note", ""),
                )
        return result
    finally:
        secure_tmp.unregister(tmp_dir)
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------

def redact_word(input_path: str, output_path: str = None,
               *, manifest_override: str = None,
               auto_gray: bool = False) -> dict:
    """根据扩展名自动分发处理，返回脱敏统计。

    `auto_gray`（Issue #21 / #54 D1）：灰区自动裁决模式。
    规则引擎为**确定性**脱敏，灰区（置信度 < GRAY_CONFIDENCE_THRESHOLD）
    实体在本路径下直接遮盖——本参数的作用是让调用方（`redact_all.py`）
    知道本次运行处于「灰区自动裁决」模式，从而在输出侧导出
    `decisions_pending.json` 决策留痕（合规审计用）。
    """
    # 【Issue #94】文件大小上限：超限**拒绝整个文件**（不做部分处理）
    zip_guard.enforce_max_file_size(input_path)
    detector = build_llm_detector()
    if manifest_override:
        _set_manifest_override(manifest_override)
        skip_texts = _get_skip_texts()
        if skip_texts:
            print(f"[决策] 跳过 {len(skip_texts)} 个 Agent 标记实体的遮盖")
    if output_path is None:
        # R-⑬（v1.3.7，Issue #13-①）：默认输出名与 pipeline 统一走文件名脱敏
        stem = redact_filename_stem(Path(input_path).stem)
        ext = Path(input_path).suffix.lower()
        output_path = str(Path(input_path).with_name(f"{stem}_脱敏{ext}"))

    ext = Path(input_path).suffix.lower()
    counts = {}

    if ext == ".docx":
    
        counts = redact_docx(input_path, output_path, detector=detector)
    elif ext == ".doc":
        # .doc → .docx → 处理（R-④：无 LibreOffice 时报错终止，不生成输出）
        # 【合规】转换中间产物落受控工作目录（0700/0600），不散落系统临时目录
        tmp_docx = str(work_dir(str(Path(output_path).resolve().parent))
                        / f"_tmp_{Path(input_path).stem}.docx")
        try:
            raw = redact_doc_to_docx(input_path, tmp_docx, detector=detector)
            # 【审计链 P0-3】转换元数据（doc_converter / degraded_level / degraded_note）
            # 不得混入统计字典——否则 sum(counts.values()) 会因字符串值抛 TypeError，
            # 且统计口径失真。降级信息已登记到 degradation 台账，此处仅剥离。
            counts = {k: v for k, v in raw.items() if isinstance(v, int)}
            # R-⑥连带修复（v1.3.5）：a6aab58 重构 try/except 时丢失 os.replace，
            # 致 v1.3.2~v1.3.4 的 .doc 产物滞留 /tmp/_tmp_*.docx、声明的输出路径
            # 从未生成（门禁 G5 实测坐实）。转换+脱敏成功即落盘（含零命中场景）。
            # R-⑫（v1.3.6，响应 Issue #12）：shutil.move 替代 os.replace——
            # os.replace 跨文件系统必败（Windows WinError 17 / POSIX EXDEV），
            # tempdir 与输出路径不同卷时 .doc 全量失败；shutil.move 同盘走
            # rename 零拷贝、跨盘自动 copy2+remove。
            shutil.move(tmp_docx, output_path)
        except RuntimeError:
            Path(tmp_docx).unlink(missing_ok=True)
            raise
    else:
        raise ValueError(f"不支持的文件格式: {ext}（仅支持 .docx 和 .doc）")

    total = sum(counts.values())
    print(f"[完成] 共遮盖 {total} 处，结果保存至: {output_path}")
    if counts:
        for label, n in sorted(counts.items(), key=lambda x: -x[1]):
            print(f"         - {label}: {n} 处")

    # R7（2026-09-06）：人工检查项显式汇报，杜绝静默失败
    # 【Issue #86】取会话级上下文（非模块级全局），避免跨文件串味
    items = _manual_check_items()
    if items:
        print(f"\n[人工检查] 共 {len(items)} 项需人工确认（自动处理失败/不支持）：")
        for item, reason in items:
            print(f"         ! {item}: {reason}")
    # 【Issue #86】部件级失败显式汇报：这些部件内容**未脱敏**
    part_failures = run_context.current().part_failures
    if part_failures:
        print(f"\n[部件失败] 共 {len(part_failures)} 个部件处理失败"
              f"（内容未脱敏，须人工复核）：", file=sys.stderr)
        for pf in part_failures:
            print(f"         ! {pf.get('part')}: {pf.get('error')}", file=sys.stderr)
    return counts


def main():

    # 【Issue #90】临时区与产物生命周期兜底：
    #   umask 077（新文件默认 0600）+ atexit/SIGTERM/SIGINT 兜底清理
    #   + 启动时回收「属主已死 / 超 24h」的历史残留临时目录。
    secure_tmp.set_restrictive_umask(0o077)
    secure_tmp.install_process_guards()
    try:
        _stale = secure_tmp.cleanup_stale_temp_dirs()
        if _stale:
            print(f"[清理] 已回收历史残留临时目录 {len(_stale)} 个")
    except Exception as e:  # noqa: BLE001 — 清扫失败不得阻断处理
        print(f"[警告] 历史残留清扫失败（不影响本次处理）：{e}", file=sys.stderr)
    if len(sys.argv) < 2:
        print("用法: python3 redact_word.py <输入文件.docx/.doc> [输出文件路径]")
        sys.exit(1)

    import argparse
    parser = argparse.ArgumentParser(description="Word 文档脱敏")
    parser.add_argument("input_file")
    parser.add_argument("output_file", nargs="?")
    parser.add_argument("--manifest-override", dest="manifest_override")
    args = parser.parse_args()
    redact_word(args.input_file, args.output_file, manifest_override=args.manifest_override)

    # 【Issue #86】部件级失败 → 退出码非 0（2 = 需人工复核）。
    # 历史实现部件异常仅 print 警告、退出码 0，调用方据此判定"已脱敏"。
    try:
        import degradation
        events = degradation.get_degradations()
    except Exception:
        events = []
    if any(e.get("level") == degradation.LEVEL_CRITICAL for e in events):
        print("[⚠️ 部件失败] 存在未脱敏部件，退出码 2（须人工复核）",
              file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
