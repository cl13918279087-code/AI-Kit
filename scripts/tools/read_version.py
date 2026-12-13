#!/usr/bin/env python3
"""从 SKILL.md frontmatter 读取 semver 版本号（供 CI 各作业统一调用）。

【为什么需要这个脚本】
Release 流水线原先在三个步骤里各自内联同一段正则：
    re.search(r'version:\\s*"?([^"\\n]+)', pathlib.Path('SKILL.md').read_text()[:400])

那个 `[:400]` 截断是**隐藏的定时炸弹**：
  · Issue #84 在 frontmatter 里新增了 4 行 semver 递增口径注释，
    把 `version: 1.6.0` 从第 300 多字符挤到了第 689 字符；
  · 截断窗口 400 字符一旦放不下 `version:` 字段，正则返回 None，
    流水线在「生成 SBOM」步骤直接崩掉（AttributeError: 'NoneType' has no
    attribute 'group'），**整个 Release 无法产出**。
  · 且该缺陷在 #84 合并后一直潜伏——只有真正打 tag 发版才会暴露。

本脚本改为**按 frontmatter 边界（首行 `---` 到下一个 `---`）解析**，
不再依赖「文件前 N 个字符恰好包含版本号」这种脆弱假设。
注释再多、字段顺序再变也不影响解析结果。

【用法】
    python3 scripts/tools/read_version.py          # 打印版本号，如 1.6.0
    python3 scripts/tools/read_version.py --field Version   # 打印发布标识，如 V1.6.0

【退出码】
    0 = 成功；2 = SKILL.md 缺失 / frontmatter 缺失 / 字段缺失（fail-closed，
    不返回默认值——默认值会让流水线拿错误版本号去拼文件名，产物名与内容不符）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent.parent
SKILL_MD = PKG_ROOT / "SKILL.md"


def parse_frontmatter(path: Path | str = SKILL_MD) -> dict:
    """解析 SKILL.md 的 YAML frontmatter，返回 {字段名: 值}。

    只取第一个 `---` 与第二个 `---` 之间的行；frontmatter 之后的正文
    即使出现同名 key 也不参与匹配。
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"SKILL.md 不存在：{p}")

    text = p.read_text(encoding="utf-8")
    lines = text.splitlines()

    # 定位 frontmatter 边界
    if not lines or lines[0].strip() != "---":
        raise ValueError("SKILL.md 首行不是 '---'，frontmatter 结构异常")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration as exc:
        raise ValueError(
            "SKILL.md frontmatter 未闭合（缺少结束的 '---'）") from exc

    fields: dict = {}
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue  # 跳过注释行——frontmatter 里允许写说明性注释
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip().strip('"').strip("'")
    return fields


def read_version(field: str = "version", path: Path | str = SKILL_MD) -> str:
    """读取指定版本字段；缺失即抛错（不返回默认值）。"""
    fields = parse_frontmatter(path)
    if field not in fields:
        raise KeyError(f"SKILL.md frontmatter 缺少字段 '{field}'")
    value = fields[field]
    if not value:
        raise ValueError(f"SKILL.md frontmatter 字段 '{field}' 为空")
    return value


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="读取 SKILL.md frontmatter 中的版本号")
    ap.add_argument("--field", default="version",
                    help="要读取的字段名（version=内网 semver，Version=对外发布标识）")
    ap.add_argument("--skill-md", default=str(SKILL_MD), help="SKILL.md 路径")
    args = ap.parse_args(argv)

    try:
        value = read_version(field=args.field, path=args.skill_md)
    except (OSError, ValueError, KeyError) as exc:
        print(f"[FAIL] 读取版本号失败：{exc}", file=sys.stderr)
        return 2
    print(value)
    return 0


if __name__ == "__main__":
    sys.exit(main())
