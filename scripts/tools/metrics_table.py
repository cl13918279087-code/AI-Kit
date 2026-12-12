#!/usr/bin/env python3
"""metrics_table.py — 生成 README 的质量指标表（Issue #94）

【为什么需要】
  Issue #94 指出：「Issue #83/#84 回评明确『未复跑产物级六/七组指标』，
  但 README 指标表未标注口径来源与复跑时间，读者会默认全部为最新」。

  指标表若不带**复跑时间**与**口径来源**，读者无从判断结论时效——
  一张三个月前测出来的数字，和今天测出来的，在文档上长得一模一样。

【口径】
  · 指标值与阈值一律取自 `scripts/bench_metrics.py`（唯一阈值源），
    本脚本**不自带任何阈值数字**；
  · 每行标注「口径来源」：文本级（字符级比对）/ 产物级 / 门禁；
  · 每行标注「复跑时间」：本次生成时刻（ISO 日期），
    与 `bench_metrics.py --json` 的输出同源同次运行。

用法：
    python3 scripts/tools/metrics_table.py            # 打印 Markdown 表格
    python3 scripts/tools/metrics_table.py --json     # 机器可读
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from typing import Any

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))

#: (指标键, 中文名, 门槛口径, 口径来源)
#: 口径来源说明：
#:   文本级 —— 字符级 / 片段级比对（bench_metrics 口径，规则层）
#:   门禁   —— CI gate 作业直接判定的项（确定性 / 幂等性）
_ROWS = [
    ("gold_recall", "真名金标脱敏率", "≥ 0.85", "文本级"),
    ("biz_misfire", "通用业务语料改动条数", "≤ 12（披露）", "文本级"),
    ("biz_misfire_name_class", "其中姓名类误伤", "≤ 5", "文本级"),
    ("real_biz_misfire", "真实业务语料误伤", "= 0", "文本级"),
    ("ambiguity", "语义歧义集正确率", "≥ 0.60", "文本级"),
    ("precision", "精确率（阴性保持原文）", "≥ 0.95", "文本级"),
    ("determinism", "确定性（同输入同输出）", "= 1.0", "门禁"),
    ("idempotency", "幂等性（二次不新改动）", "= 1.0", "门禁"),
]


def collect() -> dict[str, Any]:
    """跑一次 bench_metrics，返回指标 + 复跑时间。"""
    import bench_metrics
    metrics = bench_metrics.compute_metrics(REPO_ROOT)
    return {
        "metrics": metrics,
        "rerun_at": datetime.datetime.now().strftime("%Y-%m-%d"),
        "gate": metrics.get("gates", {}),
        "passed": metrics.get("passed"),
    }


def render_table(data: dict[str, Any]) -> str:
    """渲染 Markdown 表格。"""
    metrics = data.get("metrics", {}) or {}
    rerun = data.get("rerun_at", "")
    lines = [
        "| 指标 | 口径来源 | 门槛 | 当前实测 | 复跑时间 |",
        "|------|---------|------|---------|---------|",
    ]
    for key, name, threshold, source in _ROWS:
        value = metrics.get(key, {}).get("value")
        if isinstance(value, float) and 0.0 <= value <= 1.0 and key in (
                "gold_recall", "ambiguity", "precision", "determinism",
                "idempotency"):
            shown = f"{value * 100:.2f}%"
        elif value is None:
            shown = "—"
        else:
            shown = str(value)
        lines.append(f"| {name}（`{key}`） | {source} | {threshold} | {shown} | {rerun} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 README 质量指标表")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = ap.parse_args(argv)
    data = collect()
    if args.json:
        print(json.dumps({
            "rerun_at": data["rerun_at"],
            "passed": data["passed"],
            "gates": data["gate"],
        }, ensure_ascii=False, indent=2))
    else:
        print(render_table(data))
    return 0 if data.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
