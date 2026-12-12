#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# manifest.py - 脱敏清单与报告生成
# doc-redact-project / v1.0.0
# ---------------------------------------------------------------------------

from __future__ import annotations

import json
import os
import time
import hashlib
from dataclasses import dataclass, field, asdict
from typing import List, Optional, Dict, Any
from pathlib import Path


# ---------------------------------------------------------------------------
# 清单密级分级（Issue #85：清单 JSON 明文留存原始敏感值 = 二次泄露）
# ---------------------------------------------------------------------------
# 【问题】
#   `save_json()` 对实体直接 `asdict()` 落盘，`text`（原始身份证/姓名）与
#   `evidence`（上下文字符串）以**明文**写入 `<输出件>_manifest.json`，
#   且与脱敏件同目录、同前缀。脱敏件干净，清单却是一份原始数据完整副本——
#   运维"脱敏件 + 清单"打包回传 / 目录共享 / 备份采集时等于把原件再外发一次。
#
# 【口径】
#   1. 三档密级：
#        summary —— 仅统计（类别计数 / 总量 / 降级条数），**不含任何实体明细**；
#        masked  —— **默认**。实体原文遮罩 + sha256(原值)[:8] 指纹，
#                   可关联同一敏感值、不可还原；
#        full    —— 仅显式指定时使用（受控区），落盘强制 0600。
#   2. `evidence` / `context` 等**上下文**字段在任何非 full 档位一律不落原文
#      （上下文可能夹带证件号等明文）。
#   3. 所有档位落盘权限 0600（清单密级等同原件，见 references/redaction_spec.md）。
#   4. 指纹用 sha256 前 8 位十六进制——**不含原文**，仅用于审计关联。
# ---------------------------------------------------------------------------

MANIFEST_LEVELS = ("summary", "masked", "full")

#: 默认密级（masked）：既有可审计性，又不留明文
DEFAULT_MANIFEST_LEVEL = "masked"


def mask_value(text: str) -> str:
    """实体原文遮罩：保留少量首字符 + 长度占位 + sha256 指纹。

    例：'张三' → '张****#3a7f1b2c'；'110101199001011234' → '11******************#8f2c…'
    不可还原原文，但同一敏感值多次出现时指纹一致，可用于审计关联。
    """
    if not text:
        return ""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    keep = 1 if len(text) <= 4 else 2
    stars = max(4, len(text) - keep)
    return f"{text[:keep]}{'*' * stars}#{digest}"


def mask_context(text: str) -> str:
    """上下文字段遮罩：只保留指纹，不保留任何片段。

    上下文（evidence/context）常夹带证件号、手机号等明文，
    遮罩首字符不足以消除泄露风险，故非 full 档位一律只留指纹。
    """
    if not text:
        return ""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return f"[masked#{digest}]"


@dataclass
class SensitiveEntity:
    """检测到的敏感实体"""
    text: str                          # 原始文本
    replacement: str                   # 替换结果
    category: str                      # 敏感类型
    confidence: float = 0.80           # 置信度 0-1
    source: str = "regex"              # 来源：regex / llm / role_word
    evidence: str = ""                 # 证据/上下文
    page: Optional[int] = None         # 页码（如有）
    line: Optional[int] = None         # 行号（如有）
    # Issue #22：LLM 返回的字符偏移，支持位置级精确对齐
    start: Optional[int] = None
    end: Optional[int] = None


@dataclass
class ImageSensitiveItem:
    """图片中的敏感项"""
    text: str
    replacement: str
    bbox: tuple           # (x1, y1, x2, y2)
    method: str           # mosaic / blur / black
    page: Optional[int] = None


@dataclass
class UnresolvedItem:
    """无法自动处理的项（需人工确认）"""
    text: str
    context: str          # 上下文
    reason: str           # 无法处理原因
    page: Optional[int] = None


@dataclass
class RejectedItem:
    """被判定为误报的项"""
    text: str
    reject_reason: str
    confidence: float = 0.0
    source: str = ""


@dataclass
class Location:
    """位置信息"""
    page: Optional[int] = None
    paragraph: Optional[int] = None
    line: Optional[int] = None
    xpath: Optional[str] = None


class RedactionManifest:
    """
    脱敏清单主类
    收集所有检测到的敏感项，生成报告

    【Issue #85：清单密级】
      清单默认 **masked** 档：实体原文/上下文一律遮罩 + 指纹，
      JSON 落盘权限 0600。需要明文时显式 `level="full"`（受控区）。
    """

    def __init__(self, filename: str = "", level: str = DEFAULT_MANIFEST_LEVEL):
        self.filename = filename
        self.manifest_level = level if level in MANIFEST_LEVELS else DEFAULT_MANIFEST_LEVEL
        self.created_at = time.strftime("%Y-%m-%d %H:%M:%S")
        # ---- 追溯三元组（Issue #92）----
        # 清单须能回答"这份报告是谁、用哪版规则、什么配置产出的"：
        #   ruleset_version —— 规则集语义版本（config 内显式字段）
        #   config_sha256  —— 合并后配置的规范化指纹
        #   git_commit     —— 产出该报告的代码提交 SHA
        # 取不到时填 "unknown"，**不阻塞**脱敏（但 doctor 会报出）。
        self.ruleset_version = "unknown"
        self.config_sha256 = "unknown"
        self.git_commit = "unknown"
        self.schema_version = "unknown"
        try:
            import build_info
            _trace = build_info.trace_block()
            self.ruleset_version = _trace.get("ruleset_version", "unknown")
            self.config_sha256 = _trace.get("config_sha256", "unknown")
            self.git_commit = _trace.get("git_commit", "unknown")
            self.schema_version = _trace.get("schema_version", "unknown")
        except Exception:  # noqa: BLE001 —— 追溯信息缺失不得阻断脱敏
            pass
        self.entities: List[SensitiveEntity] = []
        self.image_items: List[ImageSensitiveItem] = []
        self.unresolved: List[UnresolvedItem] = []
        self.rejected: List[RejectedItem] = []
        # Issue #54 D1：裁决记录随 manifest.json 归档（合规留痕）
        # 每条形如 {"text": ..., "decision": "skip|redact", "reason": ...,
        #           "confidence": ..., "category": ..., "source": ..., "channel": ...}
        self.decisions: List[Dict[str, Any]] = []
        self.stats: Dict[str, int] = {}
        self.total_characters = 0
        self.redacted_characters = 0
        self.file_size = 0
        self.llm_calls = 0
        # ---- 合规审计字段（Issue P0-1 / P1-2：LLM 出网与最小化留痕）----
        # 只记计数与策略指纹，**不记任何原文**
        self.llm_enabled = False
        self.llm_chars_sent = 0
        self.llm_pre_redacted = False
        self.llm_masked_chars = 0
        self.llm_masked_spans = 0
        self.llm_egress_policy = ""
        # 【Issue #87】出口审计字段（网络元数据，不含文档内容）
        self.llm_egress_host = ""
        self.llm_egress_resolved_ips: List[str] = []
        self.llm_egress_redirect_blocked = 0
        # ---- 降级事件（架构评审 P0-3：降级标记贯通审计链）----
        # 记录「有降级但产物仍成功」的失真风险，供审计追溯。
        # 只记组件名/级别/原因/复核提示，**不含任何文档原文**。
        self.degradations: List[Dict[str, Any]] = []

    def add_degradation(self, event: Dict[str, Any]) -> None:
        """登记一条降级事件（P0-3）。

        降级事件 = 产物已生成，但保真度下降或内容可能缺失/失真，
        必须在 manifest / 报告 / 退出码三处可见，避免「静默失真」。
        """
        if isinstance(event, dict):
            self.degradations.append({
                "component": str(event.get("component", "")),
                "level": str(event.get("level", "info")),
                "detail": str(event.get("detail", "")),
                "note": str(event.get("note", "")),
            })

    def add_degradations(self, events) -> None:
        for e in events or []:
            self.add_degradation(e)

    def add_entity(self, entity: SensitiveEntity) -> None:
        self.entities.append(entity)

    def add_image_item(self, item: ImageSensitiveItem) -> None:
        self.image_items.append(item)

    def add_unresolved(self, item: UnresolvedItem) -> None:
        self.unresolved.append(item)

    def add_rejected(self, item: RejectedItem) -> None:
        self.rejected.append(item)

    def add_decision(self, decision: Dict[str, Any]) -> None:
        """登记一条裁决记录（Issue #54 D1）。

        裁决记录用于合规留痕：谁（自动/Agent）、对哪个实体、判了什么。
        """
        self.decisions.append(dict(decision))

    def add_decisions(self, decisions) -> None:
        for d in decisions or []:
            if isinstance(d, dict):
                self.add_decision(d)

    def set_stats(self, **kwargs) -> None:
        self.stats.update(kwargs)

    def finalize(self) -> None:
        """汇总统计"""
        cat_count: Dict[str, int] = {}
        for e in self.entities:
            cat_count[e.category] = cat_count.get(e.category, 0) + 1
        for item in self.image_items:
            cat_count["图片脱敏"] = cat_count.get("图片脱敏", 0) + 1
        self.stats["categories"] = cat_count
        self.stats["total_entities"] = len(self.entities)
        self.stats["total_image_items"] = len(self.image_items)
        self.stats["total_unresolved"] = len(self.unresolved)
        self.stats["total_rejected"] = len(self.rejected)

    def to_dict(self, level: Optional[str] = None) -> Dict[str, Any]:
        """序列化清单。

        【Issue #85】按密级输出：
          · summary —— 仅统计，无任何实体明细；
          · masked  —— **默认**，实体原文/上下文遮罩 + 指纹；
          · full    —— 明文（仅显式指定，受控区使用）。
        """
        lvl = level if level in MANIFEST_LEVELS else self.manifest_level
        # 统计口径与明细一致：任何档位都带完整计数
        self.finalize()
        data: Dict[str, Any] = {
            "filename": self.filename,
            "created_at": self.created_at,
            # 清单密级随产物落盘，便于审计判断该文件是否含明文
            "manifest_level": lvl,
            # 清单密级等同原件（references/redaction_spec.md）
            "classification": "SENSITIVE-EQUIVALENT",
            # ---- 追溯三元组（Issue #92）----
            # 回答"这份报告是谁、用哪版规则、什么配置产出的"
            "ruleset_version": self.ruleset_version,
            "config_sha256": self.config_sha256,
            "git_commit": self.git_commit,
            "schema_version": self.schema_version,
            "stats": self.stats,
            "total_characters": self.total_characters,
            "redacted_characters": self.redacted_characters,
            "file_size": self.file_size,
            "llm_calls": self.llm_calls,
            "llm_audit": {
                "enabled": bool(self.llm_enabled),
                "chars_sent": int(self.llm_chars_sent),
                "pre_redacted": bool(self.llm_pre_redacted),
                "masked_chars": int(self.llm_masked_chars),
                "masked_spans": int(self.llm_masked_spans),
                "egress_policy": self.llm_egress_policy,
                # 【Issue #87】出口审计：最终出口 host + 解析 IP 摘要 +
                # 被拦截的重定向次数（只含网络元数据，不含文档内容）
                "egress_host": self.llm_egress_host,
                "egress_resolved_ips": list(self.llm_egress_resolved_ips),
                "egress_redirect_blocked": int(self.llm_egress_redirect_blocked),
            },
            "degradations": {
                "count": len(self.degradations),
                "items": [dict(d) for d in self.degradations],
            },
        }

        if lvl == "summary":
            # 仅统计档：连实体明细都不落盘
            data["entities"] = []
            data["image_items"] = []
            data["unresolved"] = []
            data["rejected"] = []
            data["decisions"] = []
            return data

        if lvl == "full":
            data["entities"] = [asdict(e) for e in self.entities]
            data["image_items"] = [asdict(i) for i in self.image_items]
            data["unresolved"] = [asdict(u) for u in self.unresolved]
            data["rejected"] = [asdict(r) for r in self.rejected]
            data["decisions"] = [dict(d) for d in self.decisions]
            return data

        # masked（默认）：原文遮罩 + 指纹；上下文只留指纹
        entities = []
        for e in self.entities:
            d = asdict(e)
            d["text"] = mask_value(e.text)
            if e.evidence:
                d["evidence"] = mask_context(e.evidence)
            entities.append(d)
        data["entities"] = entities

        image_items = []
        for i in self.image_items:
            d = asdict(i)
            d["text"] = mask_value(i.text)
            image_items.append(d)
        data["image_items"] = image_items

        unresolved = []
        for u in self.unresolved:
            d = asdict(u)
            d["text"] = mask_value(u.text)
            d["context"] = mask_context(u.context)
            unresolved.append(d)
        data["unresolved"] = unresolved

        rejected = []
        for r in self.rejected:
            d = asdict(r)
            d["text"] = mask_value(r.text)
            rejected.append(d)
        data["rejected"] = rejected

        decisions = []
        for dec in self.decisions:
            d = dict(dec)
            if d.get("text"):
                raw = str(d.get("text"))
                d["text"] = mask_value(raw)
                # 全长指纹：同一敏感值的多次裁决可精确关联，
                # 且不泄露原文（8 位短指纹存在碰撞可能，长度不足时补齐）
                d["text_sha256"] = hashlib.sha256(
                    raw.encode("utf-8")).hexdigest()
            decisions.append(d)
        data["decisions"] = decisions
        return data

    def to_markdown(self, level: Optional[str] = None) -> str:
        """生成 Markdown 格式报告。

        【Issue #85】与 `to_dict()` **同密级口径**：
          · masked（默认）—— 实体原文遮罩 + 指纹；
          · full —— 落明文原文（受控区）；
          · summary —— 不出实体明细章节。
        此前 Markdown 无视密级、恒为遮罩，导致 full 档下 JSON 落明文而
        Markdown 仍遮罩——两条出口口径不一致（与 issue 原文 §3 的抱怨同型）。
        """
        lvl = level if level in MANIFEST_LEVELS else self.manifest_level
        if lvl == "full":
            return self._to_markdown_full()
        return self._to_markdown_masked(with_details=(lvl != "summary"))

    def _to_markdown_masked(self, with_details: bool = True) -> str:
        """生成 Markdown 格式报告（遮罩口径）

        `with_details=False` 时省略实体/未决/误报/裁决四个明细章节，
        对应 summary 档「仅统计」语义（与 to_dict 的 summary 档一致）。
        """
        self.finalize()
        lines = [
            f"# 📋 文档脱敏报告",
            f"",
            f"**文件名**: `{self.filename}`",
            f"**生成时间**: {self.created_at}",
            f"**文件大小**: {self._format_size(self.file_size)}",
            f"**文档字符数**: {self.total_characters:,}",
            f"",
            f"---",
            f"",
            f"## 📊 脱敏统计",
            f"",
            f"| 敏感类型 | 数量 |",
            f"|----------|------|",
        ]

        cats = self.stats.get("categories", {})
        for cat, count in sorted(cats.items(), key=lambda x: -x[1]):
            lines.append(f"| {cat} | {count} |")

        lines.extend([
            f"| **合计** | **{sum(cats.values())}** |",
            f"",
            f"| 指标 | 值 |",
            f"|------|---|",
            f"| LLM 调用次数 | {self.llm_calls} |",
            f"| LLM 层启用 | {'是' if self.llm_enabled else '否'} |",
            f"| 送出字符数 | {self.llm_chars_sent:,} |",
            f"| 送出前已预脱敏 | {'是' if self.llm_pre_redacted else '否'} |",
            f"| 预脱敏遮蔽字符数 | {self.llm_masked_chars:,} |",
            f"| 图片脱敏项 | {len(self.image_items)} |",
            f"| 待人工确认 | {len(self.unresolved)} |",
            f"| 误报排除 | {len(self.rejected)} |",
            f"| 脱敏后字符数 | {self.redacted_characters:,} |",
            f"",
        ])

        if self.degradations:
            lines.extend([
                f"## ⚠️ 降级产物（需人工复核）",
                f"",
                f"共 {len(self.degradations)} 项降级事件。降级产物**已生成**，"
                f"但保真度下降或内容可能失真，须人工比对确认。",
                f"",
                f"| 级别 | 组件 | 细节 | 复核提示 |",
                f"|------|------|------|---------|",
            ])
            for d in self.degradations:
                lines.append(
                    f"| {d.get('level', '')} | {d.get('component', '')} "
                    f"| {d.get('detail', '')} | {d.get('note', '')} |"
                )
            lines.append("")

        if with_details and self.entities:
            lines.extend([
                f"## 🔍 敏感实体详情",
                f"",
                f"| # | 原始文本 | 脱敏结果 | 类型 | 置信度 | 来源 |",
                f"|---|---------|---------|------|--------|------|",
            ])
            for i, e in enumerate(self.entities, 1):
                mask = mask_value(e.text)
                lines.append(
                    f"| {i} | `{mask}` | `{e.replacement}` | "
                    f"{e.category} | {e.confidence:.0%} | {e.source} |"
                )
            lines.append("")

        if with_details and self.unresolved:
            lines.extend([
                f"## ⚠️ 待人工确认",
                f"",
            ])
            for i, u in enumerate(self.unresolved, 1):
                lines.append(
                    f"**{i}.** `{mask_value(u.text)}`  "
                    f"— {u.reason}  \n"
                    f"   上下文：{mask_context(u.context)}"
                )
            lines.append("")

        if with_details and self.rejected:
            lines.extend([
                f"## ✅ 误报排除项",
                f"",
            ])
            for r in self.rejected:
                lines.append(f"- ~~`{mask_value(r.text)}`~~ — {r.reject_reason}")
            lines.append("")

        if with_details and self.decisions:
            lines.extend([
                f"## ⚖️ 裁决记录",
                f"",
                f"| 实体 | 裁决 | 置信度 | 通道 | 来源 |",
                f"|------|------|--------|------|------|",
            ])
            for d in self.decisions:
                lines.append(
                    f"| `{mask_value(str(d.get('text', '')))}` | {d.get('decision', '')} "
                    f"| {d.get('confidence', '-')} | {d.get('channel', '-')} "
                    f"| {d.get('source', '-')} |"
                )
            lines.append("")

        lines.extend([
            f"---",
            f"",
            f"*本报告由 doc-redact-project 自动生成*",
        ])

        return "\n".join(lines)

    def _to_markdown_full(self) -> str:
        """生成 Markdown 格式报告（full 档：落明文原文，受控区使用）。

        【Issue #85】与 `to_dict(level="full")` 保持同一密级——JSON 落明文时
        Markdown 也落明文，避免两条出口口径割裂（此前 Markdown 恒遮罩）。
        """
        text = self._to_markdown_masked()
        restore = {}
        for e in self.entities:
            if e.text:
                restore[mask_value(e.text)] = e.text
        for i in self.image_items:
            if i.text:
                restore[mask_value(i.text)] = i.text
        for u in self.unresolved:
            if u.text:
                restore[mask_value(u.text)] = u.text
            if u.context:
                restore[mask_context(u.context)] = u.context
        for r in self.rejected:
            if r.text:
                restore[mask_value(r.text)] = r.text
        for d in self.decisions:
            raw = str(d.get("text", ""))
            if raw:
                restore[mask_value(raw)] = raw
        out = text
        for masked, raw in restore.items():
            if masked and masked != raw:
                out = out.replace(masked, raw)
        return out

    @staticmethod
    def _format_size(size: int) -> str:
        for unit in ["B", "KB", "MB", "GB"]:
            if size < 1024:
                return f"{size:.1f} {unit}"
            size /= 1024
        return f"{size:.1f} TB"

    def save_json(self, path: str, level: Optional[str] = None) -> None:
        """落盘清单 JSON。

        【Issue #85】落盘权限强制 0600——清单密级等同原件，
        不应与脱敏件同目录可被同机其他账户读取。
        """
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(level), f, ensure_ascii=False, indent=2)
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass

    def save_markdown(self, path: str, level: Optional[str] = None) -> None:
        """落盘清单 Markdown（权限 0600，与 JSON 同密级口径）。"""
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.to_markdown(level))
        try:
            os.chmod(Path(path), 0o600)
        except OSError:
            pass
