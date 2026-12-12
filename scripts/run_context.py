#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# run_context.py - 单次脱敏运行的会话级状态（Issue #86）
# ---------------------------------------------------------------------------
# 【问题】
#   `redact_word.py` 的 `_MANUAL_CHECK_ITEMS` 是**模块级可变全局**：
#   处理 A 文件时收集的人工检查项，在处理 B 文件时若未显式清空就会串味；
#   批量/并发场景下（同一进程内多文件、线程池）出现"A 文件的异常
#   被记到 B 文件名下"的错位，审计台账因此不可信。
#
# 【口径】
#   1. 运行态状态（人工检查项 / 部件失败项）由 `RunContext` 承载，
#      存放于 `contextvars.ContextVar` —— 线程/任务级隔离，
#      不再是跨调用共享的可变全局；
#   2. 每次处理开始调用 `reset()` 建立新上下文，处理结束由调用方
#      `snapshot()` 取走并随结果回传（manifest / 批量报告 / 退出码）；
#   3. 部件级异常（页眉/页脚/批注/docProps/文本框处理失败）一律登记到
#      `part_failures`，并同步写入 degradation 台账（critical 级），
#      使其进入 manifest.degradations 并影响退出码——杜绝"仅 print 警告
#      却输出成功件"的静默漏脱敏。
# ---------------------------------------------------------------------------

from __future__ import annotations

import contextvars
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple


@dataclass
class RunContext:
    """单次脱敏运行的会话状态。"""

    #: 人工检查项 [(项名, 原因), ...]（自动处理失败/不支持，需人工确认）
    manual_check: List[Tuple[str, str]] = field(default_factory=list)
    #: 部件级失败 [{part, error}, ...]（该部件内容**未脱敏**，属潜在泄露）
    part_failures: List[Dict[str, str]] = field(default_factory=list)
    #: 运行标识（便于日志关联）
    run_id: str = ""

    # -- 人工检查项 --------------------------------------------------------

    def add_manual_check(self, item: str, reason: str) -> None:
        self.manual_check.append((str(item), str(reason)))

    # -- 部件级失败 --------------------------------------------------------

    def add_part_failure(self, part: str, error: str) -> None:
        """登记部件级失败：该部件内容保持原样，**未脱敏**。"""
        self.part_failures.append({
            "part": str(part),
            "error": str(error)[:200],
        })

    # -- 快照 --------------------------------------------------------------

    def snapshot(self) -> Dict[str, Any]:
        """取走本次运行的会话状态（供 manifest / 报告 / 退出码消费）。"""
        return {
            "manual_check": [list(x) for x in self.manual_check],
            "part_failures": [dict(x) for x in self.part_failures],
            "run_id": self.run_id,
        }

    @property
    def has_part_failure(self) -> bool:
        return bool(self.part_failures)


#: 当前运行上下文（线程/任务级隔离）
_CTX: "contextvars.ContextVar[RunContext]" = contextvars.ContextVar(
    "ai_kit_run_context", default=None)

#: 主线程兜底（ContextVar 未显式 set 时的默认容器）
_FALLBACK = threading.local()


def current() -> RunContext:
    """取得当前运行上下文（不存在则创建）。"""
    ctx = _CTX.get()
    if ctx is None:
        ctx = getattr(_FALLBACK, "ctx", None)
        if ctx is None:
            ctx = RunContext()
            _FALLBACK.ctx = ctx
        _CTX.set(ctx)
    return ctx


def reset(run_id: str = "") -> RunContext:
    """新建运行上下文（每次处理开始时调用，切断跨文件串味）。"""
    ctx = RunContext(run_id=run_id)
    _CTX.set(ctx)
    _FALLBACK.ctx = ctx
    return ctx


def snapshot() -> Dict[str, Any]:
    """取走当前运行上下文的快照。"""
    return current().snapshot()
