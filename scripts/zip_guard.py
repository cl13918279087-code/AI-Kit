#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# zip_guard.py — 压缩包资源保护（zip bomb 防护）（Issue #94）
# ---------------------------------------------------------------------------
# 【Issue #94 查出什么】
#   `redact_word.py` / `redact_excel.py` / `redact_ppt.py` 在处理 OOXML 文件时
#   直接 `zf.extractall(tmp_dir)`。CPython 会消毒路径穿越（`../`），但
#   **不限制条目数、解压体积、压缩比**——构造一个 1MB 的 docx 解压到 10GB
#   即可打满磁盘、耗尽内存。批处理场景下，一个异常文件会拖垮整条流水线
#   （单机 DoS）。
#
# 【本模块的口径】
#   解压**之前**先做四项体检，任何一项越界即拒绝（拒绝 = 不解压、不产出、
#   明确报错），而不是"边解边停"：
#     1. 条目数上限        —— 条目过多会耗尽 inode / 目录项；
#     2. 单条目体积上限    —— 单个超大条目（典型：嵌入的大图片）；
#     3. 总解压体积上限    —— 总体积是真正决定磁盘占用的量；
#     4. 压缩比上限        —— 高压缩比是 zip bomb 的典型特征
#                            （1MB → 10GB 即 10000:1）；
#   另加一项**路径穿越**复查（CPython 已消毒，这里是纵深防御：不依赖
#   "上游库一定是对的"这一假设）。
#
#   阈值全部可配置（config 的 `zip_guard` 段），默认值取自 Issue #94 建议：
#   条目 50,000 / 单条目 512MB / 总体积 2GB / 压缩比 200:1。
#
# 【为什么在"解压前"拒绝而不是"解压中"中止】
#   解压中中止无法回收已写入的磁盘空间（zipfile 不支持回滚），且异常栈会
#   掩盖"这是资源保护触发"这一事实。解压前拒绝 = 零副作用 + 原因明确。
# ---------------------------------------------------------------------------
from __future__ import annotations

import os
import zipfile
from typing import Any

# ---------------------------------------------------------------------------
# 默认阈值
# ---------------------------------------------------------------------------

#: 条目数上限
DEFAULT_MAX_ENTRIES = 50_000
#: 单条目解压体积上限（字节）
DEFAULT_MAX_ENTRY_SIZE = 512 * 1024 * 1024
#: 总解压体积上限（字节）
DEFAULT_MAX_TOTAL_SIZE = 2 * 1024 * 1024 * 1024
#: 压缩比上限（解压体积 / 压缩体积）
DEFAULT_MAX_RATIO = 200

#: 配置键（config.json 的 `zip_guard` 段）
CONFIG_KEY = "zip_guard"


class ZipBombError(Exception):
    """压缩包资源保护触发（zip bomb / 体积越界 / 路径穿越）。

    携带结构化字段，便于上层登记降级事件与打印明确原因。
    """

    def __init__(self, reason: str, detail: str = "",
                 limit: float | None = None,
                 actual: float | None = None) -> None:
        self.reason = reason
        self.detail = detail
        self.limit = limit
        self.actual = actual
        msg = f"[zip 资源保护] {reason}"
        if detail:
            msg += f"：{detail}"
        if limit is not None and actual is not None:
            msg += f"（实测 {actual}，上限 {limit}）"
        super().__init__(msg)


def _limits_from_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """从 config 读取阈值（缺失时用默认值）。"""
    limits = {
        "max_entries": DEFAULT_MAX_ENTRIES,
        "max_entry_size": DEFAULT_MAX_ENTRY_SIZE,
        "max_total_size": DEFAULT_MAX_TOTAL_SIZE,
        "max_ratio": DEFAULT_MAX_RATIO,
    }
    if not config:
        return limits
    section = config.get(CONFIG_KEY) if isinstance(config, dict) else None
    if isinstance(section, dict):
        for key in limits:
            val = section.get(key)
            if isinstance(val, (int, float)) and val > 0:
                limits[key] = val
    return limits


def current_config() -> dict[str, Any]:
    """读取当前生效的配置（用于取 `zip_guard` 阈值）。

    取不到时返回空 dict —— 门禁退回默认阈值（**不放行无限制解压**）。
    """
    try:
        import common_rules  # 延迟导入：避免循环依赖
        cfg = common_rules.get_config()
    except Exception:  # aikit-bare-except: 预期=配置未就绪/导入失败 兜底=退回默认阈值 降级=否
        return {}
    return cfg if isinstance(cfg, dict) else {}


def _is_suspicious_path(name: str) -> bool:
    """判断条目路径是否越界（绝对路径或 `..` 穿越）。"""
    if not name:
        return False
    normalized = name.replace("\\", "/")
    if normalized.startswith("/"):
        return True
    # Windows 盘符（如 C:/...）
    if len(normalized) > 1 and normalized[1] == ":":
        return True
    parts = [p for p in normalized.split("/") if p]
    depth = 0
    for part in parts:
        if part == "..":
            depth -= 1
            if depth < 0:
                return True
        else:
            depth += 1
    return False


def inspect_zip(zf: zipfile.ZipFile,
                config: dict[str, Any] | None = None) -> dict[str, Any]:
    """解压前体检。越界即抛 ZipBombError。

    返回体检摘要（条目数 / 总解压体积 / 压缩体积 / 最大压缩比）。
    """
    limits = _limits_from_config(config)

    infos = zf.infolist()
    n_entries = len(infos)
    if n_entries > limits["max_entries"]:
        raise ZipBombError(
            "条目数超限", f"压缩包含 {n_entries} 个条目",
            limit=limits["max_entries"], actual=n_entries)

    total_size = 0
    total_compressed = 0
    max_ratio = 0.0
    max_entry = None
    max_entry_size = 0
    for info in infos:
        size = int(info.file_size or 0)
        csize = int(info.compress_size or 0)
        total_size += size
        total_compressed += csize
        if size > max_entry_size:
            max_entry_size = size
            max_entry = info.filename
        if size > limits["max_entry_size"]:
            raise ZipBombError(
                "单条目体积超限",
                f"条目 {info.filename} 解压后 {size} 字节",
                limit=limits["max_entry_size"], actual=size)
        if _is_suspicious_path(info.filename):
            raise ZipBombError(
                "条目路径越界", f"条目 {info.filename} 试图写出解压目录")
        if csize > 0:
            ratio = size / float(csize)
            if ratio > max_ratio:
                max_ratio = ratio
        else:
            # 压缩体积为 0 的条目：视为"无限压缩比"
            if size > 0:
                max_ratio = float("inf")

    if total_size > limits["max_total_size"]:
        raise ZipBombError(
            "总解压体积超限", f"解压后共 {total_size} 字节",
            limit=limits["max_total_size"], actual=total_size)

    if max_ratio > limits["max_ratio"]:
        raise ZipBombError(
            "压缩比超限", f"最大压缩比 {max_ratio:.1f}:1",
            limit=limits["max_ratio"], actual=round(max_ratio, 2))

    return {
        "entries": n_entries,
        "total_size": total_size,
        "total_compressed": total_compressed,
        "max_ratio": round(max_ratio, 2) if max_ratio != float("inf") else None,
        "max_entry": max_entry,
        "max_entry_size": max_entry_size,
        "limits": limits,
    }


def safe_extractall(zf: zipfile.ZipFile,
                    dest: str,
                    config: dict[str, Any] | None = None) -> dict[str, Any]:
    """体检通过后再解压；越界则拒绝（不产生任何磁盘写入）。"""
    summary = inspect_zip(zf, config=config)
    zf.extractall(dest)
    return summary


def check_file_size(path: str,
                    max_bytes: int | None = None) -> int:
    """文件大小上限检查（Issue #94 建议 2）。

    超限即抛 FileTooLargeError —— 调用方必须**拒绝整个文件**，
    不得"部分处理"。
    """
    size = os.path.getsize(path)
    if max_bytes and size > max_bytes:
        raise FileTooLargeError(
            f"文件大小 {size} 字节超过上限 {max_bytes} 字节",
            limit=max_bytes, actual=size)
    return size


class FileTooLargeError(Exception):
    """输入文件超过大小上限（Issue #94）。"""

    def __init__(self, message: str, limit: int | None = None,
                 actual: int | None = None) -> None:
        self.limit = limit
        self.actual = actual
        super().__init__(message)


#: 环境变量：覆盖文件大小上限（供 ProcessPoolExecutor 的子进程继承）
ENV_MAX_FILE_SIZE = "AIKIT_MAX_FILE_SIZE"


def parse_size_mb(text: str) -> int:
    """解析「MB 口径」的大小表达式。

    · 纯数字 → 按 MB 解释（`50` = 50MB，CLI / 配置的默认口径）；
    · 带单位 → 按单位解释（`50MB` / `1.5GB`）。
    """
    s = str(text).strip().lower()
    if s and s[-1].isdigit():
        return int(float(s) * 1024 * 1024)
    return parse_size(s)


def max_file_size_bytes(config: dict[str, Any] | None = None) -> int | None:
    """当前生效的文件大小上限（字节）；None 表示不限制。

    优先级：环境变量 `AIKIT_MAX_FILE_SIZE`（CLI `--max-file-size` 写入，
    子进程继承） > config 的 `max_file_size`（单位 MB） > 不限制。
    """
    env = os.environ.get(ENV_MAX_FILE_SIZE)
    if env:
        try:
            return parse_size_mb(env)
        except ValueError:
            pass
    cfg = config if config is not None else current_config()
    val = cfg.get("max_file_size") if isinstance(cfg, dict) else None
    if isinstance(val, (int, float)) and val > 0:
        return int(float(val) * 1024 * 1024)
    return None


def enforce_max_file_size(path: str,
                           config: dict[str, Any] | None = None) -> int:
    """文件大小上限检查；超限抛 FileTooLargeError（**拒绝整个文件**）。"""
    limit = max_file_size_bytes(config)
    return check_file_size(path, limit)


def parse_size(text: str) -> int:
    """把 `50MB` / `1.5GB` / `1024` 这类写法解析成字节数。"""
    s = str(text).strip().lower().replace(" ", "")
    if not s:
        raise ValueError("空的大小表达式")
    units = {
        "b": 1,
        "kb": 1024, "k": 1024,
        "mb": 1024 ** 2, "m": 1024 ** 2,
        "gb": 1024 ** 3, "g": 1024 ** 3,
        "tb": 1024 ** 4, "t": 1024 ** 4,
    }
    for suffix, mult in sorted(units.items(), key=lambda kv: -len(kv[0])):
        if s.endswith(suffix):
            num = s[:-len(suffix)]
            try:
                return int(float(num) * mult)
            except ValueError as exc:
                raise ValueError(f"无法解析的大小表达式: {text}") from exc
    try:
        return int(float(s))
    except ValueError as exc:
        raise ValueError(f"无法解析的大小表达式: {text}") from exc


__all__ = [
    "ZipBombError",
    "parse_size_mb",
    "max_file_size_bytes",
    "enforce_max_file_size",
    "current_config",
    "ENV_MAX_FILE_SIZE",
    "FileTooLargeError",
    "inspect_zip",
    "safe_extractall",
    "check_file_size",
    "parse_size",
    "DEFAULT_MAX_ENTRIES",
    "DEFAULT_MAX_ENTRY_SIZE",
    "DEFAULT_MAX_TOTAL_SIZE",
    "DEFAULT_MAX_RATIO",
]
