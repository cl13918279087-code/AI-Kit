#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# build_info.py - 构建期信息与规则版本追溯（Issue #92）
# ---------------------------------------------------------------------------
# 【问题】
#   拿到三个月前的一份脱敏报告，无法判断当时用的是**哪版规则**、**哪些阈值**、
#   **哪次构建**——审计链断裂，规则回滚也缺少依据。
#
# 【口径】
#   追溯三元组：
#     · ruleset_version —— 规则集语义版本，写在 `config.json` 顶层（显式字段）；
#     · config_sha256  —— 合并后配置的规范化 sha256（配置指纹）；
#     · git_commit     —— 产出该报告的代码提交 SHA。
#
#   `git_commit` 的来源优先级：
#     1. 包内 `BUILD_INFO.json`（构建期由 `build_package.py` 注入）——**发布件口径**；
#     2. 环境变量 `AIKIT_BUILD_COMMIT`（CI 注入）；
#     3. 开发态 `git rev-parse HEAD`（若在 git 仓库中）；
#     4. `"unknown"`（离线 / 非仓库环境）。
#
#   取不到时**不阻塞**主流程：追溯字段缺失不应让脱敏失败——
#   但会在 doctor 中报出，提示"该产物无法唯一定位到产出它的构建"。
# ---------------------------------------------------------------------------

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent

#: 构建期注入的构建信息文件名（位于包内根目录）
BUILD_INFO_NAME = "BUILD_INFO.json"

#: 环境变量名（CI / 打包机注入）
ENV_COMMIT = "AIKIT_BUILD_COMMIT"

UNKNOWN = "unknown"

_cached: Optional[Dict[str, Any]] = None


def _read_build_info_file() -> Dict[str, Any]:
    """读取包内 BUILD_INFO.json（不存在则返回空 dict）。"""
    for candidate in (REPO_ROOT / BUILD_INFO_NAME, SCRIPTS_DIR / BUILD_INFO_NAME):
        try:
            if candidate.exists():
                with open(candidate, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
        except (OSError, json.JSONDecodeError):
            continue
    return {}


def _git_commit() -> str:
    """开发态取当前提交 SHA；非仓库 / 无 git 则返回 unknown。"""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=10,
        )
        if out.returncode == 0:
            sha = out.stdout.strip()
            if sha:
                return sha
    except (OSError, subprocess.SubprocessError):
        pass
    return UNKNOWN


def _config_fingerprint() -> Dict[str, str]:
    """取配置三元组（ruleset_version / config_sha256 / schema_version）。"""
    try:
        import config_loader
        cfg = config_loader.load_config(validate=False)
        return {
            "ruleset_version": str(cfg.get("ruleset_version", "") or UNKNOWN),
            "config_sha256": config_loader.config_sha256(cfg),
            "schema_version": str(cfg.get("schema_version", "") or UNKNOWN),
        }
    except Exception:  # noqa: BLE001 —— 追溯信息缺失不应阻断主流程
        return {
            "ruleset_version": UNKNOWN,
            "config_sha256": UNKNOWN,
            "schema_version": UNKNOWN,
        }


def build_info(refresh: bool = False) -> Dict[str, Any]:
    """返回构建/规则追溯信息（进程内缓存）。

    返回字段：
      git_commit / ruleset_version / config_sha256 / schema_version /
      build_time / package_version
    """
    global _cached
    if _cached is not None and not refresh:
        return dict(_cached)

    info = _read_build_info_file()
    fp = _config_fingerprint()

    commit = (
        str(info.get("git_commit") or "").strip()
        or os.environ.get(ENV_COMMIT, "").strip()
        or _git_commit()
        or UNKNOWN
    )

    data = {
        "git_commit": commit,
        "ruleset_version": str(info.get("ruleset_version") or fp["ruleset_version"]),
        "config_sha256": str(info.get("config_sha256") or fp["config_sha256"]),
        "schema_version": str(info.get("schema_version") or fp["schema_version"]),
        "build_time": str(info.get("build_time") or ""),
        "package_version": str(info.get("package_version") or ""),
    }
    _cached = data
    return dict(data)


def git_commit() -> str:
    return build_info()["git_commit"]


def ruleset_version() -> str:
    return build_info()["ruleset_version"]


def config_sha256() -> str:
    return build_info()["config_sha256"]


def trace_block() -> Dict[str, Any]:
    """返回可嵌入 manifest 的追溯块（字段名与 manifest 顶层一致）。"""
    info = build_info()
    return {
        "ruleset_version": info["ruleset_version"],
        "config_sha256": info["config_sha256"],
        "git_commit": info["git_commit"],
        "schema_version": info["schema_version"],
    }


def main() -> int:
    import json as _json
    import sys
    print(_json.dumps(build_info(refresh=True), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
