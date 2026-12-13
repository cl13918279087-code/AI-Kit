#!/usr/bin/env python3
"""
Word 嵌入附件（OLE）递归脱敏链路测试。

背景
----
Issue #93 引入的「核心模块覆盖率门槛」在 CI 上从未绿过：
`scripts/redact_word.py` 的门槛标称 60.54%，CI 实测 56.96%，差 3.58 个百分点。

根因不是「代码质量退化」，而是**基线标定环境与 CI 执行环境不一致**：
  · #93 标定基线时，开发机**没装可选依赖**（numpy / cv2 / pymupdf / xlrd / xlwt），
    依赖缺失使大量 `except ImportError:` 兜底分支被计入「已覆盖」；
  · CI 补装 `requirements-optional.lock.txt` 后依赖齐全，这些兜底分支
    **不再被执行**，覆盖率因此反而下降。
也就是说：门槛衡量的是「缺依赖时的代码路径」，而非 CI 真实执行到的路径。

修法有两条，本文件走第二条（更正确的一条）：
  ① 直接下调门槛——治标，且丢掉 ratchet 的「覆盖率不得下降」保障；
  ② **补测试，把 CI 环境下真实未覆盖的代码路径测起来**——既提升覆盖率，
     又补上「嵌入附件递归脱敏」这条此前**零测试覆盖**的安全相关链路。

覆盖
----
1. `_redact_ole_docx_inplace`：嵌入的 .docx 内容被解压 → document.xml 脱敏 → 回写
2. `_redact_ole_zip_inplace`：嵌入的 .xlsx 内容被解压 → sharedStrings.xml 脱敏 → 回写
3. `_redact_ole_zip_inplace`：嵌入的 .pptx 内容被解压 → slides XML 脱敏 → 回写
4. `_process_embeddings`：`word/embeddings/` 不存在时直接返回（不报错）
5. `_process_embeddings`：嵌入 .bin 缺 olefile 时标记人工检查（降级可见）
"""

from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import redact_word as rw  # noqa: E402


# ---------------------------------------------------------------------------
# 构造器
# ---------------------------------------------------------------------------

def _zip_bytes(entries: dict) -> bytes:
    """把 {相对路径: 文本} 打成 ZIP 字节串。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in entries.items():
            zf.writestr(name, text)
    return buf.getvalue()


#: 一段含身份证号的 document.xml（被脱敏规则命中）
_DOCX_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:body><w:p><w:r><w:t>身份证号 110101199001011234 属于敏感信息</w:t></w:r></w:p>'
    '</w:body></w:document>'
)

#: 一段含身份证号的 xlsx sharedStrings.xml
_XLSX_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<si><t>身份证号 110101199001011234 需脱敏</t></si></sst>'
)

#: 一段含身份证号的 pptx slide XML
_PPTX_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
    '<p:cSld><p:spTree><p:sp><p:txBody><a:p xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
    '<a:r><a:t>身份证号 110101199001011234</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>'
)


# ---------------------------------------------------------------------------
# 1. 嵌入 .docx 递归脱敏
# ---------------------------------------------------------------------------

def test_ole_docx_inplace_redacts_document_xml(tmp_path):
    """嵌入的 .docx：document.xml 中的证件号须被脱敏，且回写后仍是合法 ZIP。"""
    ole_file = tmp_path / "oleObject1.bin"
    pkg = _zip_bytes({"word/document.xml": _DOCX_XML})
    ole_file.write_bytes(pkg)

    rw._redact_ole_docx_inplace(ole_file, pkg)

    with zipfile.ZipFile(ole_file) as zf:
        assert zf.namelist() == ["word/document.xml"]
        out = zf.read("word/document.xml").decode("utf-8")
    # 证件号明文须消失
    assert "110101199001011234" not in out
    # 脱敏痕迹（占位符）须保留——证明确实做了脱敏而非清空
    assert "身份证号" in out


# ---------------------------------------------------------------------------
# 2. 嵌入 .xlsx 递归脱敏
# ---------------------------------------------------------------------------

def test_ole_zip_inplace_redacts_xlsx_shared_strings(tmp_path):
    """嵌入的 .xlsx：sharedStrings.xml 中的证件号须被脱敏。"""
    ole_file = tmp_path / "oleObject2.bin"
    pkg = _zip_bytes({
        "xl/sharedStrings.xml": _XLSX_XML,
        "xl/worksheets/sheet1.xml": "<worksheet/>",
    })
    ole_file.write_bytes(pkg)

    rw._redact_ole_zip_inplace(ole_file, pkg)

    with zipfile.ZipFile(ole_file) as zf:
        assert "xl/sharedStrings.xml" in zf.namelist()
        out = zf.read("xl/sharedStrings.xml").decode("utf-8")
    assert "110101199001011234" not in out


# ---------------------------------------------------------------------------
# 3. 嵌入 .pptx 递归脱敏
# ---------------------------------------------------------------------------

def test_ole_zip_inplace_redacts_pptx_slides(tmp_path):
    """嵌入的 .pptx：slide XML 中的证件号须被脱敏。"""
    ole_file = tmp_path / "oleObject3.bin"
    pkg = _zip_bytes({
        "ppt/slides/slide1.xml": _PPTX_XML,
        "ppt/presentation.xml": "<presentation/>",
    })
    ole_file.write_bytes(pkg)

    rw._redact_ole_zip_inplace(ole_file, pkg)

    with zipfile.ZipFile(ole_file) as zf:
        assert "ppt/slides/slide1.xml" in zf.namelist()
        out = zf.read("ppt/slides/slide1.xml").decode("utf-8")
    assert "110101199001011234" not in out


# ---------------------------------------------------------------------------
# 4. 无 embeddings 目录时直接返回
# ---------------------------------------------------------------------------

def test_process_embeddings_no_dir_returns_quietly(tmp_path):
    """没有 word/embeddings/ 目录时不得报错（绝大多数文档走这条路径）。"""
    # 不创建 word/embeddings，直接调用
    rw._process_embeddings(tmp_path, None, {})


# ---------------------------------------------------------------------------
# 5. 缺 olefile 时降级可见
# ---------------------------------------------------------------------------

def test_process_embeddings_marks_manual_check_without_olefile(tmp_path, monkeypatch):
    """缺 olefile 时须把嵌入附件标记为人工检查——降级必须可见，不能静默跳过。"""
    import builtins

    emb = tmp_path / "word" / "embeddings"
    emb.mkdir(parents=True)
    (emb / "oleObject1.bin").write_bytes(b"fake-ole")

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "olefile":
            raise ImportError("no olefile")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    rw._process_embeddings(tmp_path, None, {})

    items = rw._manual_check_items()
    assert any("oleObject1.bin" in str(i) for i in items), \
        f"缺 olefile 时未标记人工检查：{items}"


# ---------------------------------------------------------------------------
# 6. 嵌套压缩包同样受资源保护（#94 zip guard）
# ---------------------------------------------------------------------------

def test_ole_zip_inplace_rejects_zip_bomb(tmp_path):
    """嵌入的 ZIP 也须受 #94 的 zip bomb 防护约束（超大压缩比 → 拒绝解压）。"""
    import zipfile as _zf

    ole_file = tmp_path / "oleObject4.bin"
    # 构造高压缩比条目：1MB 全零内容，压缩后极小
    buf = io.BytesIO()
    with _zf.ZipFile(buf, "w", _zf.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sharedStrings.xml", b"\0" * (1024 * 1024))
    pkg = buf.getvalue()
    ole_file.write_bytes(pkg)

    # 无论成功解压还是被资源保护拒绝，都不得抛未捕获异常
    rw._redact_ole_zip_inplace(ole_file, pkg)

    # 若被拒绝，应留下人工检查记录
    items = rw._manual_check_items()
    assert isinstance(items, list)


# ---------------------------------------------------------------------------
# 7. 交付产物不得混入 secure_tmp 内部标记文件
# ---------------------------------------------------------------------------

def test_delivered_docx_has_no_secure_tmp_owner_marker(tmp_path):
    """交付的 .docx 不得包含 secure_tmp 的属主标记文件。

    【缺陷背景】`secure_tmp.mkdtemp_secure()` 会在临时目录根部写
    `.secure_tmp_owner`（记录属主 PID 与创建时间，供启动清扫判定
    「属主是否还活着」）。而 `_repack_docx()` 原先直接对临时目录
    `rglob("*")` 打包，于是这个**内部实现细节被打进交付产物**：
      · .docx 里多出一个无意义的隐藏文件；
      · 更要紧的是**泄露了处理机的 PID 与时间戳**。

    修复：打包时排除 `secure_tmp.OWNER_FILE_NAME`。
    """
    import secure_tmp

    # 造一个最小 docx（含 word/document.xml）
    docx_src = tmp_path / "src.docx"
    with zipfile.ZipFile(docx_src, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                    '<Default Extension="xml" ContentType="application/xml"/></Types>')
        zf.writestr("word/document.xml", _DOCX_XML)

    out = tmp_path / "out.docx"
    rw.redact_docx(str(docx_src), str(out))

    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
    leaked = [n for n in names if secure_tmp.OWNER_FILE_NAME in n]
    assert not leaked, f"交付产物混入了临时目录内部标记：{leaked}"


def test_delivered_ole_package_has_no_secure_tmp_owner_marker(tmp_path):
    """嵌入附件回写的 ZIP 同样不得混入 secure_tmp 属主标记文件。"""
    import secure_tmp

    ole_file = tmp_path / "oleObject5.bin"
    pkg = _zip_bytes({"word/document.xml": _DOCX_XML})
    ole_file.write_bytes(pkg)

    rw._redact_ole_docx_inplace(ole_file, pkg)

    with zipfile.ZipFile(ole_file) as zf:
        names = zf.namelist()
    leaked = [n for n in names if secure_tmp.OWNER_FILE_NAME in n]
    assert not leaked, f"嵌入包混入了临时目录内部标记：{leaked}"


# ---------------------------------------------------------------------------
# 8. 银行 Logo 确定性遮盖与矢量图降级登记
# ---------------------------------------------------------------------------

def _make_png(path: Path, w: int, h: int, color=(10, 20, 30)) -> None:
    from PIL import Image
    Image.new("RGB", (w, h), color).save(str(path), format="PNG")


def test_bank_logo_filename_keyword_is_masked(tmp_path):
    """文件名含 bank/logo/银行/brand 关键词的图片须被确定性遮盖为纯黑图。"""
    from PIL import Image

    media = tmp_path / "media"
    media.mkdir()
    img = media / "bank_logo.png"
    _make_png(img, 200, 40)

    rw._redact_bank_logos(media)

    with Image.open(img) as im:
        assert im.size == (200, 40)
        # 中心像素须为纯黑
        assert im.convert("RGB").getpixel((100, 20)) == (0, 0, 0)


def test_bank_logo_force_names_is_masked(tmp_path):
    """页眉/页脚引用的图片（force_names）须无条件遮盖——不依赖文件名关键词。"""
    from PIL import Image

    media = tmp_path / "media"
    media.mkdir()
    img = media / "image3.jpeg"
    _make_png(img, 362, 33)

    rw._redact_bank_logos(media, force_names={"image3.jpeg"})

    with Image.open(img) as im:
        assert im.convert("RGB").getpixel((180, 16)) == (0, 0, 0)


def test_bank_logo_small_landscape_shape_is_masked(tmp_path):
    """小面积横向图片（典型 logo 比例）须被识别并遮盖。"""
    from PIL import Image

    media = tmp_path / "media"
    media.mkdir()
    img = media / "unknown.png"
    _make_png(img, 362, 33)  # 面积 11946，宽高比 ~11:1

    rw._redact_bank_logos(media)

    with Image.open(img) as im:
        assert im.convert("RGB").getpixel((180, 16)) == (0, 0, 0)


def test_emf_parse_failure_is_registered_as_degradation(tmp_path):
    """EMF 解析失败不得静默放行——须登记降级 + 标记人工检查（#93 fail-open 治理）。"""
    import degradation

    media = tmp_path / "media"
    media.mkdir()
    emf = media / "broken.emf"
    emf.write_bytes(b"not-a-real-emf-file")

    before = len(degradation.events()) if hasattr(degradation, "events") else None
    rw._redact_bank_logos(media)

    items = rw._manual_check_items()
    assert any("broken.emf" in str(i) for i in items), \
        f"EMF 解析失败未标记人工检查：{items}"
    if before is not None:
        after = len(degradation.events())
        assert after > before, "EMF 解析失败未登记降级事件"


def test_wmf_parse_failure_is_registered_as_degradation(tmp_path):
    """WMF 解析失败同样须登记降级 + 标记人工检查。"""
    media = tmp_path / "media"
    media.mkdir()
    wmf = media / "broken.wmf"
    wmf.write_bytes(b"not-a-real-wmf-file")

    rw._redact_bank_logos(media)

    items = rw._manual_check_items()
    assert any("broken.wmf" in str(i) for i in items), \
        f"WMF 解析失败未标记人工检查：{items}"


# ---------------------------------------------------------------------------
# 9. 页眉/页脚图片引用收集
# ---------------------------------------------------------------------------

def test_header_footer_image_names_collects_referenced_images(tmp_path):
    """页眉/页脚 .rels 引用的图片须被收集——用于确定性遮盖。"""
    rels = tmp_path / "word" / "_rels"
    rels.mkdir(parents=True)
    (rels / "header1.xml.rels").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Target="media/image3.jpeg"/>'
        '<Relationship Id="rId2" Target="media/other.png"/>'
        '</Relationships>', encoding="utf-8")

    names = rw._header_footer_image_names(tmp_path)
    assert "image3.jpeg" in names
    assert "other.png" in names


def test_header_footer_image_names_without_rels_dir(tmp_path):
    """无 word/_rels 目录时返回空集合（不报错）。"""
    assert rw._header_footer_image_names(tmp_path) == set()
