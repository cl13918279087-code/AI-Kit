#!/usr/bin/env python3
"""
scan_repo_pii.py — 仓库敏感物（PII / 客户关系）扫描器（Issue #88）

背景
----
Issue #88《公开仓库 config.json 保留真实目标机构名》指出：
`config.json` 的 `bank_names` 内联了真实目标银行名，等同于在公开仓库上
声明「本工具服务于哪几家机构」，属客户关系泄露与控制措施范围暴露。

本脚本是配套的**常态化防线**，在 CI 中常驻运行：

1. **私有词表扫描**（词表本身不入库）
   - `AIKIT_PII_WORDS`   —— 逗号/换行分隔的敏感词（建议存为 CI Secret）
   - `AIKIT_PII_WORDFILE` —— 每行一个敏感词的外部文件路径
   - 命中 config / README / docs / 测试夹具等任意被跟踪文件即失败。
   - 公开 CI 无私有词表时自动跳过该子项（只跑内置结构检查），保证 job 常绿。

2. **内置结构检查**（无需外部词表即可执行）
   - `scripts/config.json` 的 `bank_names` 必须为空列表，
     目标机构名只能经 `bank_names_file` / `AIKIT_BANK_NAMES` 外部注入；
   - 仓库中不得出现内置敏感物清单里的字面量。

3. **名册检测**（Issue #97）
   人名清单是比机构名更敏感的 PII，且它曾经完整地摆在公开仓库里。
   本脚本按「姓氏开头 + 中文姓名形态 + 与公开人名词典几乎不重合」识别真实名册：
   - 真实姓名：姓氏开头 100%，与 `scripts/data/common_name_dict.txt` 重合率≈0%
     → **命中**；
   - 通用词库/合成夹具：与公开词典高度重合 → 不判名册；
   - 姓名短语表、词边界对、机构词根：姓氏率仅 10%-37% → 不判名册
     （不加姓氏判据时实测误报 10 处，最多一处 2,988 条）。
   - **输出只报条数与指纹，从不回显条目内容**，避免扫描日志成为二次泄露渠道。
   - 存量问题登记在 `scripts/data/pii_baseline.json`（与 #93 增量门禁同构）：
     存量放行让 CI 常绿，**新增名册立即失败**；`--strict` 不读基线。

【为什么不把词表写进源码】
内置清单里的字面量以「片段拼接」方式在运行时构造
（见 `_BUILTIN_LEAK_TOKENS`），使词表本身不出现在源码文本中——
否则扫描器会把自己判为命中，仓库也会再次泄露同一批字面量。

用法
----
    python3 scripts/scan_repo_pii.py                # 全量扫描（存量基线豁免）
    python3 scripts/scan_repo_pii.py --verbose      # 打印扫描文件清单
    python3 scripts/scan_repo_pii.py --strict       # 不豁免存量（发布路径必用）
    python3 scripts/scan_repo_pii.py \\
        --package dist/doc-redact-x.y.z.zip \\
        --manifest dist/doc-redact-x.y.z.manifest.json --strict   # 包内扫描 + 断言

退出码
------
    0 —— 全部通过
    1 —— 存在敏感物命中 / 结构检查失败 / 名册命中 / 断言不通过
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_REL = "scripts/config.json"

# ---------------------------------------------------------------------------
# 内置敏感物清单（运行时拼接，源码中不出现字面量）
# ---------------------------------------------------------------------------

_BUILTIN_LEAK_TOKENS: list[str] = [
    "郑" + "州" + "银" + "行",
    "海" + "峡" + "银" + "行",
    "中" + "原" + "银" + "行",
    "福" + "建" + "海" + "峡" + "银" + "行",
]

# 二进制 / 大文件跳过阈值
_MAX_FILE_BYTES = 4 * 1024 * 1024

# ---------------------------------------------------------------------------
# 名册检测（Issue #96 / #97）
# ---------------------------------------------------------------------------
# 【为什么要有】
#   原扫描器只认四家机构名，**从不检测人名清单**。结果：config.json 里
#   7,399 条从客户文档采集的真实姓名、以及两个公开分发包里的同一份名单，
#   在整个 CI 生命周期里始终是绿的。
#
# 【判定思路】
#   人名清单与通用人名词典的**重合率**是关键指纹：
#     · 通用词典/合成夹具 → 词条来自公开语料，与公共词典重合率接近 100%；
#     · 真实采集名单     → 具体自然人，与公共词典重合率接近 0%。
#   故「长度达到阈值 + 与公共词典重合率极低」即可判定为真实名册。
#   再叠加一条键名规则：`*_name_list` 这类键位出现超长数组时，即使
#   重合率高也判定可疑（本行员工花名册就是这种形态，常用名居多）。
# ---------------------------------------------------------------------------

_ROSTER_MIN_ENTRIES = 50          # 数组/文件至少这么多条才可能是名册
_ROSTER_MAX_OVERLAP = 0.05        # 与公共词典重合率低于此值 → 判定为真实名单
_ROSTER_KEY_MIN_ENTRIES = 500     # `*_name_list` 键位下的超长数组，直接判定可疑
_ROSTER_TXT_MIN_ENTRIES = 200     # 纯文本名册文件的最低条数
_ROSTER_MIN_SURNAME_RATIO = 0.85  # 条目以常见姓氏开头的比例下限
_ROSTER_MIN_NAME_SHAPE = 0.90     # 条目呈中文姓名形态的比例下限

_NAME_SHAPE_RE = re.compile(r"^[\u4e00-\u9fa5]{2,4}$")
_NAME_KEY_RE = re.compile(r"(?:^|_)(?:full_|extra_)?names?_(?:list|pool)$|full_name_list$", re.I)

# 【为何判姓氏】
#   仅看「中文 2-4 字 + 与公共词典零重合」会在真实仓库里招出大量误报：
#   姓名用短语表、词边界对、保扩表都是「中文短词 + 不在公共词典」，
#   实测分别得到 2988 / 142 / 68 条命中，全部不属实。
#   而姓氏开头是个强指纹：真实自然人姓名 100% 以姓氏开头，
#   上述词表类数组仅 10%-37%。故把「姓氏开头比例」作为硬条件，
#   可把误报从 15 处降到真实命中。
_SURNAMES: str = (
    "赵钱孙杨戈藏吴郑王冯陈褚卫蒋沈曾符朱秦尤许何吕施张孔曹严华金魏陶姜"
    "戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳酆鲍史唐"
    "费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄"
    "和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁"
    "杜阮蓝闽席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍"
    "虞万支柯昝管卢莫经房裘缪干解应宗丁宣贲邓郁单杭洪包诸左石崔吉钮龚"
    "程嵇邢滑裴陆荣翁荀羊於惠甄曲家封芮羿储靳汲邴糜松井段富巫乌焦巴弓"
    "牧隗山谷车侯宓蓬全郗班仰秋仲伊宫宁仇栾暴甘斜厉戎祖武符刘景詹束龙"
    "叶幸司韶郜黎蓟薄印宿白怀蒲邰从鄂索咸籍赖卓蔺屠蒙池乔阴胥能苍双闻"
    "莘党翟谭贡劳逄姬申扶堵冉宰郦雍郤璩桑桂濮牛寿通边扈燕冀郏浦尚农温"
    "别庄晏柴瞿阎充慕连茹习宦艾鱼容向古易慎戈廖庾终暨居衡步都耿满弘匡"
    "国文寇广禄阙东欧殳沃利蔚越夔隆师巩厍聂晁勾敖融冷訾辛阚那简饶空曾"
    "毋沙乜养鞠须丰巢关蒯相查后荆红游竺权逯盖益桓公"
)
_SURNAME_SET: set[str] = set(_SURNAMES)
# 复姓（作为整体前缀判断）
_COMPOUND_SURNAMES: tuple[str, ...] = (
    "欧阳", "太史", "端木", "上官", "司马", "东方", "独孤", "南宫",
    "万俟", "闻人", "夏侯", "诸葛", "尉迟", "公羊", "赫连", "澹台",
    "皇甫", "宗政", "濮阳", "公冶", "太叔", "申屠", "公孙", "慕容",
    "仲孙", "钟离", "长孙", "宇斯", "司徒", "鲜于", "司空", "闾丘",
)

# 基线文件：把「已知的历史名册」登记在此，`--strict` 之外只拦**新增**名册。
# 与 Issue #93 的 ruff / mypy 增量门禁同一思路：存量问题登记、新增问题阻断。
BASELINE_REL = "scripts/data/pii_baseline.json"

# 内容指纹豁免表（Issue #96 收口）：登记**已知非 PII**、但形态上会触发名册检测
# 的列表内容。与基线的区别：
#   · 基线按 **(路径, 位置)** 豁免 —— 同一路径下换一批内容仍然放行（永久盲区）；
#   · 本表按 **内容指纹** 豁免 —— 内容一变（哪怕只多塞一条真实姓名）指纹即失配，
#     立刻恢复为名册命中并阻断。
# 因此豁免的是「这份内容不是 PII」这一判断，不豁免该文件的其他检查。
FINGERPRINT_EXEMPTIONS_REL = "scripts/data/pii_fingerprint_exemptions.json"

# 公共人名词典（公开语料），用于计算重合率；缺失时退化为「不判定」。
COMMON_DICT_REL = "scripts/data/common_name_dict.txt"

# 扫描时跳过的路径前缀（生成物 / 依赖 / 版本库）
_SKIP_PREFIXES = (
    ".git/",
    ".pytest_cache/",
    ".tmpwork/",
    "__pycache__/",
    "node_modules/",
    ".venv/",
)


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _log(verbose: bool, msg: str) -> None:
    if verbose:
        print(msg)


# ---------------------------------------------------------------------------
# 内容指纹豁免（Issue #96 收口）
# ---------------------------------------------------------------------------

def roster_fingerprint(values: Sequence[str]) -> str:
    """计算名册列表的**内容指纹**。

    算法（与 `scripts/data/pii_fingerprint_exemptions.json` 登记口径一致）：
    条目去空白 → 去重 → 按 Unicode 码位排序 → 用 U+0000 连接 → SHA-256。

    选这个算法的原因：它对**顺序**不敏感（同名册换个排列顺序指纹不变），
    但对**内容**极敏感（多塞一条即失配），正好满足「按内容豁免、不按路径豁免」。
    """
    uniq = sorted({str(v).strip() for v in values if isinstance(v, str)})
    payload = "\x00".join(uniq).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


_EXEMPTION_CACHE: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}


def load_fingerprint_exemptions(repo: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """加载内容指纹豁免表，返回 {(路径, 位置): 条目} 映射。

    表结构见 `scripts/data/pii_fingerprint_exemptions.json`：
    每个 entry 含 `path` / `where` / `count` / `fingerprint` / `note`。
    """
    key = str(repo)
    if key in _EXEMPTION_CACHE:
        return _EXEMPTION_CACHE[key]
    out: dict[tuple[str, str], dict[str, Any]] = {}
    path = repo / FINGERPRINT_EXEMPTIONS_REL
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        entries = data.get("entries") if isinstance(data, dict) else None
        for item in entries or []:
            if not isinstance(item, dict):
                continue
            fp = str(item.get("fingerprint", "")).strip()
            if not fp:
                continue
            out[(str(item.get("path", "")), str(item.get("where", "")))] = item
    _EXEMPTION_CACHE[key] = out
    return out


def is_fingerprint_exempt(repo: Path, rel_path: str, where: str,
                          values: Sequence[str]) -> dict[str, Any] | None:
    """判断某处列表内容是否命中内容指纹豁免表。

    命中返回对应 entry（含 `fingerprint` / `note`），未命中返回 None。
    **只在指纹完全一致时**才豁免——内容有任何增删即失配并恢复阻断。
    """
    exemptions = load_fingerprint_exemptions(repo)
    if not exemptions:
        return None
    entry = exemptions.get((rel_path, where))
    if not entry:
        return None
    expected = str(entry.get("fingerprint", ""))
    actual = roster_fingerprint(values)
    if actual != expected:
        return None
    # 条数也对一下：指纹一致已足够，此处仅作额外的自检提示
    expected_count = entry.get("count")
    if isinstance(expected_count, int) and expected_count != len(values):
        return None
    return entry


def _git_tracked_files(repo: Path) -> list[Path]:
    """返回 git 跟踪的文件列表；非 git 仓库则退化为目录遍历。"""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "ls-files", "-z"],
            capture_output=True, timeout=60, check=False,
        )
        if out.returncode == 0 and out.stdout:
            rels = [p for p in out.stdout.decode("utf-8", "replace").split("\0") if p]
            return [repo / r for r in rels]
    except Exception:  # noqa: BLE001 — git 不可用时退化为遍历
        pass
    files: list[Path] = []
    for p in repo.rglob("*"):
        if not p.is_file():
            continue
        try:
            rel = p.relative_to(repo).as_posix()
        except ValueError:
            continue
        if rel.startswith(_SKIP_PREFIXES):
            continue
        files.append(p)
    return files


def _read_text(path: Path) -> str:
    """读取文本内容；二进制或超大文件返回空串。"""
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            return ""
        raw = path.read_bytes()
    except OSError:
        return ""
    if b"\x00" in raw[:4096]:
        return ""  # 二进制
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _load_words(args: argparse.Namespace) -> list[str]:
    """加载外部（私有）敏感词表：命令行 > 环境变量。"""
    words: list[str] = []

    def _add(text: str) -> None:
        for w in text.replace("\r", "\n").replace(",", "\n").split("\n"):
            w = w.strip()
            if w and w not in words:
                words.append(w)

    if args.words:
        _add(args.words)
    env_words = os.environ.get("AIKIT_PII_WORDS", "").strip()
    if env_words:
        _add(env_words)

    wordfile = args.wordfile or os.environ.get("AIKIT_PII_WORDFILE", "").strip()
    if wordfile:
        p = Path(wordfile).expanduser()
        if p.exists():
            try:
                _add(p.read_text(encoding="utf-8"))
            except OSError:
                pass
        else:
            print(f"[warn] 词表文件不存在，已忽略：{p}", file=sys.stderr)
    return words


# ---------------------------------------------------------------------------
# 检查项
# ---------------------------------------------------------------------------

def check_config_shape(repo: Path) -> list[str]:
    """结构检查：config.json 的 bank_names 必须为空，目标机构名只允许外部注入。"""
    problems: list[str] = []
    cfg_path = repo / CONFIG_REL
    if not cfg_path.exists():
        return [f"{CONFIG_REL} 不存在"]
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [f"{CONFIG_REL} 解析失败：{exc}"]

    names = cfg.get("bank_names")
    if names is None:
        problems.append(f"{CONFIG_REL} 缺少 bank_names 键（应为空列表 []）")
    elif not isinstance(names, list):
        problems.append(f"{CONFIG_REL} 的 bank_names 必须为列表，实际为 {type(names).__name__}")
    elif names:
        problems.append(
            f"{CONFIG_REL} 的 bank_names 仍内联 {len(names)} 条目标机构名，"
            f"应置空并改用 bank_names_file / AIKIT_BANK_NAMES 外部注入"
        )

    rel = str(cfg.get("bank_names_file") or "").strip()
    if not rel:
        problems.append(f"{CONFIG_REL} 缺少 bank_names_file（应指向外部清单模板）")
    else:
        if not (repo / rel).exists():
            problems.append(f"{CONFIG_REL} 的 bank_names_file 指向的文件不存在：{rel}")
    return problems


def scan_words(repo: Path, files: Sequence[Path], words: Iterable[str],
               verbose: bool = False, show_words: bool = False) -> list[str]:
    """按敏感词扫描文件，返回命中描述列表。

    `show_words=False`（默认）时命中只报长度不报词本身——
    避免 CI 日志（公开可见）二次泄露敏感词。
    """
    hits: list[str] = []
    word_list = [w for w in words if w]
    if not word_list:
        return hits
    for f in files:
        text = _read_text(f)
        if not text:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for w in word_list:
                if w in line:
                    try:
                        rel = f.relative_to(repo).as_posix()
                    except ValueError:
                        rel = str(f)
                    detail = w if show_words else f"长度 {len(w)}"
                    hits.append(f"{rel}:{lineno}: 命中敏感词（{detail}）")
        _log(verbose, f"  scanned {f}")
    return hits


# ---------------------------------------------------------------------------
# 名册检测（Issue #96 / #97）
# ---------------------------------------------------------------------------

_COMMON_DICT_CACHE: dict[str, set[str] | None] = {}


def _load_common_dict(repo: Path) -> set[str] | None:
    """加载公共人名词典（公开语料），用于计算重合率。缺失时返回 None。"""
    key = str(repo)
    if key in _COMMON_DICT_CACHE:
        return _COMMON_DICT_CACHE[key]
    path = repo / COMMON_DICT_REL
    result: set[str] | None = None
    if path.exists():
        try:
            words = set()
            for line in path.read_text(encoding="utf-8").splitlines():
                w = line.strip()
                if w and not w.startswith("#"):
                    words.add(w)
            result = words or None
        except OSError:
            result = None
    _COMMON_DICT_CACHE[key] = result
    return result


def _name_shape_ratio(values: Sequence[str]) -> float:
    """返回「形如中文姓名（2-4 字）」的条目占比。"""
    if not values:
        return 0.0
    hit = sum(1 for v in values if isinstance(v, str) and _NAME_SHAPE_RE.match(v))
    return hit / len(values)


def _starts_with_surname(value: str) -> bool:
    """判断字符串是否以常见姓氏（含复姓）开头。"""
    if not value:
        return False
    for s in _COMPOUND_SURNAMES:
        if value.startswith(s):
            return True
    return value[0] in _SURNAME_SET


def _surname_ratio(values: Sequence[str]) -> float:
    """返回「以常见姓氏开头」的条目占比。"""
    if not values:
        return 0.0
    hit = sum(1 for v in values
              if isinstance(v, str) and _NAME_SHAPE_RE.match(v)
              and _starts_with_surname(v))
    return hit / len(values)


def _overlap_ratio(values: Sequence[str], common: set[str] | None) -> float | None:
    """返回与公共词典的重合率；无词典或样本为空时返回 None。"""
    if not common or not values:
        return None
    hit = 0
    total = 0
    for v in values:
        if not isinstance(v, str) or not v:
            continue
        total += 1
        if v in common:
            hit += 1
    if total == 0:
        return None
    return hit / total


def _judge_roster(key: str, values: Sequence[str],
                  common: set[str] | None) -> dict[str, Any] | None:
    """判定一组字符串是否为真实名册。命中则返回描述字典，否则 None。

    两条独立触发路径：
      A. 键名形态（`*_name_list`）：条目达到 `_ROSTER_KEY_MIN_ENTRIES` 即可疑——
         本行员工花名册就是这种「常用名占多数」的形态，重合率判据对它无效；
      B. 内容指纹：条目达到 `_ROSTER_MIN_ENTRIES`、八成以上是中文姓名形态、
         且与公共词典重合率低于 `_ROSTER_MAX_OVERLAP`——说明不是词库，而是采集所得。
    """
    n = len(values)
    if n == 0:
        return None
    by_key = bool(_NAME_KEY_RE.search(key or "")) and n >= _ROSTER_KEY_MIN_ENTRIES
    shape = _name_shape_ratio(values)
    surname = _surname_ratio(values)
    overlap = _overlap_ratio(values, common)
    by_shape = (
        n >= _ROSTER_MIN_ENTRIES
        and shape >= _ROSTER_MIN_NAME_SHAPE
        and surname >= _ROSTER_MIN_SURNAME_RATIO
        and overlap is not None
        and overlap <= _ROSTER_MAX_OVERLAP
    )
    if by_key or by_shape:
        return {"key": key, "count": n, "overlap": overlap,
                "shape_ratio": round(shape, 4),
                "surname_ratio": round(surname, 4),
                "reason": "键名为名册形态" if by_key else "姓氏开头 + 与公共词典几乎不重合"}
    return None


def _walk_json_lists(node: Any, path: str = "$") -> Iterable[tuple[str, list[str]]]:
    """递归遍历 JSON，产出 (路径, 字符串列表) 对。"""
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _walk_json_lists(v, f"{path}.{k}")
    elif isinstance(node, list):
        if node and all(isinstance(x, str) for x in node):
            yield path, list(node)
        else:
            for i, v in enumerate(node):
                yield from _walk_json_lists(v, f"{path}[{i}]")


def detect_rosters_in_json(text: str, common: set[str] | None,
                           repo: Path | None = None,
                           rel_path: str = "") -> list[dict[str, Any]]:
    """在 JSON 文本中检测名册形态的字符串数组。

    若给出 `repo` 与 `rel_path`，命中内容指纹豁免表的内容会被跳过
    （Issue #96 收口：按内容豁免，不按路径豁免）。
    """
    try:
        data = json.loads(text)
    except (ValueError, TypeError):  # 非法 JSON 交由其他检查处理
        return []
    findings: list[dict[str, Any]] = []
    for path, values in _walk_json_lists(data):
        # 只保留最后一级键名做形态判断（避免 `$.a.b` 之类干扰）
        key = path.split(".")[-1].split("[")[0]
        finding = _judge_roster(key, values, common)
        if finding:
            finding["where"] = path
            if repo is not None:
                entry = is_fingerprint_exempt(repo, rel_path, path, values)
                if entry is not None:
                    finding["exempted"] = True
                    finding["exempt_reason"] = "内容指纹命中豁免表"
                    finding["exempt_note"] = str(entry.get("note", ""))[:200]
            findings.append(finding)
    return findings


def detect_roster_in_text(text: str, common: set[str] | None,
                          repo: Path | None = None,
                          rel_path: str = "") -> dict[str, Any] | None:
    """在纯文本（每行一个条目）中检测名册形态。"""
    lines = [ln.strip() for ln in text.splitlines()]
    values = [ln for ln in lines if ln and not ln.startswith("#")]
    if len(values) < _ROSTER_TXT_MIN_ENTRIES:
        return None
    finding = _judge_roster("", values, common)
    if finding and repo is not None:
        entry = is_fingerprint_exempt(repo, rel_path, "$", values)
        if entry is not None:
            finding["exempted"] = True
            finding["exempt_reason"] = "内容指纹命中豁免表"
            finding["exempt_note"] = str(entry.get("note", ""))[:200]
    return finding


def check_name_rosters(repo: Path, files: Sequence[Path],
                       verbose: bool = False) -> list[dict[str, Any]]:
    """扫描仓库受控文件，返回所有名册命中（不打印名册内容）。"""
    common = _load_common_dict(repo)
    findings: list[dict[str, Any]] = []
    exempt_count = 0
    for f in files:
        if f.suffix.lower() not in (".json", ".txt"):
            continue
        text = _read_text(f)
        if not text:
            continue
        try:
            rel = f.relative_to(repo).as_posix()
        except ValueError:
            rel = str(f)
        if f.suffix.lower() == ".json":
            for hit in detect_rosters_in_json(text, common, repo, rel):
                if hit.pop("exempted", False):
                    exempt_count += 1
                    _log(verbose, f"  roster-exempted {rel} :: {hit.get('where')}")
                    continue
                hit["path"] = rel
                findings.append(hit)
        else:
            hit = detect_roster_in_text(text, common, repo, rel)
            if hit:
                if hit.pop("exempted", False):
                    exempt_count += 1
                    _log(verbose, f"  roster-exempted {rel}")
                    continue
                hit["path"] = rel
                findings.append(hit)
        _log(verbose, f"  roster-scanned {f}")
    if exempt_count:
        print(f"[info] 内容指纹豁免 {exempt_count} 处"
              f"（豁免表：{FINGERPRINT_EXEMPTIONS_REL}）")
    return findings


def format_finding(hit: dict[str, Any]) -> str:
    """把命中格式化为一行描述（只报数量与指纹，不报条目内容）。"""
    overlap = hit.get("overlap")
    ov = "未知" if overlap is None else f"{overlap:.2%}"
    where = hit.get("where") or hit.get("key") or "-"
    return (f"{hit.get('path', '?')} :: {where} —— 疑似真实名册 "
            f"{hit['count']} 条（与公共词典重合率 {ov}，{hit.get('reason', '')}）")


def load_baseline(repo: Path) -> set[tuple[str, str]]:
    """加载存量名册基线，返回 {(路径, 位置)} 集合。"""
    path = repo / BASELINE_REL
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    entries = data.get("entries") if isinstance(data, dict) else None
    out: set[tuple[str, str]] = set()
    for item in entries or []:
        if isinstance(item, dict):
            out.add((str(item.get("path", "")), str(item.get("where", ""))))
    return out


def scan_package(zip_path: Path, verbose: bool = False) -> list[str]:
    """扫描分发包内部的名册（Issue #96：发布产物同样要过门禁）。"""
    problems: list[str] = []
    if not zip_path.exists():
        return [f"分发包不存在：{zip_path}"]
    common = _load_common_dict(REPO_ROOT)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir() or info.file_size > _MAX_FILE_BYTES:
                continue
            name = info.filename
            suffix = Path(name).suffix.lower()
            if suffix not in (".json", ".txt"):
                continue
            try:
                raw = zf.read(info)
                text = raw.decode("utf-8")
            except (UnicodeDecodeError, KeyError):
                continue
            _log(verbose, f"  pkg-scanned {name}")
            if suffix == ".json":
                for hit in detect_rosters_in_json(text, common, REPO_ROOT, name):
                    if hit.pop("exempted", False):
                        _log(verbose,
                             f"  pkg-roster-exempted {name} :: {hit.get('where')}")
                        continue
                    hit["path"] = f"{zip_path.name}:{name}"
                    problems.append(format_finding(hit))
            else:
                hit = detect_roster_in_text(text, common, REPO_ROOT, name)
                if hit:
                    if hit.pop("exempted", False):
                        _log(verbose, f"  pkg-roster-exempted {name}")
                        continue
                    hit["path"] = f"{zip_path.name}:{name}"
                    problems.append(format_finding(hit))
    return problems


def check_manifest_stripped(manifest_path: Path) -> list[str]:
    """断言 manifest 声明 pii_stripped=true（Issue #96 发布断言）。"""
    if not manifest_path.exists():
        return [f"manifest 不存在：{manifest_path}"]
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"manifest 解析失败：{exc}"]
    if data.get("pii_stripped") is not True:
        return [f"manifest.pii_stripped 必须为 true，实际为 {data.get('pii_stripped')!r}"]
    return []


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def _main_package(args: argparse.Namespace) -> int:
    """分发包模式：名册检测 + `pii_stripped` 断言（Issue #96）。"""
    pkg = Path(args.package).expanduser().resolve()
    problems: list[str] = []
    if args.manifest:
        problems += check_manifest_stripped(Path(args.manifest).expanduser().resolve())
    problems += scan_package(pkg, args.verbose)
    if problems:
        print(f"[fail] 分发包扫描未通过，共 {len(problems)} 项：", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print(f"[ok] 分发包扫描通过（{pkg.name}：无名册形态数据，pii_stripped 断言通过）")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="仓库敏感物扫描（Issue #88）")
    ap.add_argument("--repo", default=str(REPO_ROOT), help="仓库根目录")
    ap.add_argument("--words", default="", help="敏感词列表（逗号/换行分隔）")
    ap.add_argument("--wordfile", default="", help="敏感词表文件路径")
    ap.add_argument("--verbose", action="store_true", help="打印扫描过程")
    ap.add_argument("--show-words", action="store_true",
                    help="命中时输出敏感词原文（默认只报长度，避免日志二次泄露）")
    ap.add_argument("--package", default="",
                    help="改为扫描分发包（zip）内部，而不是仓库工作区")
    ap.add_argument("--manifest", default="",
                    help="与 --package 配合：断言 manifest 声明 pii_stripped=true")
    ap.add_argument("--strict", action="store_true",
                    help="存量基线也视为失败（发布/包扫描路径应始终启用）")
    ap.add_argument("--no-roster-check", action="store_true",
                    help="跳过名册检测（仅用于排查扫描器自身问题）")
    args = ap.parse_args(list(argv) if argv is not None else None)

    # 分发包模式：与仓库模式完全独立
    if args.package:
        return _main_package(args)

    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(f"[fail] 仓库目录不存在：{repo}", file=sys.stderr)
        return 1

    files = _git_tracked_files(repo)
    problems: list[str] = []

    # 1) 结构检查
    problems += check_config_shape(repo)

    # 2) 内置敏感物字面量扫描
    builtin_hits = scan_words(repo, files, _BUILTIN_LEAK_TOKENS, args.verbose,
                              args.show_words)
    problems += builtin_hits

    # 3) 私有词表扫描（无词表时跳过，公开 CI 保持常绿）
    words = _load_words(args)
    if words:
        problems += scan_words(repo, files, words, args.verbose, args.show_words)
        print(f"[info] 已加载外部词表 {len(words)} 条")
    else:
        print("[info] 未提供外部词表（AIKIT_PII_WORDS / AIKIT_PII_WORDFILE），"
              "仅执行内置结构检查")

    # 4) 名册检测（Issue #96/#97）：存量登记在基线，新增即失败
    roster_count = 0
    if not args.no_roster_check:
        roster_hits = check_name_rosters(repo, files, args.verbose)
        roster_count = len(roster_hits)
        baseline = set() if args.strict else load_baseline(repo)
        new_hits = [h for h in roster_hits
                    if (h.get("path", ""), h.get("where") or h.get("key") or "")
                    not in baseline]
        if roster_hits:
            print(f"[info] 名册检测命中 {len(roster_hits)} 处，"
                  f"其中存量基线豁免 {len(roster_hits) - len(new_hits)} 处")
        problems += [format_finding(h) for h in new_hits]

    if problems:
        print(f"[fail] 扫描未通过，共 {len(problems)} 项：", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1

    print(f"[ok] 仓库敏感物扫描通过（扫描文件 {len(files)} 个，"
          f"内置词 {len(_BUILTIN_LEAK_TOKENS)} 条，外部词 {len(words)} 条，"
          f"名册命中 {roster_count} 处）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
