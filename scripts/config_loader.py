#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# config_loader.py - 配置装载 / 合并 / 校验 / 指纹（Issue #92）
# ---------------------------------------------------------------------------
# 【问题】
#   `scripts/config.json` 长期是一个 1.1 万行、34 个顶层键的巨型文件：
#   姓名词表、证件类规则、联系类规则、机构类规则、日期类规则、占位符、
#   阈值开关、LLM 通道配置**全部混放**，且没有 schema 版本。
#   后果：
#     1. 任何字段含义变更都无法被下游检测（没有 schema_version）；
#     2. 回滚只能整份 config 回退，无法精确回退某一类规则；
#     3. 并行改动同一文件，冲突与误改风险高。
#
# 【口径】
#   1. 配置按**规则域**拆分到 `scripts/rules/*.json`：
#        name.json         姓名类（词表 / 姓名规则 / 频率闸门）
#        id_card.json      证件类（身份证 / 护照 / 驾照等标识与校验位）
#        contact.json      联系类（手机 / 固话 / 邮箱 / IP / MAC）
#        organization.json 机构类（机构后缀 / 机构名规则 / 地名规则 / 银行名单）
#        date.json         日期类（日期占位符与格式族）
#      `config.json` 保留**非规则类**通用配置（LLM 通道、分词器、开关等）。
#   2. 加载顺序：`config.json`（基础） → `rules/*.json`（**覆盖/补充**）。
#      同键深合并；rules 优先，保证规则域文件是规则的真源。
#   3. **非法配置启动即失败**：加载时按 `config_schema.json` 校验，
#      不合规直接抛 `ConfigError`——不是在运行中途才暴露。
#   4. `config_sha256()` 对**合并后**的规范化 JSON 取指纹，
#      即"这套配置"的唯一定位符（与拆分无关，拆分不改变指纹语义）。
#
# 兼容性：`config.json` 仍是合法的完整配置（未拆分前的内容也全部保留在
# rules/ 与 config.json 中），旧脚本直接 `json.load(config.json)` 仍可工作；
# 新代码统一走 `load_config()`。
# ---------------------------------------------------------------------------

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPTS_DIR / "config.json"
RULES_DIR = SCRIPTS_DIR / "rules"
SCHEMA_PATH = SCRIPTS_DIR / "config_schema.json"

#: 规则域文件（加载顺序即合并优先级，后者覆盖前者）
RULE_FILES = ("name", "id_card", "contact", "organization", "date")


class ConfigError(Exception):
    """配置非法——**启动阶段**即抛出，不允许拖到运行中途。

    附 `errors` 列表供上层逐条打印（便于运维一次看全所有问题，
    而不是修一个跑一次）。
    """

    def __init__(self, message: str, errors: Optional[List[str]] = None):
        super().__init__(message)
        self.errors = list(errors or [])

    def __str__(self) -> str:
        base = super().__str__()
        if not self.errors:
            return base
        detail = "\n".join(f"  - {e}" for e in self.errors)
        return f"{base}\n{detail}"


# ---------------------------------------------------------------------------
# 基础 IO
# ---------------------------------------------------------------------------

def _read_json(path: Path) -> Dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as e:
        raise ConfigError(f"配置文件不存在：{path}") from e
    except OSError as e:
        raise ConfigError(f"配置文件读取失败：{path}（{e}）") from e
    # 支持 ${ENV_VAR} 环境变量插值（与 common_rules 原口径一致）
    raw = re.sub(r"\$\{(\w+)\}",
                 lambda m: os.environ.get(m.group(1), m.group(0)), raw)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ConfigError(f"配置文件不是合法 JSON：{path}（{e}）") from e
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件顶层必须是对象：{path}（实际 {type(data).__name__}）")
    return data


def _deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    """深合并：patch 覆盖 base；同名 dict 递归合并，其余整体覆盖。"""
    for key, val in patch.items():
        if (key in base and isinstance(base[key], dict)
                and isinstance(val, dict)):
            _deep_merge(base[key], val)
        else:
            base[key] = val
    return base


# ---------------------------------------------------------------------------
# 装载
# ---------------------------------------------------------------------------

def load_config(path: Optional[str] = None, *,
                validate: bool = True,
                use_rules: bool = True) -> Dict[str, Any]:
    """装载配置：`config.json` + `rules/*.json` 合并。

    参数
      path       指定基础配置文件路径（默认 `scripts/config.json`）
      validate   是否做 schema 校验（默认 True；非法即抛 ConfigError）
      use_rules  是否合并 `rules/`（默认 True；False = 只读基础文件）

    抛 `ConfigError`：
      · 文件缺失 / JSON 语法错误 / 顶层非对象
      · schema 校验不通过（`validate=True` 时）
    """
    cfg = _read_json(Path(path) if path else CONFIG_PATH)
    # 指定了自定义配置路径时**不合并** rules/ —— 保证测试隔离语义
    # （AIKIT_CONFIG_PATH / 单元测试传入的自造配置不应混入仓库规则）。
    if path is None and use_rules and RULES_DIR.is_dir():
        snapshot = dict(cfg)          # 快照（config.json 原始内容）
        for name in RULE_FILES:
            p = RULES_DIR / f"{name}.json"
            if not p.exists():
                continue
            _deep_merge(cfg, _read_json(p))
        # 快照漂移检测：config.json 必须是 rules/ 合并结果的**同步副本**。
        # 漂移说明「改了 rules/ 但没刷新快照」——此时静默取任一份都会让
        # 「用的是哪版规则」变得不可回答，故**启动即失败**。
        drift = _snapshot_drift(snapshot, cfg)
        if drift:
            raise ConfigError(
                "config.json 快照与 scripts/rules/ 不一致"
                "（规则真源已变更但快照未刷新），已终止启动。"
                "请执行：python3 scripts/tools/sync_config.py",
                drift)
    if validate:
        errors = validate_config(cfg)
        if errors:
            raise ConfigError(
                f"配置校验未通过（{len(errors)} 项），已终止启动：{CONFIG_PATH.name}",
                errors)
    return cfg


def _snapshot_drift(snapshot: Dict[str, Any],
                    merged: Dict[str, Any]) -> List[str]:
    """比对 config.json 快照与 rules/ 合并结果，返回漂移说明（空 = 一致）。"""
    drift: List[str] = []
    only_merged = sorted(set(merged) - set(snapshot))
    only_snapshot = sorted(set(snapshot) - set(merged))
    if only_merged:
        drift.append("规则真源新增但快照缺失：" + ", ".join(only_merged[:10]))
    if only_snapshot:
        drift.append("快照存在但规则真源缺失：" + ", ".join(only_snapshot[:10]))
    changed = [k for k in sorted(set(snapshot) & set(merged))
               if snapshot[k] != merged[k]]
    if changed:
        drift.append("取值不一致：" + ", ".join(changed[:10]))
    return drift


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

#: 必需顶层键 → 期望类型（"str" / "int" / "bool" / "list" / "dict"）
REQUIRED_KEYS: Dict[str, str] = {
    "schema_version": "str",
    "ruleset_version": "str",
    "replacement": "dict",
    "llm": "dict",
    "name_rule_mode": "str",
}

#: 允许但**不推荐**继续放在 config.json 的键（应迁入 rules/）
RULE_DOMAIN_KEYS = (
    "surname_pool", "name_pool", "full_name_list", "extra_name_list",
    "high_risk_surnames", "name_rare_char_layer", "common_word_guards",
    "word_boundary_pairs", "title_suffix_names", "name_anchor_words",
    "org_suffixes", "org_name_rules", "place_rules", "bank_names",
    "bank_names_file", "role_label_patterns", "list_evidence_gate",
)


def load_schema() -> Dict[str, Any]:
    """载入 JSON Schema（缺失时退回内置的最小校验口径）。"""
    if SCHEMA_PATH.exists():
        try:
            return _read_json(SCHEMA_PATH)
        except ConfigError:
            pass
    return {}


def validate_config(cfg: Dict[str, Any]) -> List[str]:
    """校验配置，返回**错误列表**（空列表 = 通过）。

    采用轻量自研校验（不依赖 jsonschema 包——本项目要求零额外运行时依赖），
    支持 JSON Schema 的 `required` / `type` / `properties` 三种子集，
    足以覆盖"字段缺失 / 类型错 / 顶层非对象"三类启动期错误。
    """
    errors: List[str] = []

    schema = load_schema()
    properties = schema.get("properties") or {}
    required = schema.get("required") or list(REQUIRED_KEYS)

    for key in required:
        if key not in cfg:
            errors.append(f"缺少必需字段：{key}")

    for key, expect in properties.items():
        if key not in cfg:
            continue
        actual = _type_name(cfg[key])
        want = expect.get("type")
        if want and not _type_matches(actual, want):
            errors.append(
                f"字段 {key} 类型应为 {want}，实际为 {actual}")

    # 兜底：内置必需键与类型
    for key, expect in REQUIRED_KEYS.items():
        if key not in cfg:
            continue
        actual = _type_name(cfg[key])
        if not _type_matches(actual, expect):
            errors.append(f"字段 {key} 类型应为 {expect}，实际为 {actual}")

    # 语义校验：schema_version 形如 major.minor
    sv = str(cfg.get("schema_version", "") or "")
    if sv and not _looks_like_version(sv):
        errors.append(f"schema_version 应形如 'major.minor'，实际 {sv!r}")

    return errors


def _type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _type_matches(actual: str, want: str) -> bool:
    want = (want or "").lower()
    if want in ("string", "str"):
        return actual == "string"
    if want in ("integer", "int"):
        return actual == "int"
    if want in ("number", "float"):
        return actual in ("int", "number")
    if want in ("boolean", "bool"):
        return actual == "bool"
    if want in ("array", "list"):
        return actual == "array"
    if want in ("object", "dict"):
        return actual == "object"
    return True


def _looks_like_version(v: str) -> bool:
    parts = v.split(".")
    return len(parts) >= 2 and all(p.isdigit() for p in parts[:2])


# ---------------------------------------------------------------------------
# 指纹
# ---------------------------------------------------------------------------

def config_sha256(cfg: Optional[Dict[str, Any]] = None) -> str:
    """返回合并后配置的规范化 sha256 指纹。

    规范化：键排序 + 紧凑分隔符 + 不转义非 ASCII —— 保证同一份配置在任何
    机器、任何文件顺序下得到**同一**指纹。
    """
    if cfg is None:
        cfg = load_config()
    payload = json.dumps(cfg, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def config_fingerprint() -> Dict[str, Any]:
    """返回配置的追溯三元组（ruleset_version / config_sha256 / schema_version）。"""
    cfg = load_config()
    return {
        "schema_version": str(cfg.get("schema_version", "")),
        "ruleset_version": str(cfg.get("ruleset_version", "")),
        "config_sha256": config_sha256(cfg),
    }


# ---------------------------------------------------------------------------
# CLI（便于运维自查）
# ---------------------------------------------------------------------------

def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        description="配置装载 / 校验 / 指纹（Issue #92）")
    ap.add_argument("--check", action="store_true",
                    help="校验配置，非法则打印全部错误并以 1 退出")
    ap.add_argument("--fingerprint", action="store_true",
                    help="打印 ruleset_version / config_sha256 / schema_version")
    ap.add_argument("--no-rules", action="store_true",
                    help="不合并 rules/，只校验基础 config.json")
    args = ap.parse_args(argv)

    try:
        cfg = load_config(use_rules=not args.no_rules, validate=False)
    except ConfigError as e:
        print(f"[错误] {e}", file=sys.stderr)
        return 1

    errors = validate_config(cfg)
    if errors:
        print(f"[错误] 配置校验未通过（{len(errors)} 项）：", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1

    if args.fingerprint:
        print(f"schema_version : {cfg.get('schema_version')}")
        print(f"ruleset_version: {cfg.get('ruleset_version')}")
        print(f"config_sha256  : {config_sha256(cfg)}")
        print(f"顶层键数        : {len(cfg)}")
    else:
        print(f"[ok] 配置校验通过（{len(cfg)} 个顶层键，"
              f"config_sha256={config_sha256(cfg)[:16]}…）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
