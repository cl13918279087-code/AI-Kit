from typing import Optional
#!/usr/bin/env python3
"""
redact_ppt.py - PPT 演示文稿脱敏脚本
支持 .pptx（OOXML）和 .ppt（PowerPoint 97-2003 格式）

处理范围：
  - 幻灯片正文文本、表格、文本框、组合形状
  - 演讲者备注、页眉页脚
  - 嵌入图片中的银行 Logo（基于文件名检测）

依赖: python-pptx（.pptx）、libreoffice（.ppt → .pptx 转换）
安装: pip install python-pptx
"""

import sys
import re
import zipfile
import shutil
import subprocess
import tempfile
import platform
from pathlib import Path
from PIL import Image

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
from common_rules import apply_redactions, apply_redactions_counted, find_libreoffice
from common_rules import apply_redactions_xml_aware
from common_rules import redistribute_paragraph, redact_filename_stem
from common_rules import set_agent_decisions_override, _get_skip_texts
from table_role_detector import process_ppt_slide_xml, collect_table_names
from common_rules import inject_extra_names, clear_extra_names
from workdir import work_dir
import secure_tmp
import zip_guard
import degradation
from html import unescape as _html_unescape
from xml.sax.saxutils import escape as _xml_escape

# 与 redact_excel 同型加固（v1.2.3）：解码 CJK 数字实体，防止工具生成的
# XML 把中文写成 &#NNNNN; 导致规则层漏检（解码 CJK 区段可安全写回明文）
_CJK_ENTITY_RE = re.compile(r'&#(\d{4,6});')

# 提取 `<a:t>` 文本（文档级词频统计用）
_PPT_TEXT_RE = re.compile(r'<a:t(?:\s[^>]*)?>(.*?)</a:t>', re.S)


def _decode_cjk_entities(text: str) -> str:
    def _sub(m: re.Match) -> str:
        code = int(m.group(1))
        if 0x2E80 <= code <= 0x9FFF:
            return chr(code)
        return m.group(0)
    return _CJK_ENTITY_RE.sub(_sub, text)

# ---------------------------------------------------------------------------
# PPT XML 命名空间
# ---------------------------------------------------------------------------
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _tag(ns: str, local: str) -> str:
    return f"{{{ns}}}{local}"


# ---------------------------------------------------------------------------
# .pptx 处理（直接 XML 编辑，保留所有格式）
# ---------------------------------------------------------------------------

def redact_pptx(input_path: str, output_path: str) -> dict:
    """
    处理 .pptx 文件：python-pptx 处理主文本 + ZIP/XML 深层处理。
    策略：先解压修改 XML，再重新打包，完全绕开 python-pptx 保存的格式丢失问题。
    """
    tmp_dir = secure_tmp.mkdtemp_secure("redact_pptx_")
    counts = {}

    try:
        # ① 解压
        with zipfile.ZipFile(input_path, "r") as zf:
            # 【Issue #94】解压前资源保护体检（zip bomb 防护）
            zip_guard.safe_extractall(zf, tmp_dir, config=zip_guard.current_config())

        # ② 处理幻灯片 XML（正文/文本框/形状）
        slides_dir = tmp_dir / "ppt" / "slides"
        if slides_dir.exists():
            # D15（赵辉，第5批，2026-10-09）：预扫所有幻灯片表格，收集角色列姓名
            all_slides_content = ""
            for xml_file in sorted(slides_dir.glob("slide*.xml")):
                all_slides_content += xml_file.read_text("utf-8")
            if all_slides_content:
                names = collect_table_names(all_slides_content)
                if names:
                    inject_extra_names(names)
                    print(f"  [D15] 表格姓名注入 {len(names)} 个 → 全文联动脱敏")
                # Issue #52：注入文档级 CJK 2~3 gram 频次（N-C D 级补漏闸门）
                # ——业务词在全文中反复出现、姓名基本只出现一次，
                #   这一条把「首字恰是姓氏」的常用词挡在 D 级之外。
                try:
                    from name_region_detector import (build_nc_doc_gram,
                                                      set_nc_doc_gram)
                    gram = build_nc_doc_gram(_PPT_TEXT_RE.findall(all_slides_content))
                    set_nc_doc_gram(gram)
                except Exception:
                    pass
            for xml_file in sorted(slides_dir.glob("slide*.xml")):
                c = _process_xml_file(xml_file, f"幻灯片 {xml_file.stem}")
                _merge_counts(counts, c)

        # ③ 处理幻灯片布局
        layouts_dir = tmp_dir / "ppt" / "slideLayouts"
        if layouts_dir.exists():
            for xml_file in sorted(layouts_dir.glob("*.xml")):
                c = _process_xml_file(xml_file, f"布局 {xml_file.stem}")
                _merge_counts(counts, c)

        # ④ 处理母版
        masters_dir = tmp_dir / "ppt" / "slideMasters"
        if masters_dir.exists():
            for xml_file in sorted(masters_dir.glob("*.xml")):
                c = _process_xml_file(xml_file, f"母版 {xml_file.stem}")
                _merge_counts(counts, c)

        # ⑤ 处理备注页
        notes_dir = tmp_dir / "ppt" / "notesSlides"
        if notes_dir.exists():
            for xml_file in sorted(notes_dir.glob("*.xml")):
                c = _process_xml_file(xml_file, f"备注 {xml_file.stem}")
                _merge_counts(counts, c)

        # ⑥ 处理音频/视频文件名（检查是否含敏感词）
        media_dir = tmp_dir / "ppt" / "media"
        if media_dir.exists():
            _process_media_dir(media_dir)

        # ⑦ 处理银行 Logo 图片（文件名含银行相关关键词）
        _redact_bank_logos(tmp_dir / "ppt" / "media")

        # ⑧ 重新打包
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
        try:
            from name_region_detector import clear_nc_doc_gram
            clear_nc_doc_gram()  # Issue #52：清空文档级词频上下文
        except Exception:
            pass
        secure_tmp.unregister(tmp_dir)
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return counts


def _process_xml_file(path: Path, label: str = "") -> dict:
    """
    对单个 XML 文件执行脱敏，返回分类计数。
    v1.2.3：从"按文件数"（{"XML文件": 1}）升级为"按脱敏处数"，
    与 redact_word/redact_pdf 口径一致（每处替换 +1）。
    R-⑥（v1.3.3，Issue #10-A）：新增 <a:p> 段落级通道——PPT 与 Word 一样
    会把一句话拆进多个 <a:t> run（"2017"+"年"+"3"+"月"、"…、黎"+"萍、方"+"培培、"），
    per-run 处理漏掉跨 run 实体。先做段落级拼接脱敏+差异回写，
    再做整文件级兜底（占位符幂等）。
    """
    try:
        content = path.read_text("utf-8")
        content = _decode_cjk_entities(content)
        original = content

        # N-A 层（Issue #16 REQ-NAME-001）：表格角色列批量脱敏
        # 在段落级处理之前执行，避免姓名枚举层在表格单元格内重复处理
        table_redacted, table_count = process_ppt_slide_xml(content)
        counts: dict = {}
        if table_count > 0:
            counts["姓名"] = counts.get("姓名", 0) + table_count
            content = table_redacted

        # 段落级通道（跨 run 拼接）
        content = _process_paragraph_level(content, counts)

        # 整文件级兜底（占位符幂等；覆盖非 <a:p> 区域）
        # P0：XML 感知——只替换文本节点，标签与属性原样保留。
        # 否则 XML 属性名（如 spd="slow" 的 spd）会命中脱敏规则，
        # 产出非法 XML，产物 PPTX 无法打开（实测平安信用卡 PPTX 12 处损坏）。
        redacted, c2 = apply_redactions_xml_aware(content)
        _merge_counts(counts, c2)

        if redacted != original:
            path.write_text(redacted, "utf-8")
            print(f"  [更新] {label or path.name}")
            return counts
    except Exception as e:
        print(f"  [警告] 处理 {label or path.name} 出错: {e}", file=sys.stderr)
    return {}


_A_P_RE = re.compile(r"<a:p>.*?</a:p>", re.S)
_A_T_RE = re.compile(r"(<a:t(?:\s[^>]*)?>)(.*?)(</a:t>)", re.S)


def _process_paragraph_level(content: str, counts: dict) -> str:
    """R-⑥：对每个 <a:p> 段落拼接 <a:t> 文本 → 整段脱敏 → 差异回写各 run。"""

    def _fix_block(m: re.Match) -> str:
        block = m.group(0)
        ats = list(_A_T_RE.finditer(block))
        if not ats:
            return block
        texts = [_html_unescape(a.group(2)) for a in ats]
        joined = "".join(texts)
        if not joined.strip():
            return block
        redacted, c = apply_redactions_counted(joined)
        if redacted == joined:
            return block
        for k, v in c.items():
            counts[k] = counts.get(k, 0) + v
        new_texts = redistribute_paragraph(texts, redacted)
        out = []
        last = 0
        for a, nt in zip(ats, new_texts):
            out.append(block[last:a.start()])
            out.append(a.group(1) + _xml_escape(nt) + a.group(3))
            last = a.end()
        out.append(block[last:])
        return "".join(out)

    return _A_P_RE.sub(_fix_block, content)


def _merge_counts(base: dict, new: dict) -> None:
    for k, v in new.items():
        base[k] = base.get(k, 0) + v


def _process_media_dir(media_dir: Path) -> None:
    """检查媒体文件名是否含敏感词，含敏感词则重命名为脱敏名"""
    for f in media_dir.iterdir():
        name = f.name
        redacted = name
        # 对文件名中的中文关键词脱敏（保留扩展名）
        stem = f.stem
        ext = f.suffix
        redacted_stem = apply_redactions(stem)
        if redacted_stem != stem:
            new_path = f.with_name(f"{redacted_stem}{ext}")
            f.rename(new_path)
            print(f"  [媒体重命名] {stem}{ext} → {redacted_stem}{ext}")


def _mosaic_image(img_path: Path, quality: int = 8) -> None:
    """将图片原地马赛克处理（缩小→放大）"""
    from PIL import Image
    img = Image.open(img_path).convert("RGB")
    small = img.resize(
        (max(1, img.width // quality), max(1, img.height // quality)),
        Image.NEAREST,
    )
    big = small.resize(img.size, Image.NEAREST)
    big.save(img_path)


def _is_logo_image(img: Image.Image) -> bool:
    """
    基于图片统计特征判断是否为 Logo/文字型图片。
    特征：颜色数少（<300）、高宽比特殊（横条/小图）、边缘弱
    """
    import io
    w, h = img.size
    # 横条型（宽>300，高<200，宽高比>3）→ 典型 Banner/Header Logo
    if w > 300 and h < 200 and w / max(h, 1) > 3:
        return True
    # 颜色数少 + 尺寸小（<300x300）
    pixels = list(img.convert("L").getdata())
    unique_colors = len(set(pixels))
    if unique_colors < 300 and w < 1000 and h < 300:
        return True
    return False


def _redact_bank_logos(media_dir: Path) -> None:
    """
    检测并遮盖银行 Logo 图片。
    策略：结合文件名关键词检测 + 图片统计特征（颜色数/尺寸）双重判断。
    """
    if not media_dir.exists():
        return

    from PIL import Image

    sensitive_keywords = ["bank", "logo", "银行", "brand"]
    blurred = []
    skipped = []

    for img_file in media_dir.iterdir():
        name_lower = img_file.name.lower()

        # 策略1：文件名含敏感关键词 → 直接模糊
        if any(k in name_lower for k in sensitive_keywords):
            try:
                _mosaic_image(img_file)
                blurred.append(img_file.name)
                print(f"  [Logo遮盖-文件名] {img_file.name}")
                continue
            except Exception as e:
                print(f"  [警告] {img_file.name}: {e}")

        # 策略2：图片统计特征判断（颜色数少/横条型）
        try:
            img = Image.open(img_file)
            if _is_logo_image(img):
                _mosaic_image(img_file)
                blurred.append(img_file.name)
                print(f"  [Logo遮盖-特征分析] {img_file.name}: {img.size}")
            else:
                skipped.append(img_file.name)
        except Exception as e:
            print(f"  [警告] 无法分析图片 {img_file.name}: {e}")

    if blurred:
        print(f"  [Logo处理] 模糊 {len(blurred)} 个，保留原图 {len(skipped)} 个")


# ---------------------------------------------------------------------------
# .ppt 处理（转换为 .pptx 后处理）
# ---------------------------------------------------------------------------

def _find_converter() -> Optional[str]:
    """查找可用的 PPT 转换工具。

    R-⑪（v1.3.5，响应 Issue #11）：LibreOffice 查找逻辑上移
    common_rules.find_libreoffice() 供 DOCX/PPTX 通道共用（同 redact_word），
    Windows PowerPoint COM 分支保持不变。
    """
    # LibreOffice（跨平台）
    soffice = find_libreoffice()
    if soffice:
        return soffice

    # Windows PowerPoint COM（需要在 Windows 上）
    if platform.system() == "Windows":
        return "powershell"

    return None


def redact_ppt_to_pptx(input_path: str, output_pptx: str) -> dict:
    """将 .ppt 转换为 .pptx（使用 LibreOffice）后处理"""
    converter = _find_converter()
    if converter in ("soffice", "libreoffice"):
        tmp_dir = secure_tmp.mkdtemp_secure("ppt_convert_")
        try:
            result = subprocess.run(
                [
                    converter,
                    # R-⑪连带加固（v1.3.5）：独立用户 profile，规避 GUI 实例
                    # 占用/系统 profile 损坏导致的偶发转换失败（同 redact_word）
                    "-env:UserInstallation=" + (tmp_dir / "lo_profile").as_uri(),
                    "--headless",
                    "--convert-to", "pptx",
                    "--outdir", str(tmp_dir),
                    str(Path(input_path).resolve()),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if result.returncode != 0:
                print(f"  [警告] LibreOffice 转换失败: {result.stderr[:200]}")
                raise RuntimeError("conversion failed")
            # 找到生成的 pptx 文件
            converted = next(tmp_dir.glob("*.pptx"), None)
            if converted is None:
                raise RuntimeError("no output file found")
            shutil.copy2(converted, output_pptx)
        finally:
            secure_tmp.unregister(tmp_dir)
            shutil.rmtree(tmp_dir, ignore_errors=True)
    else:
        # 无转换工具时直接复制（无法处理内容）
        print("  [警告] 未找到 LibreOffice，无法转换 .ppt 文件，内容跳过处理")
        shutil.copy2(input_path, output_pptx)
        # 【审计链 P0-3】跳过内容处理属 critical 级降级：
        # 产物等于原文件，内容未脱敏，须人工处理并在审计链留痕。
        degradation.record(
            "ppt_converter", degradation.LEVEL_CRITICAL,
            detail="未找到 LibreOffice，.ppt 内容未处理",
            note="产物等同原文件，内容未经脱敏，须人工处理",
        )
    return {}


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------

def redact_ppt(input_path: str, output_path: str = None,
              *, manifest_override: str = None,
              auto_gray: bool = False) -> dict:
    """自动根据扩展名分发处理，返回脱敏统计"""
    # 【Issue #94】文件大小上限：超限**拒绝整个文件**（不做部分处理）
    zip_guard.enforce_max_file_size(input_path)
    if output_path is None:
        # R-⑬（v1.3.7，Issue #13-①）：默认输出名统一走文件名脱敏
        stem = redact_filename_stem(Path(input_path).stem)
        output_path = str(Path(input_path).with_name(f"{stem}_脱敏.pptx"))
    if manifest_override:
        set_agent_decisions_override(manifest_override)
        skip_texts = _get_skip_texts()
        if skip_texts:
            print(f"[决策] PPT 跳过 {len(skip_texts)} 个 Agent 标记实体的遮盖")

    ext = Path(input_path).suffix.lower()
    counts = {}

    if ext == ".pptx":
        counts = redact_pptx(input_path, output_path)
    elif ext == ".ppt":
        # .ppt 转换为 .pptx 再处理
        # 【合规】转换中间产物落受控工作目录（0700/0600）
        tmp_pptx = str(work_dir(str(Path(output_path).resolve().parent))
                       / f"_tmp_{Path(input_path).stem}.pptx")
        redact_ppt_to_pptx(input_path, tmp_pptx)
        counts = redact_pptx(tmp_pptx, output_path)
        Path(tmp_pptx).unlink(missing_ok=True)
    else:
        raise ValueError(f"不支持的文件格式: {ext}（仅支持 .pptx 和 .ppt）")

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
        print("用法: python3 redact_ppt.py <输入文件.pptx/.ppt> [输出文件路径]")
        sys.exit(1)

    input_file = sys.argv[1]
    output_file = sys.argv[2] if len(sys.argv) > 2 else None
    redact_ppt(input_file, output_file)


if __name__ == "__main__":
    main()
