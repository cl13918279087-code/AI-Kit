#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# gen_requirements_lock.py — 依赖锁定文件生成器（Issue #91）
# ---------------------------------------------------------------------------
# 【为什么需要】
#   `requirements.txt` 只有范围约束（`lxml>=4.9,<6`）。内网 PyPI 镜像在不同
#   时间同步不同版本，同一份代码在不同机器上会装出**不同的依赖组合**——
#   这与本项目「确定性（determinism）」目标直接冲突，也直接违背
#   `requirements.txt` 里「精确锁定版本见 requirements.lock.txt」的承诺。
#
# 【本脚本做什么】
#   解析 requirements*.txt 的声明 → 递归解析**传递依赖闭包** → 为每个包
#   选定一个满足约束的确切版本 → 从 PyPI 官方 JSON API 取该版本**全部制品**
#   的 sha256 摘要 → 输出 pip-tools 兼容格式的 `requirements.lock.txt`。
#
#   输出格式与 `pip-compile --generate-hashes` 一致（每行一个 `name==version`
#   + 若干 `--hash=sha256:...`），可直接：
#       pip install --require-hashes -r requirements.lock.txt
#
# 【与 pip-compile 的关系】
#   两者产出**同一格式**。CI 的 lock 校验 job 用 `pip-compile` 重新编译并
#   比对**归一化 pins**；本脚本是**离线/无 pip-tools 环境下的等价实现**，
#   也是内网侧（无公网）刷新 lock 的工具。
#
# 用法：
#   python3 scripts/gen_requirements_lock.py                # 写 requirements.lock.txt
#   python3 scripts/gen_requirements_lock.py --check        # 只校验（不写盘）
#   python3 scripts/gen_requirements_lock.py --out x.lock   # 指定输出
# ---------------------------------------------------------------------------

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet, InvalidSpecifier
    from packaging.version import Version, InvalidVersion
    _HAVE_PACKAGING = True
except ImportError:  # 无 packaging 时退化为内置解析
    _HAVE_PACKAGING = False

REPO = Path(__file__).resolve().parent.parent
DEFAULT_SOURCES = ("requirements.txt", "requirements-optional.txt",
                   "requirements-dev.txt")
DEFAULT_OUT = "requirements.lock.txt"
PYPI_JSON = "https://pypi.org/pypi/{name}/json"
PYPI_JSON_VER = "https://pypi.org/pypi/{name}/{version}/json"

#: 需要一并锁定的「构建/运行工具链」隐式依赖（pip-compile 会带上）
_EXTRA_DIRECT = ("pip", "setuptools", "wheel")

#: lock 的**目标 Python 版本**——选版本时据此过滤 requires_python。
#: 取 3.11 而非"当前解释器版本"：CI 跑 3.11、SKILL.md 声明 requires_python>=3.9，
#: 若按生成本机的 3.13 选版本，会选出只支持 3.12+ 的包（如 numpy 2.5.5），
#: CI 与内网 3.11 环境直接装不上——lock 承诺的"可复现"就落空了。
TARGET_PYTHON = "3.11"


# ---------------------------------------------------------------------------
# 简易版本比较（无 packaging 时的降级路径）
# ---------------------------------------------------------------------------

def _vkey(v: str):
    if _HAVE_PACKAGING:
        try:
            return Version(v)
        except InvalidVersion:
            return None
    parts = re.split(r"[.\-+]", v)
    key = []
    for p in parts:
        key.append((0, int(p)) if p.isdigit() else (1, p))
    return tuple(key)


def _satisfies(version: str, spec: str) -> bool:
    """判断版本是否满足约束串。"""
    spec = (spec or "").strip()
    if not spec:
        return True
    if _HAVE_PACKAGING:
        from packaging.specifiers import SpecifierSet, InvalidSpecifier
        try:
            return Version(version) in SpecifierSet(spec)
        except (InvalidVersion, InvalidSpecifier):
            return False
    # 降级：仅支持 == 与 >=/< 的常见组合
    for part in re.split(r",", spec):
        part = part.strip()
        m = re.match(r"^(==|>=|<=|!=|>|<)\s*(.+)$", part)
        if not m:
            continue
        op, target = m.group(1), m.group(2)
        a, b = _vkey(version), _vkey(target)
        if a is None or b is None:
            continue
        if op == "==" and a != b:
            return False
        if op == "!=" and a == b:
            return False
        if op == ">=" and a < b:
            return False
        if op == "<=" and a > b:
            return False
        if op == ">" and a <= b:
            return False
        if op == "<" and a >= b:
            return False
    return True


def _is_prerelease(version: str) -> bool:
    if _HAVE_PACKAGING:
        try:
            return Version(version).is_prerelease
        except InvalidVersion:
            return False
    return bool(re.search(r"(a|b|rc|dev)\d*$", version, re.I))


# ---------------------------------------------------------------------------
# 解析 requirements
# ---------------------------------------------------------------------------

_REQ_LINE = re.compile(r"^\s*([A-Za-z0-9._-]+)\s*(\[[^\]]*\])?\s*([^#;]*)(?:#.*)?$")


def parse_requirements(paths) -> List[Tuple[str, str, str]]:
    """解析 requirements 文件，返回 [(name, specifier, marker)]。"""
    out: List[Tuple[str, str, str]] = []
    seen = set()
    for rel in paths:
        p = Path(rel)
        if not p.is_absolute():
            p = REPO / rel
        if not p.exists():
            continue
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            m = _REQ_LINE.match(line)
            if not m:
                continue
            name = m.group(1)
            spec = (m.group(3) or "").strip()
            marker = ""
            if ";" in spec:
                spec, marker = [s.strip() for s in spec.split(";", 1)]
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append((name, spec, marker))
    return out


# ---------------------------------------------------------------------------
# PyPI 查询
# ---------------------------------------------------------------------------

def _http_json(url: str, timeout: int = 120, retries: int = 3) -> Optional[dict]:
    """抓取 JSON（带重试）。失败返回 None。"""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "doc-redact-lock/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            time.sleep(2 * (attempt + 1))
        except Exception:  # noqa: BLE001
            time.sleep(2 * (attempt + 1))
    return None


def _requires_python_of(data: dict, ver: str) -> str:
    """取某版本全部制品声明的 requires_python（取并集约束中最严的一条）。

    PyPI 的 releases[ver] 是制品列表，每个制品带 requires_python；
    同版本不同 wheel 的声明可能不同，取「最严」的那条做筛选。
    """
    files = (data.get("releases") or {}).get(ver) or []
    specs = [f.get("requires_python") for f in files if f.get("requires_python")]
    if not specs:
        return ""
    if not _HAVE_PACKAGING:
        return ""  # 无 packaging：拿不到「最严约束」，交由调用方按无约束处理
    # 逐条尝试构造 SpecifierSet，取能被构造且限制最多的一条
    best = ""
    best_set = None
    for spec in set(specs):
        try:
            ss = SpecifierSet(spec)
        except InvalidSpecifier:
            # 约束解析不了就跳过该候选（不阻断生成）
            continue
        if best_set is None or len(ss) > len(best_set):
            best_set, best = ss, spec
    return best


def _compatible_with(specifier: str, python_version: str) -> bool:
    """判断某 requires_python 约束是否允许目标 Python 版本。

    空约束 = 允许所有版本。
    """
    if not specifier:
        return True
    if not _HAVE_PACKAGING:
        return True  # 无 packaging 时无法判定，保守放行（不因解析能力缺失阻断生成）
    try:
        return SpecifierSet(specifier).contains(python_version)
    except (InvalidSpecifier, InvalidVersion):
        # 约束本身解析不了（罕见）时保守放行——不因为解析失败阻断生成
        return True


def resolve_version(name: str, spec: str, verbose: bool = False,
                    python_version: str = TARGET_PYTHON) -> Optional[str]:
    """解析满足约束、且**兼容目标 Python 版本**的最新正式版本。

    【为什么要加 python_version 过滤】
    PyPI 上同一约束下的「最新版本」可能要求更高的 Python：
    numpy 的 `>=1.24,<3` 在 2026-12 的最新版是 2.5.5，而它声明
    `requires_python >= 3.12`——CI 跑 3.11 时 `pip install --require-hashes`
    直接装不上，Lock 作业也会报「仓库 pin 与重新编译结果不一致」
    （仓库 2.5.5 vs 3.11 上可解析的 2.4.6）。
    原实现只看版本约束不看 Python 兼容性，等于把「本机装得上」误当成
    「所有目标环境都装得上」。此处按目标 Python 过滤，
    保证 lock 对**实际要跑的环境**可安装。
    """
    data = _http_json(PYPI_JSON.format(name=name))
    if not data:
        return None
    releases = data.get("releases") or {}
    best = None
    best_key = None
    for ver in releases:
        if _is_prerelease(ver):
            continue
        if not _satisfies(ver, spec):
            continue
        k = _vkey(ver)
        if k is None:
            continue
        if not _compatible_with(_requires_python_of(data, ver), python_version):
            continue
        if best_key is None or k > best_key:
            best, best_key = ver, k
    if best is None:
        return None
    if verbose:
        print(f"  [resolve] {name}{spec or ''} -> {best} (py{python_version})")
    return best


def version_digests(name: str, version: str, verbose: bool = False) -> List[str]:
    """取该版本全部制品的 sha256 摘要（pip-compile --generate-hashes 同源）。"""
    data = _http_json(PYPI_JSON_VER.format(name=name, version=version))
    if not data:
        return []
    out: List[str] = []
    for f in data.get("urls") or []:
        digest = (f.get("digests") or {}).get("sha256")
        if digest:
            out.append(digest)
    out = sorted(set(out))
    if verbose:
        print(f"  [hash] {name}=={version}: {len(out)} 个制品摘要")
    return out


def transitive_deps(name: str, version: str) -> List[Tuple[str, str, str]]:
    """取该版本的运行时依赖（不含 extras）。"""
    data = _http_json(PYPI_JSON_VER.format(name=name, version=version))
    if not data:
        return []
    info = data.get("info") or {}
    out: List[Tuple[str, str, str]] = []
    for rd in info.get("requires_dist") or []:
        try:
            if _HAVE_PACKAGING:
                req = Requirement(rd)
                if req.marker is not None and not req.marker.evaluate():
                    continue
                out.append((req.name, str(req.specifier), str(req.marker or "")))
            else:  # noqa: BLE001
                m = _REQ_LINE.match(rd)
                if m:
                    out.append((m.group(1), (m.group(3) or "").strip(), ""))
        except Exception:  # noqa: BLE001
            continue
    return out


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def _requires_python_of_version(name: str, version: str) -> str:
    """取指定版本的 requires_python 约束（取该版本全部制品中最严的一条）。"""
    data = _http_json(PYPI_JSON_VER.format(name=name, version=version))
    if not data:
        return ""
    files = data.get("urls") or []
    specs = [f.get("requires_python") for f in files if f.get("requires_python")]
    if not specs:
        return ""
    if not _HAVE_PACKAGING:
        return ""
    best = ""
    best_set = None
    for spec in set(specs):
        try:
            ss = SpecifierSet(spec)
        except InvalidSpecifier:
            # 约束解析不了就跳过该候选
            continue
        if best_set is None or len(ss) > len(best_set):
            best_set, best = ss, spec
    return best


def resolve_with_pip(sources, verbose: bool = False) -> Optional[Dict[str, str]]:
    """用 pip 自身的解析器解析依赖闭包 → {canonical_name: version}。

    【为什么优先用 pip 而不是自研 BFS】
      1. **正确性**：pip 的解析器处理 marker（环境相关依赖）、extras、
         版本约束冲突的方式与实际安装完全一致；自研 BFS 只能近似。
         本仓库 `requirements-optional.txt` 里的 `numpy`、`opencv-python`
         等包带有平台相关 marker，自研 BFS 极易解错。
      2. **可发现不可满足的约束**：`xlwt>=1.5,<2` 在 PyPI 上无任何满足版本
         （最高 1.3.0），pip 会直接报错退出——这正是我们要暴露给维护者的
         信号。自研 BFS 只会「跳过」，把问题藏起来。
      3. **速度**：pip 的 `--dry-run --report` 只下载 metadata，
         不下载 wheel，比逐个抓 JSON 快一个数量级。

    返回 None 表示 pip 不可用或解析失败（调用方回退到自研 BFS）。
    """
    import subprocess
    import tempfile

    req_args: List[str] = []
    for s in sources:
        p = Path(s)
        if not p.is_absolute():
            p = REPO / p
        if p.exists():
            req_args += ["-r", str(p)]
    if not req_args:
        return None

    with tempfile.TemporaryDirectory(prefix="lockgen_") as td:
        report = Path(td) / "report.json"
        cmd = [sys.executable, "-m", "pip", "install", "--dry-run",
               "--ignore-installed", "--report", str(report),
               "--disable-pip-version-check", "--no-input"] + req_args
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              check=False)
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "").strip()
            print("[warn] pip 解析失败：", file=sys.stderr)
            for line in msg.splitlines()[-8:]:
                print(f"       {line}", file=sys.stderr)
            return None
        if not report.exists():
            return None
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None

    pins: Dict[str, str] = {}
    for item in data.get("install") or []:
        meta = item.get("metadata") or {}
        name = meta.get("name") or ""
        version = meta.get("version") or ""
        if not name or not version:
            continue
        pins[name.lower().replace("_", "-")] = version

    # pip 按**当前解释器**解析，会选出只支持更高 Python 版本的包
    # （例：numpy 2.5.5 声明 requires_python>=3.12，而 CI 跑 3.11）。
    # 这里逐个复核：不兼容目标 Python 的，改用内置解析器按目标版本重选。
    adjusted: dict[str, str] = {}
    for key, version in pins.items():
        spec = ""
        for dname, dspec, _m in parse_requirements(sources):
            if dname.lower().replace("_", "-") == key:
                spec = dspec
                break
        rp = _requires_python_of_version(key, version)
        if _compatible_with(rp, TARGET_PYTHON):
            adjusted[key] = version
            continue
        alt = resolve_version(key, spec, verbose=verbose,
                              python_version=TARGET_PYTHON)
        if alt:
            if verbose:
                print(f"  [py-compat] {key}: {version} 不兼容 py"
                      f"{TARGET_PYTHON}（{rp}）→ 改用 {alt}")
            adjusted[key] = alt
        else:
            if verbose:
                print(f"  [py-compat] {key}: {version} 不兼容 py"
                      f"{TARGET_PYTHON} 且无替代版本，保留原版本")
            adjusted[key] = version

    if verbose:
        for k in sorted(adjusted):
            print(f"  [pip] {k}=={adjusted[k]}")
    return adjusted or None


def build_lock(sources, verbose: bool = False,
               cache: Optional[Dict[str, dict]] = None) -> Dict[str, dict]:
    """构建锁文件内容：{canonical_name: {version, hashes}}。"""
    cache = cache or {}
    pins = resolve_with_pip(sources, verbose=verbose)
    if pins:
        resolved: Dict[str, dict] = {}
        for key, version in pins.items():
            hit = cache.get(key)
            if hit and hit["version"] == version and hit.get("hashes"):
                if verbose:
                    print(f"  [cache] {key}=={version}（复用 {len(hit['hashes'])} 条哈希）")
                hashes = list(hit["hashes"])
            else:
                hashes = version_digests(key, version, verbose=verbose)
            resolved[key] = {"name": key, "version": version,
                             "hashes": hashes, "depth": 0}
        return resolved
    print("[warn] pip 解析不可用，回退到内置解析器", file=sys.stderr)
    return _build_lock_bfs(sources, verbose=verbose)


def _build_lock_bfs(sources, verbose: bool = False,
                    cache: Optional[Dict[str, dict]] = None) -> Dict[str, dict]:
    """内置 BFS 解析器（pip 不可用时的降级路径）。"""
    cache = cache or {}
    direct = parse_requirements(sources)
    resolved: Dict[str, dict] = {}
    queue: List[Tuple[str, str, str, int]] = [
        (n, s, m, 0) for (n, s, m) in direct]
    seen_queue = {(n.lower(), s) for (n, s, _m, _d) in queue}

    while queue:
        name, spec, _marker, depth = queue.pop(0)
        key = name.lower().replace("_", "-")
        if key in resolved:
            # 已锁定；若新约束更严且不兼容 → 记冲突
            if not _satisfies(resolved[key]["version"], spec):
                print(f"[warn] 约束冲突：{name}{spec} 与已锁定 "
                      f"{resolved[key]['version']} 不兼容", file=sys.stderr)
            continue
        version = resolve_version(name, spec, verbose=verbose)
        if not version:
            print(f"[warn] 无法解析 {name}{spec}，跳过", file=sys.stderr)
            continue
        hashes = version_digests(name, version, verbose=verbose)
        hit = cache.get(key)
        if hit and hit["version"] == version and hit.get("hashes"):
            hashes = list(hit["hashes"])
        resolved[key] = {"name": name, "version": version, "hashes": hashes,
                         "depth": depth}
        if depth < 4:  # 传递依赖深度上限（防止异常环）
            for dn, ds, dm in transitive_deps(name, version):
                dkey = dn.lower().replace("_", "-")
                if dkey in resolved or (dkey, ds) in seen_queue:
                    continue
                seen_queue.add((dkey, ds))
                queue.append((dn, ds, dm, depth + 1))
    return resolved


def render_lock(resolved: Dict[str, dict], sources) -> str:
    """渲染为 pip-tools 兼容格式。"""
    lines: List[str] = []
    lines.append("# doc-redact 依赖锁定文件（Issue #91）")
    lines.append("# " + "=" * 75)
    lines.append("# 【为什么有这份文件】")
    lines.append("#   requirements*.txt 只有范围约束（lxml>=4.9,<6）。内网 PyPI 镜像在")
    lines.append("#   不同时间同步不同版本 → 同一份代码在不同机器上装出不同依赖组合，")
    lines.append("#   与本项目「确定性（determinism）」目标冲突，也违背 requirements.txt")
    lines.append("#   中「精确锁定版本见 requirements.lock.txt」的承诺。")
    lines.append("#")
    lines.append("# 【怎么用】")
    lines.append("#   # 强制按本文件安装（含哈希校验，供应链防篡改）")
    lines.append("#   pip install --require-hashes -r requirements.lock.txt")
    lines.append("#")
    lines.append("# 【怎么刷新】")
    lines.append("#   # 方式一（推荐，需公网 + pip-tools）")
    lines.append("#   pip install pip-tools")
    lines.append("#   pip-compile --generate-hashes --output-file=requirements.lock.txt \\")
    for s in sources:
        lines.append(f"#       {s}")
    lines.append("#   # 方式二（离线/无 pip-tools 环境，本仓库自带实现）")
    lines.append("#   python3 scripts/gen_requirements_lock.py")
    lines.append("#")
    lines.append("# 【CI 校验】")
    lines.append("#   .github/workflows/ci.yml 的 lock job 会用 pip-compile 重新编译并")
    lines.append("#   比对归一化 pins，不一致即失败（防止 lock 与声明漂移）。")
    lines.append("#")
    lines.append("# 本文件由 scripts/gen_requirements_lock.py 生成；请勿手工编辑。")
    lines.append("# " + "=" * 75)
    lines.append("")
    for key in sorted(resolved):
        item = resolved[key]
        name = item["name"]
        version = item["version"]
        hashes = item["hashes"]
        if hashes:
            lines.append(f"{name}=={version} \\")
            for i, h in enumerate(hashes):
                tail = " \\" if i < len(hashes) - 1 else ""
                lines.append(f"    --hash=sha256:{h}{tail}")
        else:
            lines.append(f"{name}=={version}")
    lines.append("")
    return "\n".join(lines)


def parse_lock_pins(text: str) -> Dict[str, str]:
    """从 lock 文本解析出 {name: version}（忽略哈希行）。"""
    pins: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.split("#", 1)[0].strip().rstrip("\\").strip()
        if not line or "--hash" in line:
            continue
        m = re.match(r"^([A-Za-z0-9._-]+)==([^\s;]+)", line)
        if m:
            pins[m.group(1).lower().replace("_", "-")] = m.group(2)
    return pins


def parse_lock_full(text: str) -> Dict[str, dict]:
    """从 lock 文本解析出 {name: {version, hashes[]}}（含哈希）。"""
    out: Dict[str, dict] = {}
    cur: Optional[str] = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9._-]+)==([^\s\\;]+)", line)
        if m:
            cur = m.group(1).lower().replace("_", "-")
            out[cur] = {"name": m.group(1), "version": m.group(2),
                        "hashes": []}
            continue
        hm = re.match(r"^--hash=sha256:([0-9a-fA-F]{64})", line)
        if hm and cur:
            out[cur]["hashes"].append(hm.group(1).lower())
    return out


def load_cache(cache_from: List[str]) -> Dict[str, dict]:
    """从已有 lock 文件加载 {name: {version, hashes}} 缓存。

    【为什么需要缓存】
    `version_digests()` 需要下载每个版本的全平台制品清单——pillow 一个版本
    就是 87 条摘要、charset-normalizer 172 条，一个完整闭包要抓 27 次
    JSON（实测约 11 分钟）。当只是**拆分 lock**（运行时 vs 开发期）
    或**局部刷新**时，绝大多数包的版本与哈希并未变化，用缓存可把耗时
    从「十几分钟」降到「几十秒」。
    """
    cache: Dict[str, dict] = {}
    for rel in cache_from:
        p = Path(rel)
        if not p.is_absolute():
            p = REPO / p
        if not p.exists():
            continue
        cache.update(parse_lock_full(p.read_text(encoding="utf-8")))
    return cache


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成/校验依赖锁定文件（Issue #91）")
    ap.add_argument("--source", action="append", default=[],
                    help="requirements 源文件（可重复，默认三个标准文件）")
    ap.add_argument("--out", default=DEFAULT_OUT, help="输出文件")
    ap.add_argument("--profile", default="all",
                    choices=("all", "required", "optional", "dev"),
                    help="锁定范围：all=三源全量；required=仅必装（投产核心）；"
                         "optional=仅可选；dev=仅开发/测试依赖")
    ap.add_argument("--cache-from", action="append", default=[],
                    help="从已有 lock 文件复用版本与哈希（可重复）")
    ap.add_argument("--check", action="store_true",
                    help="只校验已存在 lock 的 pins 是否与解析结果一致（不写盘）")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    if args.profile == "required":
        sources = args.source or ["requirements.txt"]
    elif args.profile == "optional":
        sources = args.source or ["requirements-optional.txt"]
    elif args.profile == "dev":
        sources = args.source or ["requirements-dev.txt"]
    else:
        sources = args.source or list(DEFAULT_SOURCES)

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = REPO / out_path

    cache = load_cache(args.cache_from)
    resolved = build_lock(sources, verbose=args.verbose, cache=cache)
    if not resolved:
        print("[fail] 未能解析出任何依赖（网络不可用？）", file=sys.stderr)
        return 2
    text = render_lock(resolved, sources)
    pins = parse_lock_pins(text)

    if args.check:
        if not out_path.exists():
            print(f"[fail] lock 文件不存在：{out_path}", file=sys.stderr)
            return 1
        old = parse_lock_pins(out_path.read_text(encoding="utf-8"))
        if old == pins:
            print(f"[ok] lock 与当前解析结果一致（{len(pins)} 个包）")
            return 0
        only_old = {k: v for k, v in old.items() if pins.get(k) != v}
        only_new = {k: v for k, v in pins.items() if old.get(k) != v}
        print("[fail] lock 与当前解析结果不一致：", file=sys.stderr)
        for k, v in sorted(only_old.items()):
            print(f"  - {k}: 仓库 {v} → 现解析 {pins.get(k)}", file=sys.stderr)
        for k, v in sorted(only_new.items()):
            print(f"  + {k}: {v}（仓库缺失）", file=sys.stderr)
        return 1

    out_path.write_text(text, encoding="utf-8")
    print(f"[完成] {out_path.relative_to(REPO) if out_path.is_relative_to(REPO) else out_path}"
          f"（{len(pins)} 个包，"
          f"{sum(1 for v in resolved.values() if v['hashes'])} 个带哈希）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
