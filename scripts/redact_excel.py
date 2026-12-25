#!/usr/bin/env python3
"""
redact_excel.py - Excel 电子表格脱敏脚本
支持 .xlsx（OOXML）和 .xls（Excel 97-2003 二进制格式）

依赖: openpyxl（.xlsx）、xlrd+xlwt（.xls）、olefile（格式检测）
安装: pip install openpyxl xlrd xlwt olefile
"""

import sys
import re
import zipfile
import shutil
import tempfile
from pathlib import Path

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
from common_rules import apply_redactions, apply_redactions_counted, REDACTION_LABELS, protect_iso_datetimes, restore_iso_datetimes, redact_filename_stem, set_agent_decisions_override, load_agent_decisions
from common_rules import apply_redactions_xml_aware
from table_role_detector import process_xlsx_sheet_xml, collect_table_names
from table_role_detector import parse_shared_strings, materialize_shared_strings
from common_rules import inject_extra_names, clear_extra_names
import secure_tmp
import zip_guard

# ---------------------------------------------------------------------------
# .xlsx 处理（OOXML / ZIP 格式）
# ---------------------------------------------------------------------------

# Issue #NEW（2026-12-23）：工作表 XML 里的单元格文本多数是 sharedStrings 索引，
# 角色列检测与批量脱敏直接读 worksheet 只能读到数字 → 表头识别恒空、遮盖恒 0。
# 这里在进入工作表处理前，先把原始共享字符串表加载进来用于就地展开。
_SST_CACHE: list = []

def redact_xlsx(input_path: str, output_path: str) -> dict:
    """处理 .xlsx 文件（直接操作 XML，保持格式不变）"""
    tmp_dir = secure_tmp.mkdtemp_secure("redact_xlsx_")
    counts = {}

    try:
        with zipfile.ZipFile(input_path, "r") as zf:
            # 【Issue #94】解压前资源保护体检（zip bomb 防护）
            zip_guard.safe_extractall(zf, tmp_dir, config=zip_guard.current_config())

        # D15（赵辉，第5批，2026-10-09）：预扫所有工作表，收集角色列姓名
        ws_dir = tmp_dir / "xl" / "worksheets"
        all_sheets_content = ""
        if ws_dir.exists():
            for ws in sorted(ws_dir.glob("sheet*.xml")):
                all_sheets_content += ws.read_text("utf-8")
        if all_sheets_content:
            names = collect_table_names(all_sheets_content)
            if names:
                inject_extra_names(names)
                print(f"  [D15] 表格姓名注入 {len(names)} 个 → 全文联动脱敏")

        # ① 共享字符串表（Excel 最常用文本存储位置）
        shared = tmp_dir / "xl" / "sharedStrings.xml"
        if shared.exists():
            global _SST_CACHE
            _SST_CACHE = parse_shared_strings(_decode_cjk_entities(shared.read_text("utf-8")))
            counts.update(_process_xml_file(shared, "共享字符串"))

        # ② 工作表 XML（内联文本）
        ws_dir = tmp_dir / "xl" / "worksheets"
        if ws_dir.exists():
            for ws in sorted(ws_dir.glob("sheet*.xml")):
                c = _process_xml_file(ws, ws.name)
                _merge_counts(counts, c)

        # ③ 批注
        for cm in sorted(tmp_dir.glob("xl/comments*.xml")):
            c = _process_xml_file(cm, f"批注 {cm.name}")
            _merge_counts(counts, c)

        # ④ 页眉页脚
        for hf in sorted(tmp_dir.rglob("header*.xml")):
            c = _process_xml_file(hf, f"页眉 {hf.name}")
            _merge_counts(counts, c)
        for hf in sorted(tmp_dir.rglob("footer*.xml")):
            c = _process_xml_file(hf, f"页脚 {hf.name}")
            _merge_counts(counts, c)

        # ⑤ 文档属性
        core = tmp_dir / "docProps" / "core.xml"
        if core.exists():
            c = _process_xml_file(core, "文档属性")
            _merge_counts(counts, c)

        # 重新打包（保持 ZIP 压缩级别）
        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for fp in sorted(tmp_dir.rglob("*")):
                # 排除 secure_tmp 的属主标记文件——它只是临时目录的内部
                # 簿记（PID + 创建时间），不该混进交付产物，更不该泄露
                # 处理机的 PID。
                if fp.name == secure_tmp.OWNER_FILE_NAME:
                    continue
                if fp.is_file():
                    arcname = str(fp.relative_to(tmp_dir))
                    zf.write(fp, arcname)
    finally:
        clear_extra_names()  # D15：清空表格姓名收集，避免跨文档污染
        secure_tmp.unregister(tmp_dir)
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return counts


# CJK 数字实体解码（v1.2.3）：openpyxl 等工具生成的 xlsx 会把中文写成
# &#NNNNN; 数字字符引用（如"孔丽"→&#23380;&#20029;），规则层在 XML 源码
# 上运行时看不到汉字，导致中文姓名/中文日期漏脱敏。
# 仅解码 CJK 区段实体（不会产生 < > & 等 XML 语法字符，可安全写回明文 UTF-8）。
_CJK_ENTITY_RE = re.compile(r'&#(\d{4,6});')


def _decode_cjk_entities(text: str) -> str:
    def _sub(m: re.Match) -> str:
        code = int(m.group(1))
        if 0x2E80 <= code <= 0x9FFF:  # CJK 部首扩展~统一汉字
            return chr(code)
        return m.group(0)
    return _CJK_ENTITY_RE.sub(_sub, text)


def _process_xml_file(path: Path, label: str = "") -> dict:
    """
    读取 XML 文件 → 执行脱敏 → 写回（仅在有变化时）。
    v1.2.3（Issue #2 修复）：返回分类计数（每处替换 +1），
    此后无条件 return {} 导致共享字符串/工作表计数恒为 0。
    v1.2.3（补充修复）：先解码 CJK 数字实体再脱敏，防止 openpyxl
    产物中文漏脱敏；写回明文 UTF-8（XML 合法）。
    N-A 层（Issue #16 REQ-NAME-001）：工作表 XML（sheet*.xml）额外执行
    表格角色列批量脱敏，在 apply_redactions_counted 之前运行。
    """
    try:
        content = path.read_text("utf-8")
        content = _decode_cjk_entities(content)
        if path.name.startswith("sheet") and path.suffix == ".xml" and _SST_CACHE:
            content = materialize_shared_strings(content, _SST_CACHE)
        original = content
        # R-⑤（v1.3.2）：core.xml 的 ISO 8601 时间戳原样保留，防止日期规则
        # 命中日期部分产出非法时间戳（openpyxl 判定工作簿损坏）
        tokens = []
        if path.name == "core.xml":
            content, tokens = protect_iso_datetimes(content)
        # N-A 层：工作表 XML 执行表格角色列批量脱敏
        counts: dict = {}
        if path.name.startswith("sheet") and path.suffix == ".xml":
            content, table_count = process_xlsx_sheet_xml(content)
            if table_count > 0:
                counts["姓名"] = counts.get("姓名", 0) + table_count
        # P0：XML 感知——只替换文本节点，标签与属性原样保留。
        # 否则 XML 属性名可能命中脱敏规则，产出非法 XML、工作簿被判损坏。
        redacted, c2 = apply_redactions_xml_aware(content)
        _merge_counts(counts, c2)
        if tokens:
            redacted = restore_iso_datetimes(redacted, tokens)
        if redacted != original:
            path.write_text(redacted, "utf-8")
            print(f"  [更新] {label or path.name}")
            return counts
    except Exception as e:
        print(f"  [警告] 处理 {label or path.name} 出错: {e}", file=sys.stderr)
    return {}


def _merge_counts(base: dict, new: dict) -> None:
    for k, v in new.items():
        base[k] = base.get(k, 0) + v


# ---------------------------------------------------------------------------
# .xls 处理（Excel 97-2003 二进制格式）
# ---------------------------------------------------------------------------

def redact_xls(input_path: str, output_path: str) -> dict:
    """
    处理 .xls 文件（BIFF8/Biff5 二进制格式）。
    使用 xlrd 读取内容，xlwt 写入（公式结果被脱敏，公式本身保留）。
    注意：.xls 二进制格式不支持保留宏/图表，仅处理单元格文本和批注。
    """
    import xlrd
    import xlwt

    counts = {}

    try:
        book = xlrd.open_workbook(input_path, formatting_info=False)
    except Exception as e:
        print(f"  [警告] xlrd 无法打开 .xls 文件: {e}，尝试直接复制原文件（跳过内容处理）")
        shutil.copy2(input_path, output_path)
        return counts

    wb_new = xlwt.Workbook(encoding="utf-8")
    style_base = xlwt.XFStyle()

    for sheet_idx in range(book.nsheets):
        sheet = book.sheet_by_index(sheet_idx)
        ws_new = wb_new.add_sheet(sheet.name, cell_overwrite_ok=True)

        for row_idx in range(sheet.nrows):
            for col_idx in range(sheet.ncols):
                cell = sheet.cell(row_idx, col_idx)
                ctype, value, _ = cell

                if ctype == xlrd.XL_CELL_TEXT:
                    redacted = apply_redactions(value)
                    ws_new.write(row_idx, col_idx, redacted, style_base)
                    if redacted != value:
                        _count_type(counts, value)
                elif ctype == xlrd.XL_CELL_DATE:
                    # 日期以序列值存储，脱敏为占位符
                    ws_new.write(row_idx, col_idx, "YYYY/MM/DD", style_base)
                    _count_type(counts, "日期")
                else:
                    # 其他类型（数字、布尔等）保留原值
                    try:
                        ws_new.write(row_idx, col_idx, value, style_base)
                    except Exception:
                        ws_new.write(row_idx, col_idx, str(value), style_base)

        # 处理批注
        try:
            if hasattr(sheet, "cell_comments"):
                for (row, col), comment in sheet.cell_comments.items():
                    if comment and comment.text:
                        redacted = apply_redactions(comment.text)
                        if redacted != comment.text:
                            _count_type(counts, "批注")
        except Exception:
            pass

    wb_new.save(output_path)
    return counts


def _count_type(counts: dict, label: str) -> None:
    counts[label] = counts.get(label, 0) + 1


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def redact_excel(input_path: str, output_path: str = None,
               *, manifest_override: str = None,
               auto_gray: bool = False) -> dict:
    """
    统一入口，自动根据扩展名分发到 xlsx 或 xls 处理函数。
    返回各类脱敏统计。
    """
    # 【Issue #94】文件大小上限：超限**拒绝整个文件**（不做部分处理）
    zip_guard.enforce_max_file_size(input_path)
    if output_path is None:
        # R-⑬（v1.3.7，Issue #13-①）：默认输出名统一走文件名脱敏
        stem = redact_filename_stem(Path(input_path).stem)
        output_path = str(Path(input_path).with_name(f"{stem}_脱敏.xlsx"))

    if manifest_override:
        set_agent_decisions_override(manifest_override)
        from common_rules import _get_skip_texts
        skip_texts = _get_skip_texts()
        if skip_texts:
            print(f"[决策] Excel 跳过 {len(skip_texts)} 个 Agent 标记实体的遮盖")

    ext = Path(input_path).suffix.lower()
    counts = {}

    if ext == ".xlsx":
        counts = redact_xlsx(input_path, output_path)
    elif ext == ".xls":
        # .xls 输出仍保存为 .xls（xlwt 不支持 .xlsx 输出）
        xls_output = str(Path(output_path).with_suffix(".xls"))
        counts = redact_xls(input_path, xls_output)
        # 如果用户指定了其他扩展名，复制一份
        if xls_output != output_path:
            shutil.copy2(xls_output, output_path)
    else:
        raise ValueError(f"不支持的文件格式: {ext}（仅支持 .xlsx 和 .xls）")

    total = sum(counts.values())
    print(f"[完成] 共遮盖 {total} 处敏感内容，结果保存至: {output_path}")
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
        print("用法: python3 redact_excel.py <输入文件.xlsx/.xls> [输出文件路径]")
        sys.exit(1)

    input_file = sys.argv[1]
    output_file = sys.argv[2] if len(sys.argv) > 2 else None
    redact_excel(input_file, output_file)


if __name__ == "__main__":
    main()
