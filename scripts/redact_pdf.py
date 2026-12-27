#!/usr/bin/env python3
"""
redact_pdf.py - PDF 文档脱敏脚本
支持文本型 PDF（提取文本坐标后遮盖）和扫描版 PDF（渲染为图片后 OCR + 遮盖）

处理策略：
  - 文本型 PDF：PyMuPDF 提取带坐标文本 → 绘制黑色矩形遮盖 + 写入占位符
  - 扫描版 PDF：PyMuPDF 渲染为高清图片 → pytesseract OCR + 坐标马赛克遮盖
  - 嵌入图片检测：提取页面图片流 → 银行 Logo 检测（颜色/边缘特征）→ 马赛克

依赖: pymupdf, pytesseract, Pillow, numpy, opencv-python
安装: pip install pymupdf pytesseract Pillow numpy opencv-python
注意: macOS 需安装 Tesseract: brew install tesseract tesseract-lang
"""

import sys
import os
import io
import tempfile
import shutil
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from common_rules import apply_redactions, set_agent_decisions_override, _get_skip_texts


def _import_pymupdf():
    """导入 PyMuPDF，优先用官方模块名 `pymupdf`，回退旧别名 `fitz`。

    【为什么要统一走这里】
    PyMuPDF ≥ 1.25 起，`import fitz` 会往 **stdout** 打印一行弃用警告：
        warning: The `fitz` API is deprecated and will be removed in
        future. Use `import pymupdf` instead.
    而本脚本的输出（配合 pipeline.py）是要被上层当机器可读内容消费的，
    stdout 里多这一行就等于污染输出契约。同理，后续 PyMuPDF 版本可能
    直接移除 `fitz` 别名，届时 `import fitz` 会 ImportError。

    统一入口后：① 优先官方名，避开弃用警告；② 旧版 PyMuPDF 仍能回退；
    ③ stdout 保持纯净。
    """
    import contextlib
    import io as _io
    import importlib
    import sys as _sys

    last_exc = None
    for name in ("pymupdf", "fitz"):
        buf = _io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                mod = importlib.import_module(name)
        except ImportError as exc:
            last_exc = exc
            continue
        noise = buf.getvalue()
        if noise:
            _sys.stderr.write(noise)
        return mod
    raise ImportError(f"PyMuPDF 未安装（pymupdf/fitz 均不可导入）：{last_exc}")

# Tesseract 路径自动检测（从 config.json 读取）
import shutil
import subprocess, platform
import secure_tmp
import zip_guard
_tesseract_paths = [
    r"/opt/homebrew/bin/tesseract",
    r"/usr/bin/tesseract",
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    'tesseract',
]
for _p in _tesseract_paths:
    if os.path.exists(_p) or _p == 'tesseract':
        try:
            subprocess.run([_p, '--version'], capture_output=True, timeout=5)
            pytesseract.pytesseract.tesseract_cmd = _p
            break
        except Exception:
            pass



# ---------------------------------------------------------------------------
# PDF 类型检测
# ---------------------------------------------------------------------------

def detect_pdf_type(input_path: str) -> str:
    """
    判断 PDF 是文本型还是图片扫描版。
    策略：遍历所有页面，只要有任意一页包含可提取文本块，即为文本型。
    """
    fitz = _import_pymupdf()

    doc = fitz.open(input_path)
    try:
        for page in doc:
            blocks = page.get_text("dict").get("blocks", [])
            for block in blocks:
                if block.get("type") == 0 and block.get("lines"):
                    return "text"
    finally:
        doc.close()
    return "image_scan"


# ---------------------------------------------------------------------------
# 文本型 PDF 脱敏
# ---------------------------------------------------------------------------

# 表头角色词：出现在表头行时，其**同 x 区间**下方的短中文块按姓名处理。
# 这是 R12 的「列形态兜底」：PDF 没有表格结构，只能靠坐标还原列的语义。
_PDF_ROLE_HEADER_WORDS = frozenset({
    "责任人", "负责人", "提出人", "主持人", "记录人", "联系人", "经办人",
    "审核人", "审批人", "测试人", "开发人", "姓名", "参会人", "汇报人",
    "项目经理", "组长", "组员", "编制人", "校对人", "签发人",
    "分配至", "指派给", "处理人", "解决人", "承接人", "提出人姓名",
})


# 传播守卫只看单字后缀（「计财」+「部」→ 机构词，不算人名传播）
_ORG_TAIL_CHARS = frozenset("部处科室组局队")

_ORG_TAIL_WORDS = (
    "部", "处", "科", "室", "局", "组", "中心", "分行", "支行", "公司",
    "团队", "小组", "委员会", "学院", "大学", "银行",
)


def _looks_like_org(frag: str) -> bool:
    """机构/部门形态守卫。

    实测误遮：第 9 页「业务部门」列里的「计财部」——「计」在姓氏表、
    「财部」在名字池，于是被姓名列兜底当成 3 字姓名整格删除（黑块）。
    凡是带机构后缀词的一律不是人名。
    """
    s = frag.strip()
    return any(s.endswith(w) for w in _ORG_TAIL_WORDS)


def _page_lines(page):
    """把页面还原成「行」，每行带字符级 bbox。

    PDF 的 span 粒度往往是一个单元格碎片，规则需要句子级上下文才生效
    （「责任人：胡裕友」能遮，「胡裕友」单独出现遮不了）。因此这里按
    block/line 结构把碎片重新拼成整行，规则跑在行文本上，再把命中的
    字符区间映射回字符 bbox。

    返回 [(line_text, [(char, Rect), ...]), ...]
    """
    fitz = _import_pymupdf()
    raw = page.get_text("rawdict")
    lines = []
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            chars = []
            for span in line.get("spans", []):
                for ch in span.get("chars", []):
                    c = ch.get("c")
                    if not c:
                        continue
                    chars.append((c, fitz.Rect(ch["bbox"])))
            if chars:
                lines.append(("".join(c for c, _ in chars), chars))
    return lines


def _masked_char_ranges(original: str, masked: str):
    """把「原文 → 遮盖后」的差异还原成原文里的字符区间列表。

    遮盖可能等长（X 串）也可能变长变短（如日期替换成 YYYY/MM/DD），
    因此用 difflib 对齐，只取原文侧被替换/删除的区间。
    """
    import difflib
    sm = difflib.SequenceMatcher(None, original, masked, autojunk=False)
    spans = []
    for tag, i1, i2, _j1, _j2 in sm.get_opcodes():
        if tag in ("replace", "delete") and i2 > i1:
            spans.append((i1, i2))
    return spans


def _char_span_rect(chars, i1: int, i2: int):
    """把字符区间 [i1, i2) 合并成一个外接矩形。"""
    fitz = _import_pymupdf()
    rects = [r for _, r in chars[i1:i2]]
    if not rects:
        return None
    out = fitz.Rect(rects[0])
    for r in rects[1:]:
        out |= r
    return out


def _is_short_cjk(text: str) -> bool:
    """2~4 个纯汉字，且不含标点/数字——姓名列的形态特征。"""
    if not (2 <= len(text) <= 4):
        return False
    return all("\u4e00" <= c <= "\u9fff" for c in text)


def _is_sensitive_fragment(frag: str) -> bool:
    """行级命中的**验收闸门**：只为「像敏感实体」的片段做真删除。

    为什么必须加这道闸门：
      PDF 没有段落与单元格边界，按 block/line 拼出来的整行会把相邻列、
      相邻句拼在一起，规则在伪上下文里很容易把普通词当成实体
      （实测：「测试组反馈：」→「测试组XXX：」、「配合」「稳定」「挂起」
      「要求较高」「问题汇总」均被误遮）。而这些字符串一旦进
      `apply_redactions` 就**真删除了**，误遮代价比文本通道高得多。

    因此只接受下列形态：
      - 姓名形态（`is_name_shaped`）；
      - 日期数字串（含 - / . 分隔或 6~18 位纯数字）；
      - 银行/机构名（含「银行」「农商」「信用社」「支行」「分行」）；
      - 联系方式/卡号/证号（连续 6 位以上数字，可含 + - 空格）；
      - 网址/IP/邮箱（含 `://`、`@`、点分四组数字）。
    其余一律保留，宁可少遮也不误删。
    """
    from name_region_detector import is_name_shaped

    s = frag.strip()
    if not s:
        return False
    if is_name_shaped(s, allow_extra_surnames=True):
        return True
    if any(k in s for k in ("银行", "农商", "信用社", "支行", "分行", "银联")):
        return True
    if _looks_like_org(s):
        return False
    if "://" in s or "@" in s:
        return True
    # 纯数字型：日期、电话、卡号、账号（只由数字与分隔符组成）
    allowed = set("0123456789-./+ ()：:")
    if s and all(c in allowed for c in s):
        digits = sum(c.isdigit() for c in s)
        if digits >= 6 or (digits >= 4 and any(sep in s for sep in "-./")):
            return True
    return False


def _name_candidates_from_line(line_text, chars):
    """从一行里抽取「姓名形态」候选块。

    为什么不能只看整行：
      表格里「状态」与「责任人」常被合并成同一条 text line
      （实测「完成 秦胜利【3.26】…」「进行中徐祖全」），整行不是
      2~4 字纯汉字块 → 旧的 `_is_short_cjk(整行)` 直接判否 → 漏遮。
      改为把整行按连续汉字段切开，再取各段的 2~4 字窗口，交给
      表头列坐标去筛。
    """
    from name_region_detector import is_name_shaped

    out = []
    n = len(line_text)
    i = 0
    while i < n:
        ch = line_text[i]
        if not ("\u4e00" <= ch <= "\u9fff"):
            i += 1
            continue
        j = i
        while j < n and "\u4e00" <= line_text[j] <= "\u9fff":
            j += 1
        run = line_text[i:j]
        windows = []
        if 2 <= len(run) <= 4:
            windows.append((0, len(run)))
        else:
            for ln in (2, 3, 4):
                if len(run) >= ln + 2:
                    windows.append((0, ln))
                    windows.append((len(run) - ln, len(run)))
        for ws, we in windows:
            tok = run[ws:we]
            if not (2 <= len(tok) <= 4):
                continue
            if _looks_like_org(tok):
                continue
            if is_name_shaped(tok, allow_extra_surnames=True):
                out.append((_char_span_rect(chars, i + ws, i + we), tok))
        i = j
    return out


def _collect_name_column_rects(page, lines):
    """列形态兜底：按表头角色词锁定姓名列，逐格遮盖。

    做法：
      1. 找出页面上所有表头角色词的 bbox（如「责任人」「提出人」）；
      2. 每个短中文块（2~4 汉字且形态像姓名）若 x 区间与某表头重叠、
         且位于表头下方，判定为该列的值格；
      3. 另外，若同一 x 区间上聚集 ≥3 个姓名形态块（表头缺失或被拆散），
         整列一并遮盖。

    返回 [(Rect, 原文), ...]，交由调用方做真删除。
    """
    from name_region_detector import is_name_shaped

    headers = []
    candidates = []
    for line_text, chars in lines:
        stripped = line_text.strip()
        rect = _char_span_rect(chars, 0, len(chars))
        if rect is None:
            continue
        if stripped in _PDF_ROLE_HEADER_WORDS:
            headers.append((rect, stripped))
            continue
        for cand in _name_candidates_from_line(line_text, chars):
            candidates.append(cand)

    hits = []
    hit_keys = set()
    for rect, text in candidates:
        for hrect, _word in headers:
            overlap = min(rect.x1, hrect.x1) - max(rect.x0, hrect.x0)
            narrow = min(rect.width, hrect.width)
            if narrow <= 0:
                continue
            if overlap >= narrow * 0.6 and rect.y0 >= hrect.y0 - 1:
                hits.append((rect, text))
                hit_keys.add((round(rect.x0, 1), round(rect.y0, 1)))
                break

    # 列聚集兑底**总是**跑，不只在本页无命中时：
    # 同一个 PDF 常有多张表，有的表头（如「责任人」）被合并单元格吃掉，
    # 若只在无命中时兑底，有表头那张表把 hits 填满后，无表头的列就没人管了。
    used = set()
    for i, (rect_i, _t) in enumerate(candidates):
        if i in used:
            continue
        group = [i]
        for j in range(i + 1, len(candidates)):
            if j in used:
                continue
            rect_j = candidates[j][0]
            overlap = min(rect_i.x1, rect_j.x1) - max(rect_i.x0, rect_j.x0)
            narrow = min(rect_i.width, rect_j.width)
            if narrow > 0 and overlap >= narrow * 0.6:
                group.append(j)
        if len(group) >= 3:
            for k in group:
                used.add(k)
                rect_k, text_k = candidates[k]
                key = (round(rect_k.x0, 1), round(rect_k.y0, 1))
                if key not in hit_keys:
                    hits.append(candidates[k])
                    hit_keys.add(key)

    return hits


def redact_pdf_text(input_path: str, output_path: str) -> dict:
    """文本型 PDF 脱敏（R12 重构，2026-12-25）。

    两条硬约束，缺一条都等于没脱敏：
      1. **原文必须真删除**：旧实现是 `draw_rect` 画黑框 + `insert_text` 叠字，
         底层文本一个字节没删，复制/提取仍拿到原文（实测文本量反增 4137 字符）。
         改为 `add_redact_annot` + `apply_redactions()`，由 PyMuPDF 从内容流里移除。
      2. **规则要跑在行上**：PDF 的 span 常是单元格碎片，「责任人」与姓名分属两块，
         按 span 跑规则等于永远看不到「标签+值」。改为按 block/line 还原整行，
         再把命中的字符区间映射回字符 bbox。
    姓名列另有坐标兜底（`_collect_name_column_rects`），覆盖表头与值格被拆散的情况。
    """
    fitz = _import_pymupdf()

    counts = {}
    doc = fitz.open(input_path)

    # ---- 预处理：收集全文的「已确认姓名」，用于跨页传播 ----
    # 上下文在 PDF 里到处断，同一人可能这一处以表格列出现、那一处夹在散文里。
    # 一旦某串在本文件被确认为人名（表头列或规则命中），全文所有出现都应遮盖。
    all_lines = [_page_lines(doc[i]) for i in range(len(doc))]
    confirmed_names = set()
    for page_num in range(len(doc)):
        for _rect, text in _collect_name_column_rects(doc[page_num], all_lines[page_num]):
            confirmed_names.add(text)
    for lines in all_lines:
        for line_text, _chars in lines:
            masked = apply_redactions(line_text)
            if masked == line_text:
                continue
            for i1, i2 in _masked_char_ranges(line_text, masked):
                frag = line_text[i1:i2].strip()
                if _is_short_cjk(frag) and _is_sensitive_fragment(frag):
                    confirmed_names.add(frag)
    if confirmed_names:
        print(f"[信息] 本文件确认姓名 {len(confirmed_names)} 个，全文传播遮盖")

    for page_num in range(len(doc)):
        page = doc[page_num]
        lines = all_lines[page_num]

        targets = []          # [(Rect, 原文片段)]
        logo_probes = []      # 交给 Logo 检测的 (bbox, 原文)
        seen_rects = []       # 去重：同一格不要重复计数

        def _add(rect, frag, _targets=targets, _seen=seen_rects):
            # 默认参数绑定，避免 B023（闭包捕获循环变量）
            if rect is None:
                return
            key = (round(rect.x0, 1), round(rect.y0, 1), round(rect.x1, 1), round(rect.y1, 1))
            if key in _seen:
                return
            _seen.append(key)
            _targets.append((rect, frag))

        # 第一遍：行级规则（命中后过形态闸门，只对像实体的片段真删除）
        for line_text, chars in lines:
            masked = apply_redactions(line_text)
            if masked == line_text:
                continue
            for i1, i2 in _masked_char_ranges(line_text, masked):
                frag = line_text[i1:i2]
                if not _is_sensitive_fragment(frag):
                    _inc_count(counts, "跳过非实体片段")
                    continue
                _add(_char_span_rect(chars, i1, i2), frag)

        # 第二遍：姓名列坐标兜底
        for rect, text in _collect_name_column_rects(page, lines):
            _add(rect, text)

        # 第三遍：已确认姓名的全文传播（含散文、表格、页眉页脚）
        for line_text, chars in lines:
            for name in confirmed_names:
                start = line_text.find(name)
                while start != -1:
                    end = start + len(name)
                    # 机构后缀守卫：「计财」这类 2 字片段被传播进「计财部」
                    # 会把部门名整段误删（实测第 9 页业务部门列变黑块）。
                    if not (end < len(line_text)
                            and line_text[end] in _ORG_TAIL_CHARS):
                        _add(_char_span_rect(chars, start, end), name)
                    start = line_text.find(name, start + 1)

        if not targets:
            continue

        for rect, text in targets:
            if "银行" in text:
                logo_probes.append((fitz.Rect(rect), text))
            # 外扩 1.5pt，避免字形边缘残留
            box = fitz.Rect(rect)
            box.x0 = max(0, box.x0 - 1.5)
            box.y0 = max(0, box.y0 - 1.5)
            box.x1 += 1.5
            box.y1 += 1.5
            page.add_redact_annot(box, fill=(0, 0, 0))
            _inc_count(counts, "文本遮盖")

        # images=NONE：只删被框住的文字，不牵连页面里的图片资源
        page.apply_redactions(
            images=fitz.PDF_REDACT_IMAGE_NONE,
            graphics=fitz.PDF_REDACT_LINE_ART_NONE,
            text=fitz.PDF_REDACT_TEXT_REMOVE,
        )

        for bbox, text in logo_probes:
            _detect_and_redact_logo_pdf(page, bbox, text)

    doc.save(output_path, garbage=4, deflate=True)
    doc.close()
    return counts


def _detect_and_redact_logo_pdf(page, text_bbox, text: str) -> None:
    """
    当文本含"银行"关键词时，检测其左侧区域是否存在 Logo 并马赛克遮盖。
    """
    if "银行" not in text:
        return

    fitz = _import_pymupdf()
    import numpy as np

    # 扩展搜索区域：文字左侧 300px
    logo_rect = fitz.Rect(
        max(0, text_bbox.x0 - 300),
        max(0, text_bbox.y0 - 30),
        text_bbox.x1,
        text_bbox.y1 + 30,
    )

    try:
        # 渲染该区域为 2x 图片
        clip = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=logo_rect)
        arr = np.frombuffer(clip.samples, dtype=np.uint8)
        h, w = clip.height, clip.width
        if clip.n == 4:
            arr = arr.reshape(h, w, 4)[:, :, :3]  # RGBA → RGB
        else:
            arr = arr.reshape(h, w, clip.n)[:, :, :3]

        logo_regions = _detect_logo_regions_cv2(arr)
        if logo_regions:
            print(f"  [PDF Logo马赛克] 检测到 {len(logo_regions)} 个区域")
            for (x1, y1, x2, y2) in logo_regions:
                px1, py1 = max(0, int(x1)), max(0, int(y1))
                px2, py2 = min(w, int(x2)), min(h, int(y2))
                if px2 > px1 and py2 > py1:
                    _apply_mosaic_cv2(arr, px1, py1, px2, py2)

            from PIL import Image
            buf = io.BytesIO()
            Image.fromarray(arr).save(buf, format="PNG")
            buf.seek(0)
            page.add_image(logo_rect, stream=buf.read(), overlay=True)
            _inc_count({}, "Logo马赛克")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 扫描版 PDF（图片型）脱敏
# ---------------------------------------------------------------------------

def redact_pdf_image(input_path: str, output_path: str) -> dict:
    """
    处理扫描版 PDF：将每页渲染为高清图片 → OCR → 坐标遮盖 → 替换页面。
    """
    fitz = _import_pymupdf()
    import pytesseract
    from PIL import Image
    import numpy as np

    counts = {}
    doc = fitz.open(input_path)

    for page_num in range(len(doc)):
        page = doc[page_num]
        pdf_rect = page.rect

        # 300 DPI 渲染（高清 OCR 需要）
        mat = fitz.Matrix(300 / 72, 300 / 72)
        pix = page.get_pixmap(matrix=mat)
        img_bytes = pix.tobytes("png")
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        img_arr = np.array(img)
        h, w = img_arr.shape[:2]

        # OCR（含坐标信息）
        ocr_data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)

        # 检测 Logo 区域
        logo_regions = _detect_logo_regions_cv2(img_arr)
        for (x1, y1, x2, y2) in logo_regions:
            px1, py1 = max(0, int(x1)), max(0, int(y1))
            px2, py2 = min(w, int(x2)), min(h, int(y2))
            if px2 > px1 and py2 > py1:
                _apply_mosaic_cv2(img_arr, px1, py1, px2, py2)
                print(f"  [扫描PDF Logo马赛克] 页面{page_num+1}: 区域 ({px1},{py1})-({px2},{py2})")

        # 遍历 OCR 文本块，遮盖敏感区域
        n_boxes = len(ocr_data["text"])
        masked = False
        for i in range(n_boxes):
            text = ocr_data["text"][i].strip()
            if not text:
                continue
            redacted = apply_redactions(text)
            if redacted == text:
                continue

            x = ocr_data["left"][i]
            y = ocr_data["top"][i]
            bw = ocr_data["width"][i]
            bh = ocr_data["height"][i]
            pad = 4

            px1, py1 = max(0, x - pad), max(0, y - pad)
            px2, py2 = min(w, x + bw + pad), min(h, y + bh + pad)
            if px2 > px1 and py2 > py1:
                _apply_mosaic_cv2(img_arr, px1, py1, px2, py2)
                masked = True
                _inc_count(counts, "OCR文本遮盖")

        # 写回页面
        buf = io.BytesIO()
        Image.fromarray(img_arr.astype(np.uint8)).save(buf, format="PNG")
        buf.seek(0)
        rect = fitz.Rect(0, 0, pdf_rect.width, pdf_rect.height)
        page.add_image(rect, stream=buf.read(), overlay=True)

    doc.save(output_path, garbage=4, deflate=True)
    doc.close()
    return counts


# ---------------------------------------------------------------------------
# OpenCV 辅助（Logo 检测 + 马赛克）
# ---------------------------------------------------------------------------

def _detect_logo_regions_cv2(img_arr) -> list:
    """
    基于颜色方差/边缘密度检测可能是 Logo 的区域。
    返回 [(x1,y1,x2,y2), ...]。
    """
    import cv2
    import numpy as np

    h, w = img_arr.shape[:2]
    gray = cv2.cvtColor(img_arr, cv2.COLOR_RGB2GRAY)

    # 颜色方差（颜色均匀的区域可能是 Logo）
    color_std = np.std(img_arr)

    # 边缘密度（形状规整的可能是 Logo）
    edges = cv2.Canny(gray, 50, 150)
    edge_density = np.sum(edges > 0) / edges.size

    # 二值化
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    filled_ratio = np.sum(binary > 0) / binary.size

    is_logo = (
        (color_std < 50)
        or (edge_density > 0.05 and filled_ratio > 0.3)
        or (filled_ratio > 0.6)
    )

    if is_logo:
        return [(0, 0, w, h)]
    return []


def _apply_mosaic_cv2(arr, x1, y1, x2, y2, block_size=16) -> None:
    """对 arr[y1:y2, x1:x2] 区域应用马赛克（原地修改）"""
    import cv2
    import numpy as np

    region = arr[y1:y2, x1:x2]
    rh, rw = region.shape[:2]
    small_h = max(2, rh // block_size)
    small_w = max(2, rw // block_size)
    small = cv2.resize(region, (small_w, small_h), interpolation=cv2.INTER_NEAREST)
    mosaic = cv2.resize(small, (rw, rh), interpolation=cv2.INTER_NEAREST)
    arr[y1:y2, x1:x2] = mosaic


def _inc_count(counts: dict, key: str) -> None:
    counts[key] = counts.get(key, 0) + 1


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def redact_pdf(input_path: str, output_path: str = None,
             *, manifest_override: str = None,
             auto_gray: bool = False) -> dict:
    """自动检测 PDF 类型并执行相应脱敏策略"""
    # 【Issue #94】文件大小上限：超限**拒绝整个文件**（不做部分处理）
    zip_guard.enforce_max_file_size(input_path)
    if output_path is None:
        stem = Path(input_path).stem
        output_path = str(Path(input_path).with_name(f"{stem}_脱敏.pdf"))
    if manifest_override:
        set_agent_decisions_override(manifest_override)
        skip_texts = _get_skip_texts()
        if skip_texts:
            print(f"[决策] PDF 跳过 {len(skip_texts)} 个 Agent 标记实体的遮盖")

    pdf_type = detect_pdf_type(input_path)
    print(f"[信息] PDF 类型: {'文本型' if pdf_type == 'text' else '扫描版（图片型）'}")

    if pdf_type == "text":
        counts = redact_pdf_text(input_path, output_path)
    else:
        counts = redact_pdf_image(input_path, output_path)

    total = sum(counts.values())
    print(f"[完成] 共遮盖 {total} 处，结果保存至: {output_path}")
    if counts:
        for label, n in sorted(counts.items(), key=lambda x: -x[1]):
            print(f"         - {label}: {n} 处")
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
        print("用法: python3 redact_pdf.py <输入文件.pdf> [输出文件路径]")
        sys.exit(1)

    input_file = sys.argv[1]
    output_file = sys.argv[2] if len(sys.argv) > 2 else None
    redact_pdf(input_file, output_file)


if __name__ == "__main__":
    main()
