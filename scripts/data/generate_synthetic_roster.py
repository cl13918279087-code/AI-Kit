#!/usr/bin/env python3
"""合成名单生成器（Issue #96 仓库侧真实人名库外置/替换）。

【背景】
Issue #96 认定：`scripts/config.json` 的 `full_name_list` 内联 7,399 条
从客户文档采集的真实自然人姓名，随公开仓库与公开分发包一并外泄，
属 P0 个人信息泄露。

Issue 原文给出的处置建议第 4 条明确：
    「仓库侧：`scripts/config.json` 中的 `full_name_list` 改为**部署侧注入**
      （如 `AIKIT_FULL_NAME_LIST`），**仓库内只保留合成测试夹具**」

【本脚本的定位】
它**不生成**生产名单，而是把「合成夹具」从
→「真实名单的**字位统计结构**」重新组合出来，使仓库内的 `full_name_list`
变成一份：

  ① **可复现**：固定随机种子 + 固定采样顺序 → 任何人重跑得到同一份名单；
  ② **构造性零碰撞**：与真实姓名**既不精确重合、也不互为子串**——
     该性质由**字池构造**保证，不依赖任何排除集、指纹或明文名单
     （证明见 `_derive_name_char_pool()` 的 docstring）；
  ③ **与公共词典层零交集**：这是 Issue #55 的工程约束①——
     「词典层与 D16 全名库必须零交集」。同一字符串被两层争抢会让
     命中顺序决定输出，行为不可预期；
  ④ **保闸门**：派生出的三张聚合统计量表（`name_char_freq_map` /
     `surname_char_freq_map` / `attested_surnames`）仍可承载
     「名字位字频闸门」与「姓氏位闸门」的行为。

【为什么不直接内联空名单】
实测（Issue #96 落地过程）：把 `full_name_list` 直接置空后，
真名金标召回率由 **100% 掉到 55.5%**（157/283），跌破门禁下限 85%。
原因是 D16 精确全名层是召回的**主通道**，闸门层只能覆盖约一半。
因此仓库必须保留一份**不含真实姓名**的名单来维持召回。

【与部署侧注入的分工】
  · 仓库内（`full_name_list`）      → 本脚本产出的**合成夹具**，
                                       仅用于维持闸门与召回口径；
  · 部署侧（`AIKIT_FULL_NAME_LIST`） → **本行真实花名册**，
                                       内网投产时由部署方提供，覆盖合成夹具。

【两条名单通道】
本脚本同时产出两份合成夹具，二者**语义不同、约束不同**：

  · `full_name_list`（D16 精确层）
      —— 长度分布对齐历史真实名单，维持名字位字频闸门口径；
      —— 名字位字取自构造性零碰撞字池 C（公共词典字符 ∪ 姓氏池 − 真实名字位字）。

  · `extra_name_list`（D-5 兜底名单通道）
      —— Issue #60 的语义是「**人工确认真实姓名**」：名字位含生僻字、
         字频闸门救不回的漏脱修复；
      —— 因此其名字位字**必须落在冷档**（freq < 3 的名字位字），
         才能真正覆盖「字频闸门救不回」这一语义；
      —— 数量刻意取小（默认 24 条）——它是「精确例外清单」，
         不是召回主力，放太多会与 D16 层职责重叠；
      —— 边界比 D16 更宽（允许中文相邻），故条目必须**确凿是姓名形态**，
         不允许是通用词（否则会在业务语料里整词吃掉）。

【用法】
    python3 scripts/data/generate_synthetic_roster.py                # 打印统计
    python3 scripts/data/generate_synthetic_roster.py --out FILE     # 写出名单
    python3 scripts/data/generate_synthetic_roster.py --verify FILE  # 校验某份名单
    python3 scripts/data/generate_synthetic_roster.py --emit-extra   # 写出 extra 名单

【确定性保证】
随机种子固定为 `20261215`；候选池按确定顺序构造后采样，
因此不依赖 Python 的 `set` 迭代顺序 —— 跨版本、跨平台结果一致。
"""

from __future__ import annotations

import argparse
import collections
import json
import random
import sys
from pathlib import Path
from collections.abc import Sequence

REPO = Path(__file__).resolve().parent.parent.parent
DATA_DIR = REPO / "scripts" / "data"
COMMON_DICT = DATA_DIR / "common_name_dict.txt"
CONFIG_JSON = REPO / "scripts" / "config.json"

#: 固定随机种子——改动此值会改变合成名单，进而改变闸门行为，禁止随意修改。
SEED = 20261215

#: 合成名单允许的完整长度区间：2~7 字。
#: 与历史 D16 库的长度分布一致（4~7 字均为复姓姓名）。
NAME_LEN_MIN, NAME_LEN_MAX = 2, 7

#: 复姓集合——4 字及以上姓名只可能来自复姓（2 字姓 + 2 字及以上名）。
COMPOUND_SURNAMES = (
    "欧阳", "太史", "端木", "上官", "司马", "东方", "独孤", "南宫",
    "万俟", "闻人", "夏侯", "诸葛", "尉迟", "公羊", "赫连", "澹台",
    "皇甫", "宗政", "濮阳", "公冶", "太叔", "申屠", "公孙", "慕容",
    "仲孙", "钟离", "长孙", "宇斯", "司徒", "鲜于", "司空", "闾丘",
)

#: 历史 D16 库的长度分布（真实名单移除后仍以此为准，保证闸门口径不变）。
#: 真实分布：{2: 1991, 3: 5376, 4: 22, 5: 4, 6: 4, 7: 2}。
HISTORIC_LENGTH_QUOTA = {2: 1991, 3: 5376, 4: 22, 5: 4, 6: 4, 7: 2}

# ---------------------------------------------------------------------------
# extra_name_list（D-5 兜底名单通道）的合成参数
# ---------------------------------------------------------------------------

#: D-5 名单的条目数——刻意取小。
#:
#: 【为什么不能取大】
#: D-5 的语义是「**人工逐条确认**的真实姓名例外清单」，它的边界比 D16 更宽
#: （允许中文相邻，见 `common_rules._get_extra_name_re()`），因此每一条都要
#: 承担「确凿是姓名」的举证责任。条目一多，职责就与 D16 重叠，
#: 且「精确例外清单」一旦变成「批量召回名单」，其审计价值随之归零。
#: 24 条足够覆盖 Issue #60 §一 的验收规模（≥20 条）。
EXTRA_NAME_COUNT = 24

#: D-5 名单的条目长度分布——以 3 字为主。
#:
#: 【为什么 3 字为主】
#: 2 字名的误伤面远大于 3 字名（"白天"/"叶子"/"单元"这类通用词），
#: 而 D-5 层**没有** D16 那样的严格左边界；3 字名几乎不可能是常用词的一部分。
EXTRA_LENGTH_QUOTA = {3: EXTRA_NAME_COUNT}

#: D-5 名单名字位字的**档位约束**：必须落在冷档（freq < 3）。
#:
#: 【为什么必须冷档】
#: Issue #60 的原始缺陷是「名字位字频闸门救不回的漏脱」——
#: 即这些姓名的名字位用字在语料字频中为 0 / 极低，被闸门整名拦死。
#: 若合成 D-5 条目的名字位字落在 hot/warm 档，它压根不触发闸门，
#: 那它承载的就不是「闸门救不回」这一语义，而只是一条冗余的普通姓名。
#: 冷档约束让 D-5 名单**结构性地**对准它该覆盖的场景。
#:
#: 【档位口径与运行时一致】
#: hot = freq ≥ 12（尾字门槛）；warm = 3 ≤ freq < 12；cold = freq < 3。
#: 档位由 `scripts/common_rules.py` 的 `_get_gated_name_chars()` /
#: `_get_warm_name_chars()` 计算，本脚本直接调用以保证口径不漂移。
EXTRA_COLD_MAX_FREQ = 3

#: extra 名单的**独立随机种子**——与 D16 名单的种子分开，
#: 使两个名单的采样序列互不影响（改一个不会连带改动另一个）。
EXTRA_SEED = 20261216


def _load_common_dict(path: Path = COMMON_DICT) -> list[str]:
    """加载公共人名词典（Apache-2.0 公开语料）。"""
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        w = line.strip()
        if w and not w.startswith("#"):
            out.append(w)
    return out


#: 仓库内固化的字频档案（姓氏频次 + 名字位字频）。
#: 来源：真实名单的**单字频次**统计——属聚合统计量，不含姓名组合、
#: 不构成个人信息（与 Issue #96 允许入库的 `name_char_freq_map` 同类）。
FREQ_PROFILE = DATA_DIR / "surname_freq_profile.json"

#: 业务语料来源——用于「业务词冲突筛除」。
#:
#: 【为什么需要这一道】
#: 构造性零碰撞定理保证的是「合成名 ↔ 真实名册」零碰撞，但**不保证**
#: 「合成名 ↔ 业务用语」不冲突。真实案例：合成名「程范」恰好是业务词
#: 「流程**范**围」的子串 —— 精确全名通道会把它当成姓名吃掉，
#: 导致「流程范围」→「流XXX围」，在真实业务语料上产生 1/1200 误伤。
#:
#: 【判据】
#: 合成名 s 若是业务语料中某个**更长 gram** 的子串（即 s 会跨词边界），
#: 则 s 会被精确全名通道在非姓名位置命中 ⇒ 排除。
#:
#: 该判据只用**公开业务语料**（仓库内评测语料），不含任何真实姓名信息。
BIZ_CORPUS = REPO / "tests" / "benchmark" / "biz_corpus.json"
FALSE_POSITIVE_CORPUS = REPO / "tests" / "test_name_false_positive.py"


def _load_biz_grams(paths: Sequence[Path] | None = None) -> set[str]:
    """收集业务语料中的中文 2~4 字滑窗集合。"""
    import re

    if paths is None:
        paths = [BIZ_CORPUS]
    grams: set[str] = set()
    segments: list[str] = []
    for p in paths:
        if not p.exists():
            continue
        if p.suffix == ".json":
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, list):
                segments.extend(s for s in data if isinstance(s, str))
            elif isinstance(data, dict):
                segments.extend(s for s in data.values() if isinstance(s, str))
        else:
            try:
                text = p.read_text(encoding="utf-8")
            except OSError:
                continue
            # 只取被引号包裹的语料字面量，避免把源码标识符当语料
            for m in re.finditer(r"[\"']([^\"'\n]{2,300})[\"']", text):
                segments.append(m.group(1))
    for seg in segments:
        for run in re.findall(r"[一-龥]+", seg):
            for L in (2, 3, 4):
                for i in range(len(run) - L + 1):
                    grams.add(run[i:i + L])
    return grams


def _conflicting_names(names: Sequence[str], grams: set[str]) -> list[str]:
    """筛出「作为业务语料更长 gram 子串」的合成名（跨词边界风险）。"""
    longer: dict[str, set[str]] = {}
    for g in grams:
        for L in (2, 3, 4):
            for i in range(len(g) - L + 1):
                longer.setdefault(g[i:i + L], set()).add(g)
    out = []
    for n in names:
        hits = longer.get(n)
        if hits and any(len(x) > len(n) for x in hits):
            out.append(n)
    return out


def _load_veto_words() -> set[str]:
    """加载生僻名通道的「通用词否决表」（`name_rare_char_layer.veto_words`）。

    【为什么需要这一道】
    否决表里全是「姓 + GB2312 二级字」构成的**通用词**
    （丘壑 / 付梓 / 时髦 / 江豚 / 白暨豚 …），作用是让这些通用词在
    生僻名通道中**整词保留**。它与 D16 人名库**零交集**，是可公开的词表。

    但构造性零碰撞定理只保证「合成名 ↔ 真实名册」零碰撞，**不保证**
    「合成名 ↔ 否决表通用词」零冲突。真实案例：合成名「白暨」恰好是
    否决词「白暨豚」的前缀 —— 通用姓名规则会先匹配「白暨」把它吃掉，
    产出「关于XXX豚的说明」这类残尾形态（#57 同类缺陷），
    即否决表的保护**被合成名自己击穿**。

    故生成期须排除「是某个否决词的子串」的候选。
    """
    try:
        cfg = json.loads(CONFIG_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    layer = cfg.get("name_rare_char_layer") or {}
    return {w for w in (layer.get("veto_words") or []) if isinstance(w, str) and w}


def _veto_conflicting_names(names: Sequence[str], veto: set[str]) -> list[str]:
    """筛出「是某个否决词子串」的合成名（会击穿通用词否决保护）。"""
    if not veto:
        return []
    out = []
    for n in names:
        if any(w and n in w for w in veto):
            out.append(n)
    return out


def _name_part(name: str) -> str:
    """返回姓名的**名字位**部分（去掉姓位）。

    单姓名（2~3 字）→ 去掉首字；
    复姓名（4~7 字）→ 去掉 2 字复姓。

    【为什么要区分】零碰撞定理约束的是**名字位字**必须落在字池 C 内，
    而复姓的两个字都属于姓位——把它们算进名字位会误判「越池」。

    【长度守卫】只有 4 字及以上才可能是复姓：3 字名的前 2 字即使恰好
    构成复姓（如「欧阳X」），它仍是单姓 3 字名，名字位应含第 2 字。
    """
    if len(name) >= 4 and name[:2] in COMPOUND_SURNAMES:
        return name[2:]
    return name[1:]


def _load_freq_profile() -> dict:
    """载入字频档案（缺失时返回空 dict，调用方走退化路径）。"""
    if not FREQ_PROFILE.exists():
        return {}
    try:
        data = json.loads(FREQ_PROFILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_real_names() -> set[str]:
    """读取当前 config.json 中的名单（用于「与真实姓名零重合」校验）。

    **注意**：本函数只在**生成期**读取名单以做自检。
    仓库落地后真实名单已移除，本函数会自然返回空集——
    这不影响合成名单的确定性（候选池只由公开语料与字频档案决定）。
    """
    try:
        cfg = json.loads(CONFIG_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {n for n in (cfg.get("full_name_list") or []) if isinstance(n, str)}


def _derive_name_char_pool(profile: dict) -> list[str]:
    """推导合成名单的**名字位字池** C —— 零碰撞的构造性来源。

    【定义】
        N = 真实名册的**名字位字池**（`name_char_freq` 的键集合）
        S = 真实名册的**姓位字池**（`surname_freq` 的键集合）
        D = 公共词典 `common_name_dict.txt` 的全部中文字符集合
        C = (D ∪ S) − N

    【零碰撞定理】
    设 R 为真实名册条目集。构造合成名 `s = 姓位 + 名字位串`，
    要求 `名字位串` 的每个字都 ∈ C。则：

      (1) **零精确重合**：`s ≠ r`（∀r ∈ R）
          证明：R 中每条 r 的名字位字 ∈ N（由字频档案定义），
          而 s 的名字位字 ∈ C 且 C ∩ N = ∅（构造保证）。
          r 与 s 的名字位串均非空（真实名最短 2 字，合成名最短 2 字），
          故 r ≠ s。

      (2) **零子串包含**：`r ⊄ s`（∀r ∈ R）
          证明：设 r 是 s 的连续子串且 |r| ≥ 2（真实名最短 2 字）。
          s 的第 1 位是姓位，第 2 位起是名字位。r 长度 ≥2 ⟹
          r 必然覆盖 s 的第 2 位及之后 ⟹ r 含至少一个名字位字 c。
          由 (1) 同理，r 的名字位字 ∈ N ⟹ c ∈ N ∩ C = ∅，
          与 c ∈ C 矛盾。

    **因此该方案无需任何排除集、指纹或明文名单即可保证零碰撞**，
    仓库内不存在可被反向枚举的真实姓名信息。

    【为什么不用「指纹排除集」方案】
    排除集若含 2 字名指纹，攻击者可用 6763² ≈ 4570 万组合在数十秒内
    穷举反推原名 —— 等同明文泄漏。构造性方案从源头杜绝了这一风险。

    返回：排序后的 C 列表（确定性）。
    """
    name_chars = {k for k, v in (profile.get("name_char_freq") or {}).items()
                  if v > 0 and len(k) == 1}
    surname_chars = {k for k, v in (profile.get("surname_freq") or {}).items()
                     if v > 0 and len(k) == 1}
    if not name_chars:
        # 档案缺失时退化为「公共词典字符全集」——此时无零碰撞保证，
        # 调用方需配合 verify() 的重合校验人工确认。
        return sorted({c for w in _load_common_dict()
                       for c in w if "一" <= c <= "龥"})
    dict_chars = {c for w in _load_common_dict()
                  for c in w if "一" <= c <= "龥"}
    pool = (dict_chars | surname_chars) - name_chars
    return sorted(pool)


def _surname_pool(profile: dict) -> list[str]:
    """姓位字池——取自字频档案的姓位字集合（保持「像姓」的形态）。"""
    surname_chars = {k for k, v in (profile.get("surname_freq") or {}).items()
                     if v > 0 and len(k) == 1}
    if not surname_chars:
        surname_chars = set(COMPOUND_SURNAMES)
    return sorted(surname_chars)


def _sample_surnames(count: int, rnd: random.Random,
                     profile: dict, pool: Sequence[str]) -> list[str]:
    """按历史姓氏分布采样 `count` 个姓位字（确定性）。

    权重来自**仓库内固化的字频档案**，不读 `config.json` 的名单——
    保证名单落地后仍可复现。档案缺失时退化为在 `pool` 上均匀采样。
    """
    dist = profile.get("surname_freq")
    if not isinstance(dist, dict) or not dist:
        return [pool[rnd.randrange(len(pool))] for _ in range(count)]
    items = sorted(((k, int(v)) for k, v in dist.items() if v > 0),
                   key=lambda kv: (-kv[1], kv[0]))
    chars = [s for s, _ in items]
    total = sum(v for _, v in items)
    cum: list[float] = []
    acc = 0.0
    for _, v in items:
        acc += v / total
        cum.append(acc)
    cum[-1] = 1.0
    out: list[str] = []
    for _ in range(count):
        x = rnd.random()
        for c, t in zip(chars, cum, strict=True):
            if x <= t:
                out.append(c)
                break
        else:
            out.append(chars[-1])
    return out


def _sample_name_chars(count: int, rnd: random.Random,
                       pool: Sequence[str]) -> list[str]:
    """采样 `count` 个名字位用字（确定性）。

    用字**全部取自构造性零碰撞字池 C** —— 这是零碰撞定理的落点。
    """
    if not pool:
        raise SystemExit("名字位字池为空：请检查字频档案")
    return [pool[rnd.randrange(len(pool))] for _ in range(count)]


def build_synthetic_roster(
    target_lengths: Sequence[int] | None = None,
    exclude: set[str] | None = None,
    biz_conflict_filter: bool = True,
    veto_conflict_filter: bool = True,
) -> list[str]:
    """构造合成名单。

    `target_lengths` 为「每个长度需要多少条」的配额；None 表示用**内置的
    历史 D16 长度分布**（不读仓库配置，保证名单落地后仍可复现）。

    【零碰撞约束】产出的每个条目都必须：
      · 名字位字 ∈ C（构造性零碰撞字池，⇒ 与真实名册零碰撞）；
      · 不在公共词典中（Issue #55 工程约束①：词典层与 D16 库零交集）；
      · 不与已产出条目重复；
      · **不与业务语料中的更长词冲突**（`biz_conflict_filter=True` 时）——
        否则「流程范**围**」这类业务用语会被精确全名通道误吃；
      · **不是通用词否决词的子串**（`veto_conflict_filter=True` 时）——
        否则合成名会击穿生僻名通道的通用词否决保护（详见
        `_load_veto_words()` 的 docstring）。

    两个冲突筛除开关默认开启：判据只用仓库内公开业务语料与可公开的
    通用词否决表，不引入任何真实姓名信息，且只影响**是否保留**候选，
    不影响候选采样顺序 ⇒ 名单仍然完全可复现。
    """
    exclude = set(exclude) if exclude is not None else set()
    common = set(_load_common_dict())

    if target_lengths is None:
        target_lengths = dict(HISTORIC_LENGTH_QUOTA)

    rnd = random.Random(SEED)  # noqa: S311 — 固定种子合成夹具生成，非安全用途，需可复现
    profile = _load_freq_profile()
    name_pool = _derive_name_char_pool(profile)
    surn_pool = _surname_pool(profile)

    # 业务词冲突集：合成名若是业务语料中更长 gram 的子串 ⇒ 排除
    conflict_grams: set[str] = set()
    if biz_conflict_filter:
        conflict_grams = _load_biz_grams()

    # 否决词冲突集：合成名若是通用词否决词的子串 ⇒ 排除
    veto_words: set[str] = set()
    if veto_conflict_filter:
        veto_words = _load_veto_words()

    out: list[str] = []
    seen: set[str] = set()

    for length in sorted(target_lengths):
        need = target_lengths[length]
        if length <= 3:
            cands = _flat_candidates(length, need, rnd, common, exclude, seen,
                                     name_pool, surn_pool, profile)
        else:
            cands = _compound_candidates(length, need, rnd, common, exclude,
                                        seen, name_pool, surn_pool)
        taken = 0
        for cand in cands:
            if taken >= need:
                break
            if cand in seen or cand in common or cand in exclude:
                continue
            if conflict_grams:
                if _conflicting_names([cand], conflict_grams):
                    continue
            if veto_words:
                if _veto_conflicting_names([cand], veto_words):
                    continue
            seen.add(cand)
            out.append(cand)
            taken += 1
        if taken < need:
            raise SystemExit(
                f"长度 {length} 的候选不足：需要 {need} 条，仅有 {taken} 条"
            )
    return out


def _flat_candidates(length: int, need: int, rnd: random.Random,
                     common: set[str], exclude: set[str],
                     seen: set[str], name_pool: Sequence[str],
                     surn_pool: Sequence[str],
                     profile: dict) -> list[str]:
    """构造 2~3 字候选（姓位 + (length-1) 个名字位字）。

    名字位字全部取自零碰撞字池 C ⇒ 候选与真实名册零碰撞。
    """
    out: list[str] = []
    attempts = 0
    max_attempts = need * 300
    while len(out) < need * 20 and attempts < max_attempts:
        attempts += 1
        surname = _sample_surnames(1, rnd, profile, surn_pool)[0]
        tail = "".join(_sample_name_chars(length - 1, rnd, name_pool))
        cand = surname + tail
        if cand in common or cand in exclude or cand in seen:
            continue
        out.append(cand)
    return out


def _compound_candidates(length: int, need: int, rnd: random.Random,
                          common: set[str], exclude: set[str],
                          seen: set[str], name_pool: Sequence[str],
                          surn_pool: Sequence[str]) -> list[str]:
    """构造 ≥4 字候选（复姓 + (length-2) 字名）。

    复姓取自 `COMPOUND_SURNAMES`（公开常识的百家姓复姓），
    名字位字同样取自零碰撞字池 C。
    """
    out: list[str] = []
    attempts = 0
    max_attempts = need * 500
    surnames = list(COMPOUND_SURNAMES)
    while len(out) < need * 20 and attempts < max_attempts:
        attempts += 1
        surname = surnames[attempts % len(surnames)]
        tail = "".join(_sample_name_chars(length - 2, rnd, name_pool))
        cand = surname + tail
        if cand in common or cand in exclude or cand in seen:
            continue
        out.append(cand)
    return out


def _runtime_name_char_freq() -> dict[str, int]:
    """载入运行时**名字位字频表**（`config.json` 的 `name_char_freq_map`）。

    【为什么读运行时而不是档案】
    档位判定（hot / warm / cold）由运行时字频表决定，而不是由本脚本
    生成的名单自举——因为**字频表在 Issue #96 之后仍是历史 F∪E 口径**
    （见 #174：显式统计表必须优先保留，不能用合成名单重新派生覆盖）。
    若本脚本用合成名单自举字频，会得到「全部冷档」的退化分布，
    使「冷档约束」失去区分力。
    """
    try:
        cfg = json.loads(CONFIG_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    raw = cfg.get("name_char_freq_map") or {}
    return {k: int(v) for k, v in raw.items()
            if isinstance(k, str) and len(k) == 1 and isinstance(v, (int, float))}


def _cold_name_chars() -> list[str]:
    """返回**冷档**名字位字（freq < EXTRA_COLD_MAX_FREQ）。

    【冷档口径】
    hot = freq ≥ 12（尾字门槛）；warm = 3 ≤ freq < 12；cold = freq < 3。
    这里直接用 `freq < 3` 表达冷档，与 `common_rules.py` 的分档一致
    （该文件的 warm 下界也是 3）。
    """
    freq = _runtime_name_char_freq()
    return sorted(ch for ch, n in freq.items() if n < EXTRA_COLD_MAX_FREQ)


def build_synthetic_extra_names(count: int = EXTRA_NAME_COUNT,
                                exclude: set[str] | None = None) -> list[str]:
    """构造合成 `extra_name_list`（D-5 兜底名单通道）。

    与 `build_synthetic_roster()` 的差异（这是**语义差异**，不是参数差异）：

      1. **名字位字取冷档**（freq < 3）——对准 Issue #60 的原始缺陷语义
         （「字频闸门救不回的漏脱」）。取 hot/warm 档会让 D-5 名单
         退化成一条冗余的普通姓名，失去它作为「闸门例外清单」的职责。
      2. **不走零碰撞字池 C**——C 的构造目标是「与真实名册零碰撞」，
         而 D-5 名单的真身本就是「真实姓名例外清单」；它需要的是
         「与公共词典层零交集」（Issue #55 工程约束①），不是「与真实名册零碰撞」。
         真实名单已从仓库移除，两侧零交集可由 verify 独立复现。
      3. **必须与 D16 名单去重**——两者都进 D16 精确层，重复即浪费条目。
      4. **必须不是通用词**——D-5 层的边界允许中文相邻，通用词被误判
         会在业务语料里整词吃掉（如「包公祠」）。故排除公共词典、
         通用词否决表、业务语料跨词冲突项。

    返回：确定性排序后的条目列表。
    """
    exclude = set(exclude) if exclude is not None else set()
    common = set(_load_common_dict())
    freq = _runtime_name_char_freq()
    cold = _cold_name_chars()
    if not cold:
        raise SystemExit("冷档名字位字池为空：请检查 config.json 的 name_char_freq_map")

    profile = _load_freq_profile()
    surn_pool = _surname_pool(profile)
    veto = _load_veto_words()
    grams = _load_biz_grams()

    rnd = random.Random(EXTRA_SEED)  # noqa: S311 — 固定种子合成夹具生成，非安全用途，需可复现
    out: list[str] = []
    seen: set[str] = set()

    need = count
    attempts = 0
    max_attempts = need * 4000
    while len(out) < need and attempts < max_attempts:
        attempts += 1
        surname = _sample_surnames(1, rnd, profile, surn_pool)[0]
        # 名字位取**两个**冷档字——三字名的名字位需整体落在冷档，
        # 只取一个冷档字会让另一字落在 hot/warm 档，语义被稀释。
        tail = "".join(rnd.choice(cold) for _ in range(2))
        cand = surname + tail
        if cand in common or cand in exclude or cand in seen:
            continue
        if len(cand) != 3:
            continue
        # 名字位两字都必须是冷档
        if any(freq.get(ch, 0) >= EXTRA_COLD_MAX_FREQ for ch in cand[1:]):
            continue
        # 否决表保护不能被击穿
        if _veto_conflicting_names([cand], veto):
            continue
        # 业务语料跨词冲突
        if _conflicting_names([cand], grams):
            continue
        seen.add(cand)
        out.append(cand)

    if len(out) < need:
        raise SystemExit(
            f"冷档候选不足：需要 {need} 条，仅产出 {len(out)} 条"
            f"（冷档字池 {len(cold)} 字）")
    return out


def compute_stats(names: Sequence[str]) -> dict:
    """计算三张聚合统计量表（与 `common_rules.py` 的自举口径一致）。"""
    name_freq = collections.Counter()
    surname_freq = collections.Counter()
    for n in names:
        for ch in n[1:]:
            name_freq[ch] += 1
        surname_freq[n[0]] += 1
    return {
        "name_char_freq_map": dict(
            sorted(name_freq.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "surname_char_freq_map": dict(
            sorted(surname_freq.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "attested_surnames": "".join(
            sorted({n[0] for n in names if len(n) >= 2})
        ),
    }


def verify(path: Path, real_names: set[str] | None = None) -> int:
    """校验一份名单是否为合格的合成夹具。返回退出码。"""
    names = [
        ln.strip()
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    problems: list[str] = []

    if len(names) != len(set(names)):
        problems.append("名单内存在重复条目")
    bad_shape = [n for n in names
                 if not (NAME_LEN_MIN <= len(n) <= NAME_LEN_MAX)
                 or not all("一" <= c <= "龥" for c in n)]
    if bad_shape:
        problems.append(
            f"存在非「{NAME_LEN_MIN}~{NAME_LEN_MAX} 字纯中文」条目：{len(bad_shape)} 条"
        )

    common = set(_load_common_dict())
    # Issue #55 工程约束①：词典层与 D16 库必须零交集。
    clash = set(names) & common
    if clash:
        problems.append(
            f"与公共词典重合 {len(clash)} 条（违反 Issue #55 零交集约束）"
        )

    # 构造性零碰撞校验：名字位字必须全部落在零碰撞字池 C 内。
    # 注意：复姓名的姓位占 2 字，名字位从索引 2 起（见 _name_part）。
    profile = _load_freq_profile()
    pool = set(_derive_name_char_pool(profile))
    off_pool = [n for n in names
                if any(ch not in pool for ch in _name_part(n))]
    if off_pool:
        problems.append(
            f"有 {len(off_pool)} 条的名字位字越出零碰撞字池"
            f"（⇒ 可能与真实名册碰撞）"
        )

    if real_names:
        clash_real = set(names) & real_names
        if clash_real:
            problems.append(f"与真实名单精确重合 {len(clash_real)} 条")
        sub = [(n, r) for n in names for r in real_names if r in n]
        if sub:
            problems.append(f"含真实名单条目作为子串 {len(sub)} 处")

    # 业务词冲突校验：合成名若是业务语料中更长 gram 的子串 ⇒ 会跨词误伤。
    grams = _load_biz_grams()
    conflict = _conflicting_names(names, grams)
    if conflict:
        problems.append(
            f"有 {len(conflict)} 条与业务用语跨词冲突（会被精确通道误吃）"
        )

    # 通用词否决表冲突校验：合成名若是否决词的子串 ⇒ 击穿否决保护。
    veto_words = _load_veto_words()
    veto_conflict = _veto_conflicting_names(names, veto_words)
    if veto_conflict:
        problems.append(
            f"有 {len(veto_conflict)} 条与通用词否决表冲突（会击穿否决保护）"
        )

    print(f"名单：{path}")
    print(f"  条目数        ：{len(names)}")
    print(f"  长度分布      ：{dict(collections.Counter(len(n) for n in names))}")
    print(f"  公共词典重合  ：{len(clash)} 条（须为 0）")
    print(f"  零碰撞字池    ：{len(pool)} 字")
    print(f"  姓位字池      ：{len({n[0] for n in names})} 字")
    print(f"  名字位字池    ：{len({c for n in names for c in n[1:]})} 字")
    print(f"  业务词冲突    ：{len(conflict)} 条（须为 0）")
    print(f"  否决词冲突    ：{len(veto_conflict)} 条（须为 0）")
    if problems:
        print("[fail] 校验未通过：")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("[ok] 校验通过：合成夹具合格")
    return 0


def verify_extra(path: Path, d16_names: set[str] | None = None) -> int:
    """校验一份 `extra_name_list`（D-5 通道）是否为合格的合成夹具。

    与 `verify()` 的差异（D-5 的约束集不同）：

      · **不校验「零碰撞字池」**——D-5 名单不要求与真实名册零碰撞，
        它本身就是「确认真名例外清单」的语义载体；
      · **额外校验「冷档约束」**——名字位两字必须落在冷档（freq < 3），
        否则它就不承载「字频闸门救不回」这一语义；
      · **额外校验「与 D16 去重」**——两者都进精确层，重复即浪费条目；
      · **额外校验「不得为通用词」**——D-5 层边界宽，通用词会被整词吃掉。
    """
    names = [
        ln.strip()
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    problems: list[str] = []

    if len(names) != len(set(names)):
        problems.append("名单内存在重复条目")
    bad_shape = [n for n in names
                 if not (NAME_LEN_MIN <= len(n) <= NAME_LEN_MAX)
                 or not all("一" <= c <= "龥" for c in n)]
    if bad_shape:
        problems.append(
            f"存在非「{NAME_LEN_MIN}~{NAME_LEN_MAX} 字纯中文」条目：{len(bad_shape)} 条"
        )

    common = set(_load_common_dict())
    clash = set(names) & common
    if clash:
        problems.append(
            f"与公共词典重合 {len(clash)} 条（违反 Issue #55 零交集约束）"
        )

    freq = _runtime_name_char_freq()
    off_cold = [n for n in names
                if any(freq.get(ch, 0) >= EXTRA_COLD_MAX_FREQ for ch in _name_part(n))]
    if off_cold:
        problems.append(
            f"有 {len(off_cold)} 条的名字位字不在冷档"
            f"（freq ≥ {EXTRA_COLD_MAX_FREQ}）——不承载「闸门救不回」语义"
        )

    if d16_names:
        dup = set(names) & d16_names
        if dup:
            problems.append(f"与 D16 名单重复 {len(dup)} 条")

    grams = _load_biz_grams()
    conflict = _conflicting_names(names, grams)
    if conflict:
        problems.append(
            f"有 {len(conflict)} 条与业务用语跨词冲突（会被精确通道误吃）"
        )

    veto_words = _load_veto_words()
    veto_conflict = _veto_conflicting_names(names, veto_words)
    if veto_conflict:
        problems.append(
            f"有 {len(veto_conflict)} 条与通用词否决表冲突（会击穿否决保护）"
        )

    print(f"D-5 名单：{path}")
    print(f"  条目数        ：{len(names)}")
    print(f"  长度分布      ：{dict(collections.Counter(len(n) for n in names))}")
    print(f"  公共词典重合  ：{len(clash)} 条（须为 0）")
    print(f"  冷档违例      ：{len(off_cold)} 条（须为 0）")
    print(f"  业务词冲突    ：{len(conflict)} 条（须为 0）")
    print(f"  否决词冲突    ：{len(veto_conflict)} 条（须为 0）")
    if problems:
        print("[fail] 校验未通过：")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("[ok] 校验通过：D-5 合成夹具合格")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="合成名单生成器（Issue #96）")
    ap.add_argument("--out", default="", help="写出名单（每行一个姓名）")
    ap.add_argument("--verify", default="", help="校验指定名单文件")
    ap.add_argument("--emit-extra", action="store_true",
                    help="生成并写出 D-5（extra_name_list）合成名单")
    ap.add_argument("--out-extra", default="",
                    help="D-5 名单输出路径（配合 --emit-extra）")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出统计量表")
    args = ap.parse_args(list(argv) if argv is not None else None)

    if args.verify:
        return verify(Path(args.verify).expanduser())

    if args.emit_extra:
        d16 = set(_load_real_names())
        extra = build_synthetic_extra_names(exclude=d16)
        target = args.out_extra or "scripts/data/extra_name_list.txt"
        out = Path(target).expanduser()
        out.write_text("\n".join(extra) + "\n", encoding="utf-8")
        print(f"已写出：{out}（{len(extra)} 条）")
        return verify_extra(out, d16_names=d16)

    names = build_synthetic_roster()
    if args.out:
        out = Path(args.out).expanduser()
        out.write_text("\n".join(names) + "\n", encoding="utf-8")
        print(f"已写出：{out}（{len(names)} 条）")

    stats = compute_stats(names)
    print(f"合成名单条目数：{len(names)}")
    print(f"长度分布：{dict(collections.Counter(len(n) for n in names))}")
    print(f"姓位字池：{len(stats['surname_char_freq_map'])} 字")
    print(f"名字位字池：{len(stats['name_char_freq_map'])} 字")
    if args.json:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
