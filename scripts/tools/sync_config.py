#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# tools/sync_config.py - 由规则域文件刷新 config.json 快照（Issue #92）
# ---------------------------------------------------------------------------
# 【为什么需要】
#   `scripts/rules/<域>.json` 是规则**真源**；`scripts/config.json` 是
#   **自动生成的完整快照**，供「直读 config.json」的既有代码与测试继续工作
#   （加载时合并以保持兼容）。
#
#   改了 rules/*.json 后必须跑一次本脚本，否则快照与真源漂移——
#   `config_loader.load_config()` 会在启动时检出漂移并**直接失败**
#   （不静默生效）。
#
# 【用法】
#   python3 scripts/tools/sync_config.py           # 刷新快照
#   python3 scripts/tools/sync_config.py --check   # 只校验是否已同步（CI 用）
# ---------------------------------------------------------------------------

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
CONFIG_PATH = SCRIPTS_DIR / "config.json"
RULES_DIR = SCRIPTS_DIR / "rules"


def deep_merge(base: dict, patch: dict) -> dict:
    for key, val in patch.items():
        if (key in base and isinstance(base[key], dict)
                and isinstance(val, dict)):
            deep_merge(base[key], val)
        else:
            base[key] = val
    return base


def merged_config() -> dict:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    merged = dict(cfg)
    if RULES_DIR.is_dir():
        for path in sorted(RULES_DIR.glob("*.json")):
            deep_merge(merged, json.loads(path.read_text(encoding="utf-8")))
    return merged


def main() -> int:
    ap = argparse.ArgumentParser(description="刷新 config.json 快照")
    ap.add_argument("--check", action="store_true",
                    help="只校验快照是否与 rules/ 一致（CI 用），不一致返回 1")
    args = ap.parse_args()

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    merged = merged_config()

    if merged == cfg:
        print("[OK] config.json 快照与 rules/ 一致")
        return 0

    added = sorted(set(merged) - set(cfg))
    changed = sorted(k for k in set(merged) & set(cfg) if merged[k] != cfg[k])
    removed = sorted(set(cfg) - set(merged))
    detail = (f"新增 {len(added)}，更新 {len(changed)}，移除 {len(removed)}")
    if args.check:
        print(f"[FAIL] config.json 快照与 rules/ 不一致（{detail}）")
        print("请执行：python3 scripts/tools/sync_config.py")
        return 1

    CONFIG_PATH.write_text(
        json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[写入] {CONFIG_PATH.name}（{len(merged)} 个顶层键；{detail}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
