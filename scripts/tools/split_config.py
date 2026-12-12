#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# tools/split_config.py - 把 config.json 按规则域拆分到 scripts/rules/*.json
# ---------------------------------------------------------------------------
# 【用途】
#   Issue #92：`config.json` 是 1.1 万行、34 个顶层键的巨型文件，规则、阈值、
#   占位符、词表路径混放，且没有 schema 版本。本脚本把**规则域**的键
#   迁到 `scripts/rules/<域>.json`，`config.json` 保留通用（非规则）配置，
#   加载时由 `config_loader.load_config()` 合并。
#
# 【幂等】
#   可重复执行：从当前 config.json 读取 → 拆出规则域 → 回写 config.json
#   （已迁走的键不会重复出现）。若 rules/ 已存在同名键，以 **config.json 为准**
#   回填（即 config.json 仍是迁移期的真源），避免误删已迁走的数据。
#
# 【用法】
#   python3 scripts/tools/split_config.py            # 执行拆分
#   python3 scripts/tools/split_config.py --dry-run  # 只打印将要迁移的键
# ---------------------------------------------------------------------------

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
CONFIG_PATH = SCRIPTS_DIR / "config.json"
RULES_DIR = SCRIPTS_DIR / "rules"

#: 规则域 → 顶层键清单
DOMAINS = {
    "name": [
        "surname_pool", "name_pool", "full_name_list", "full_name_list_file",
        "extra_name_list", "high_risk_surnames", "name_rare_char_layer",
        "common_name_dict_enabled", "common_name_dict_file",
        "d16_non_name_entries", "standalone_exempt_words",
        "name_rule_mode", "rule_a_enabled", "compound_surname_enabled",
        "name_gate_min_freq", "name_gate_warm_freq", "name_surname_min_freq",
        "title_suffix_names", "name_anchor_words", "common_word_guards",
        "word_boundary_pairs", "english_term_whitelist", "biz_guard_words",
        "placeholder_names",
    ],
    "id_card": [],
    "contact": [],
    "organization": [
        "org_suffixes", "org_name_rules", "place_rules",
        "bank_names", "bank_names_file",
        "role_label_patterns", "list_evidence_gate",
    ],
    "date": [],
}

#: 各域对 replacement 占位符的归属（仅占位符子集，深合并不覆盖其他域）
DOMAIN_REPLACEMENTS = {
    "id_card": ["ID_CARD"],
    "contact": ["EMAIL", "IP", "MAC", "MOBILE", "PHONE"],
    "organization": ["BANK", "LOCATION", "ORG"],
    "date": ["DATE", "DATE_CHINESE", "DATE_CHINESE_MONTH", "DATE_SHORT"],
    "name": ["NAME"],
}


def main() -> int:
    ap = argparse.ArgumentParser(description="按规则域拆分 config.json")
    ap.add_argument("--dry-run", action="store_true", help="只打印不落盘")
    args = ap.parse_args()

    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    RULES_DIR.mkdir(parents=True, exist_ok=True)

    moved = {}
    for domain, keys in DOMAINS.items():
        payload = {}
        for key in keys:
            if key in cfg:
                payload[key] = cfg[key]
        # 该域负责的占位符子集
        repl = cfg.get("replacement", {}) or {}
        sub = {k: repl[k] for k in DOMAIN_REPLACEMENTS.get(domain, [])
               if k in repl}
        if sub:
            payload["replacement"] = sub
        if payload:
            moved[domain] = payload

    if args.dry_run:
        for domain, payload in moved.items():
            print(f"[{domain}] 迁出 {len(payload)} 个键：")
            for k, v in payload.items():
                size = len(v) if isinstance(v, (list, dict, str)) else 1
                print(f"    {k}  ({type(v).__name__}, {size})")
        print(f"\n共 {len(moved)} 个规则域，"
              f"{sum(len(v) for v in moved.values())} 个键将迁往 {RULES_DIR}")
        return 0

    # 写 rules/<域>.json（合并已有文件，config.json 优先）
    for domain, payload in moved.items():
        path = RULES_DIR / f"{domain}.json"
        existing = {}
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                existing = json.load(f)
        merged = {**existing, **payload}
        # replacement 子集做深合并
        if "replacement" in merged and "replacement" in existing:
            merged["replacement"] = {**existing.get("replacement", {}),
                                     **merged["replacement"]}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(f"[写入] {path.relative_to(SCRIPTS_DIR.parent)} "
              f"({len(merged)} 个顶层键)")

    # 从 config.json 移除已迁走的键（replacement 整体保留作兼容垫片）
    removed = 0
    for domain, payload in moved.items():
        for key in DOMAINS[domain]:
            if key in cfg:
                del cfg[key]
                removed += 1

    # 回写 config.json（保持 2 空格缩进，与原格式一致）
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"[写入] {CONFIG_PATH.relative_to(SCRIPTS_DIR.parent)} "
          f"（移除 {removed} 个已迁走的键，剩余 {len(cfg)} 个顶层键）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
