#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# Issue #83 回归测试（批次十三）
#
# 缺陷：混合结构 docx（标题 + 段落 + 表格）中，18 位身份证号仅遮盖前 3 位，
#       剩余 15 位明文残留。根因：_extract_full_text() 为段落分隔符 "\n"
#       也占用了一个 ranges 槽位，导致 ranges 与 nodes 错位一位，
#       跨段 span 被写入错误段落，打断身份证号后再无规则可命中。
#
# 本文件覆盖：
#   1. ranges 与 nodes 严格一一对应（结构不变式）
#   2. 混合结构 docx 端到端：身份证号全遮、无 15 位明文残留
#   3. 纯规则模式计数口径：不得计入 "LLM实体"
#   4. 预筛文本 → 全文 的偏移映射（不同坐标系不得直接混用）
#   5. 跨 run 实体（被 Word 拆进多个 w:t）不再整体跳过
# ---------------------------------------------------------------------------

import os
import sys
import tempfile
import zipfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

from lxml import etree  # noqa: E402

import redact_word as rw  # noqa: E402

W = rw.W


# ---------------------------------------------------------------------------
# 辅助：构造最小 docx
# ---------------------------------------------------------------------------

def _make_docx(path: str) -> None:
    """构造 Issue #83 描述的混合结构样例（标题 + 5 段落 + 2×3 表格）。"""
    import docx

    d = docx.Document()
    d.add_heading("项目周报", 0)
    d.add_paragraph("项目经理：张三   联系电话：13812345678")
    d.add_paragraph("身份证号：110101199001011234，银行卡：6222021234567890123")
    d.add_paragraph("合作方：中国工商银行北京分行，地址：北京市海淀区中关村大街1号")
    d.add_paragraph("邮箱：zhangsan@example.com")
    t = d.add_table(rows=1, cols=3)
    for i, h in enumerate(["姓名", "手机", "部门"]):
        t.rows[0].cells[i].text = h
    r = t.add_row().cells
    r[0].text = "李四"
    r[1].text = "13900001111"
    r[2].text = "风险管理部"
    d.save(path)


def _doc_texts(path: str) -> list:
    import docx

    d = docx.Document(path)
    out = [p.text for p in d.paragraphs]
    for tb in d.tables:
        for row in tb.rows:
            for c in row.cells:
                out.append(c.text)
    return out


# ---------------------------------------------------------------------------
# 1. 结构不变式：ranges 与 nodes 一一对应
# ---------------------------------------------------------------------------

def test_ranges_and_nodes_strictly_aligned():
    """
    段落分隔符 "\n" 只应计入 full_text 的 offset，
    不得占用 ranges 槽位（否则 ranges/nodes 错位一位）。
    """
    tmp = tempfile.mkdtemp(prefix="i83_align_")
    try:
        src = os.path.join(tmp, "s.docx")
        _make_docx(src)
        with zipfile.ZipFile(src) as z:
            xml = z.read("word/document.xml")
        root = etree.fromstring(xml)
        full_text, nodes, ranges = rw._extract_full_text(root)

        assert len(nodes) == len(ranges), (
            f"ranges({len(ranges)}) 与 nodes({len(nodes)}) 必须一一对应"
        )

        # 每个节点区间必须恰好覆盖该节点文本长度
        for node, (a, b) in zip(nodes, ranges):
            assert b - a == len(node.text or ""), (
                f"节点区间长度 {b - a} != 文本长度 {len(node.text or '')}"
            )

        # full_text 必须由节点文本 + 段落分隔符构成
        rebuilt = "".join(
            (n.text or "") + ("\n" if i < len(nodes) - 1 else "")
            for i, n in enumerate(nodes)
        )
        assert rebuilt == full_text
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 2. 端到端：身份证号全遮、15 位明文零残留
# ---------------------------------------------------------------------------

def test_mixed_docx_id_card_fully_masked():
    """混合结构 docx：18 位身份证号必须整串遮盖，不得残留 15 位明文。"""
    tmp = tempfile.mkdtemp(prefix="i83_e2e_")
    try:
        src = os.path.join(tmp, "sample.docx")
        out = os.path.join(tmp, "out.docx")
        _make_docx(src)
        rw.redact_word(src, out)

        joined = "\n".join(_doc_texts(out))

        # 原始 18 位身份证号及其任何 15 位子串都不得残留
        assert "110101199001011234" not in joined
        for i in range(len("110101199001011234") - 14):
            frag = "110101199001011234"[i:i + 15]
            assert frag not in joined, f"残留 15 位明文片段: {frag}"

        # 必须出现 18 个 X 的遮盖结果
        assert "XXXXXXXXXXXXXXXXXX" in joined

        # 手机号、邮箱同样不得残留
        assert "13812345678" not in joined
        assert "zhangsan@example.com" not in joined

        # 人名不得残留
        assert "张三" not in joined
        assert "李四" not in joined
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def test_id_card_not_partially_masked_in_same_paragraph():
    """
    关键对照（Issue #83 原报告）：同一段内身份证与其它实体共存时，
    身份证必须整串遮盖，不得出现"XXX + 明文"的半遮盖形态。
    """
    tmp = tempfile.mkdtemp(prefix="i83_same_")
    try:
        src = os.path.join(tmp, "same.docx")
        out = os.path.join(tmp, "out.docx")
        _make_docx(src)
        rw.redact_word(src, out)

        joined = "\n".join(_doc_texts(out))
        assert "XXX0101199001011234" not in joined, "身份证仍被半遮盖"
        assert "0101199001011234" not in joined, "15 位明文残留"
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def test_deterministic_across_runs():
    """同一输入两次独立运行，输出必须完全一致（Issue #83 报告要求）。"""
    tmp = tempfile.mkdtemp(prefix="i83_det_")
    try:
        src = os.path.join(tmp, "sample.docx")
        o1 = os.path.join(tmp, "o1.docx")
        o2 = os.path.join(tmp, "o2.docx")
        _make_docx(src)
        rw.redact_word(src, o1)
        rw.redact_word(src, o2)
        assert _doc_texts(o1) == _doc_texts(o2)
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 3. 计数口径：纯规则模式不得计入 "LLM实体"
# ---------------------------------------------------------------------------

def test_rule_only_mode_does_not_count_llm_entities():
    """
    纯规则模式（LLM 不可用）下，实体替身来自角色词/正则层，
    不得计入 "LLM实体"（原实现误报 1 处，与实际能力相反）。
    """
    tmp = tempfile.mkdtemp(prefix="i83_count_")
    try:
        src = os.path.join(tmp, "sample.docx")
        out = os.path.join(tmp, "out.docx")
        _make_docx(src)
        counts = rw.redact_word(src, out)
        assert counts.get("LLM实体", 0) == 0, (
            f"纯规则模式不应计入 LLM实体，实际 {counts}"
        )
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 4. 偏移映射：预筛文本坐标系 ≠ 全文坐标系
# ---------------------------------------------------------------------------

def test_offset_map_maps_prescreen_to_fulltext():
    """llm_input 的偏移必须能正确映射到 full_text 坐标系。"""
    full = "项目周报\n项目经理：张三   联系电话：13812345678\n邮箱：a@b.com"
    prescreen = "项目经理：张三   联系电话：13812345678\n邮箱：a@b.com"
    m = rw._build_llm_offset_map(full, prescreen)
    assert len(m) == len(prescreen)
    # 映射后拼回应与预筛文本一致
    assert "".join(full[m[i]] for i in range(len(prescreen)) if m[i] >= 0) == prescreen
    # "张三" 在预筛中的位置映射后应命中 full_text 中的同一处
    idx = prescreen.index("张三")
    assert full[m[idx]:m[idx] + 2] == "张三"


def test_manifest_spans_reject_drifted_offsets():
    """
    检测器返回的偏移若在 full_text 中并不对应实体文本，
    必须回退文本搜索，不得盲目写入（防止偏移漂移写错位置）。
    """
    from manifest import RedactionManifest, SensitiveEntity

    full = "身份证号：110101199001011234，银行卡：6222021234567890123"
    m = RedactionManifest()
    # 故意给一个漂移的偏移（指向"银行卡"位置），但文本是身份证号
    m.add_entity(SensitiveEntity(
        text="110101199001011234",
        replacement="XXX",
        category="id_card",
        confidence=0.9,
        source="llm",
        start=10,
        end=28,
    ))
    spans = rw._manifest_to_spans(full, m)
    assert spans, "应能定位到实体"
    start, end = spans[0][0], spans[0][1]
    assert full[start:end] == "110101199001011234"


def test_manifest_spans_with_offset_map():
    """传入 offset_map 时，预筛坐标系偏移应被正确转换。"""
    from manifest import RedactionManifest, SensitiveEntity

    full = "项目周报\n项目经理：张三   联系电话：13812345678"
    prescreen = "项目经理：张三   联系电话：13812345678"
    omap = rw._build_llm_offset_map(full, prescreen)
    m = RedactionManifest()
    m.add_entity(SensitiveEntity(
        text="张三",
        replacement="XXX",
        category="person_name",
        confidence=0.9,
        source="llm",
        start=prescreen.index("张三"),
        end=prescreen.index("张三") + 2,
    ))
    spans = rw._manifest_to_spans(full, m, offset_map=omap)
    start, end = spans[0][0], spans[0][1]
    assert full[start:end] == "张三"
    assert start == full.index("张三")


# ---------------------------------------------------------------------------
# 5. 跨 run 实体不再被整体跳过
# ---------------------------------------------------------------------------

def test_cross_run_entity_is_not_skipped():
    """
    实体被 Word 拆进多个 w:t 节点时，span 不应被整体跳过：
    替换串写入首节点，其余节点删除被覆盖字符。
    """
    xml = (
        f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body><w:p><w:r><w:t>身份证号：1101011990</w:t></w:r>'
        f'<w:r><w:t>01011234</w:t></w:r></w:p></w:body></w:document>'
    ).encode("utf-8")
    root = etree.fromstring(xml)
    full_text, nodes, ranges = rw._extract_full_text(root)
    start = full_text.index("110101199001011234")
    spans = [(start, start + 18, "110101199001011234", "XXX", "llm")]
    n = rw._apply_spans_to_nodes(nodes, ranges, spans)
    assert n == 1, "跨 run 实体不应被跳过"
    got = "".join((nd.text or "") for nd in nodes)
    assert got == "身份证号：XXX", f"实际结果: {got!r}"


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
