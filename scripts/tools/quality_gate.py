#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# quality_gate.py — 工程质量门禁（Issue #93）
# ---------------------------------------------------------------------------
# 【Issue #93 查出什么】
#   1. `.github/workflows/ci.yml` 的 lint job 只有 `python -m compileall`，
#      仓库内**无任何静态检查配置**（无 pyproject.toml / setup.cfg / mypy.ini
#      / .pre-commit-config.yaml）→ 空指针、未定义变量、类型错配只能靠测试偶遇。
#   2. **无覆盖率门槛**：47 个测试文件近千用例，却没有 coverage / pytest-cov
#      配置与阈值 → "新增代码无测试"也能合并，回归保护随迭代稀释。
#   3. **裸 except 泛滥**（`except Exception` 约 198 处、裸 `except:` 多处），
#      其中 50 处直接 `pass` → "未遮盖"与"无需遮盖"在外部不可区分，
#      这正是 fail-open 的土壤（与 R7「静默失败治理」原则相悖）。
#   4. 无「变更影响面」门禁：改了 `common_rules.py` / 规则配置却不必提供
#      八项指标的前后对比，改坏规则可以在"全绿"状态下合入。
#
# 【本工具的口径与设计取舍】
#   · **不追求一次性清零历史存量**。仓库有 ~200 处裸 except、8,592 行的
#     `common_rules.py`，若直接把 ruff BLE001 / mypy 设为阻断项，第一次跑
#     就是几百条历史违规 → 门禁当天即被"注释掉"，比没有门禁更糟。
#     故采用**基线差分（ratchet）**口径：
#       - 存量违规 → 记入 `quality/baselines/*.json` 基线，豁免但可见；
#       - **新增**违规 → CI 失败（这正是 Issue #93 验收标准第一条）；
#       - 存量被修复 → 基线自动收敛（`--update` 时重写），只进不退。
#   · **裸 except 另有"逐条标注"通道**：源码内联标注
#       `# aikit-bare-except: 预期=... 兜底=... 降级=是|否`
#     标注完整者**无需**进基线即可放行（这是 Issue #93 建议 3 的"逐条标注
#     预期异常类型 + 兜底语义 + 是否计入降级"落地形式）；标注缺字段视为无效。
#   · 外部工具（ruff / mypy）缺失时**降级为跳过并告警**，不阻断本地开发；
#     CI 中通过 requirements-dev 安装，缺失即视为 CI 配置错误。
#
# 【命令】
#   python3 scripts/tools/quality_gate.py bare-except [--update]
#   python3 scripts/tools/quality_gate.py ruff        [--update] [--strict]
#   python3 scripts/tools/quality_gate.py mypy        [--update] [--strict]
#   python3 scripts/tools/quality_gate.py coverage    [--coverage-file F] [--update]
#   python3 scripts/tools/quality_gate.py impact      [--base REF]
#   python3 scripts/tools/quality_gate.py all
#
# 退出码：0 = 通过；1 = 门禁失败；2 = 用法/环境错误。
# ---------------------------------------------------------------------------
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from typing import Any

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 仓库根目录
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: 基线目录
QUALITY_DIR = os.path.join(REPO_ROOT, "quality")
BASELINE_DIR = os.path.join(QUALITY_DIR, "baselines")

#: 三类基线文件
BARE_EXCEPT_BASELINE = os.path.join(BASELINE_DIR, "bare_except.json")
RUFF_BASELINE = os.path.join(BASELINE_DIR, "ruff.json")
MYPY_BASELINE = os.path.join(BASELINE_DIR, "mypy.json")

#: 覆盖率阈值文件
COVERAGE_THRESHOLDS = os.path.join(QUALITY_DIR, "coverage_thresholds.json")

#: 变更影响面报告
IMPACT_REPORT = os.path.join("docs", "quality", "impact_report.md")

#: 内联标注语法：`# aikit-bare-except: 预期=OSError 兜底=跳过 降级=是`
ANNOTATION_RE = re.compile(
    r"#\s*aikit-bare-except\s*:\s*(?P<body>[^\n]*)")

#: 标注必须提供的字段
ANNOTATION_FIELDS = ("预期", "兜底", "降级")

#: 受检源码目录（与「工作目录」等语料目录区分开）
SCAN_DIRS = ("scripts", "tests")

#: 忽略的路径片段（语料 / 产物 / 构建目录）
SCAN_EXCLUDE_PARTS = (
    "__pycache__", ".tmpwork", "工作目录", "references", "dist", "build",
    ".git", ".pytest_cache", ".mypy_cache", ".ruff_cache",
)

#: 「八项指标」口径（与 scripts/bench_metrics.py 的门禁项同源）
GATE_METRICS = (
    "gold_recall",
    "biz_misfire",
    "biz_misfire_name_class",
    "real_biz_misfire",
    "ambiguity_accuracy",
    "precision",
    "determinism",
    "idempotency",
)

#: 触发「变更影响面」门禁的文件
IMPACT_TRIGGER_FILES = (
    "scripts/common_rules.py",
    "scripts/config.json",
    "scripts/config_loader.py",
)
IMPACT_TRIGGER_PREFIXES = ("scripts/rules/",)


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def _rel(path: str) -> str:
    """转仓库相对路径（正斜杠）。"""
    try:
        return os.path.relpath(path, REPO_ROOT).replace(os.sep, "/")
    except ValueError:
        return path.replace(os.sep, "/")


def _load_json(path: str, default: Any = None) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _dump_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


def _iter_source_files(root: str = REPO_ROOT) -> list[str]:
    """遍历受检源码文件（.py）。"""
    out: list[str] = []
    for top in SCAN_DIRS:
        base = os.path.join(root, top)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames
                           if d not in ("__pycache__", ".pytest_cache",
                                        ".mypy_cache", ".ruff_cache")]
            if any(part in dirpath for part in SCAN_EXCLUDE_PARTS):
                continue
            for fn in filenames:
                if fn.endswith(".py"):
                    out.append(os.path.join(dirpath, fn))
    return sorted(out)


def _run(cmd: list[str], cwd: str = REPO_ROOT) -> tuple[int, str, str]:
    """执行外部命令，返回 (退出码, stdout, stderr)。"""
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           timeout=1800)
    except FileNotFoundError:
        return 127, "", f"命令不存在: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", "命令超时"
    return p.returncode, p.stdout, p.stderr


def _tool_available(name: str) -> bool:
    code, _, _ = _run([name, "--version"])
    return code == 0


# ---------------------------------------------------------------------------
# 1. 裸 except 门禁
# ---------------------------------------------------------------------------

class _FuncCollector(ast.NodeVisitor):
    """遍历 AST，记录每个 except 处理器的上下文（所在函数）。"""

    def __init__(self) -> None:
        self.func_stack: list[str] = []
        self.handlers: list[ast.ExceptHandler] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.func_stack.append(node.name)
        self.generic_visit(node)
        self.func_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.func_stack.append(node.name)
        self.generic_visit(node)
        self.func_stack.pop()

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        self.handlers.append(node)
        self.generic_visit(node)


def _parse_annotation(text: str) -> dict[str, str] | None:
    """解析 `# aikit-bare-except: 预期=X 兜底=Y 降级=Z` 标注。"""
    m = ANNOTATION_RE.search(text or "")
    if not m:
        return None
    body = m.group("body")
    fields: dict[str, str] = {}
    for chunk in re.split(r"[\s,;，；]+", body.strip()):
        if not chunk:
            continue
        if "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        fields[k.strip()] = v.strip()
    return fields


def scan_bare_excepts(root: str = REPO_ROOT) -> list[dict[str, Any]]:
    """扫描所有"裸 except"（except Exception / BaseException / 无类型 except）。

    返回记录字段：file / line / func / kind / code / key / annotated / fields
    """
    records: list[dict[str, Any]] = []
    for path in _iter_source_files(root):
        try:
            with open(path, encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src, filename=path)
            lines = src.splitlines()
        except (OSError, SyntaxError, ValueError):
            continue
        collector = _FuncCollector()
        collector.visit(tree)
        for h in collector.handlers:
            kinds: list[str] = []
            if h.type is None:
                kinds.append("bare")
            else:
                names: list[str] = []
                node = h.type
                if isinstance(node, ast.Name):
                    names = [node.id]
                elif isinstance(node, ast.Tuple):
                    names = [e.id for e in node.elts
                             if isinstance(e, ast.Name)]
                for n in names:
                    if n in ("Exception", "BaseException"):
                        kinds.append(n)
            if not kinds:
                continue
            lineno = h.lineno
            func = collector.func_stack[-1] if collector.func_stack else "<module>"
            # 标注：except 同行注释，或 handler 体首行注释
            context = lines[lineno - 1] if lineno - 1 < len(lines) else ""
            body_line = ""
            if h.body:
                first = h.body[0]
                body_line = lines[first.lineno - 1] if first.lineno - 1 < len(lines) else ""
            fields = _parse_annotation(context) or _parse_annotation(body_line)
            normalized = re.sub(r"#.*$", "", context).strip()
            key = f"{_rel(path)}|{func}|{normalized}"
            records.append({
                "file": _rel(path),
                "line": lineno,
                "func": func,
                "kind": "+".join(kinds),
                "code": normalized,
                "key": key,
                "annotated": fields is not None,
                "fields": fields or {},
            })
    return records


def _baseline_counts(path: str) -> dict[str, dict[str, Any]]:
    data = _load_json(path, {}) or {}
    return data.get("entries", {}) or {}


def check_bare_except(update: bool = False,
                     root: str = REPO_ROOT,
                     baseline_path: str = BARE_EXCEPT_BASELINE) -> int:
    """裸 except 增量门禁。返回退出码。"""
    records = scan_bare_excepts(root)
    baseline = _baseline_counts(baseline_path)

    # 标注完整性检查
    bad_annotations = []
    for r in records:
        if not r["annotated"]:
            continue
        missing = [f for f in ANNOTATION_FIELDS if not r["fields"].get(f)]
        if missing:
            bad_annotations.append((r, missing))

    # 未标注 → 与基线比对（按 key 计数，容忍行号漂移）
    current: dict[str, int] = {}
    first_seen: dict[str, dict[str, Any]] = {}
    for r in records:
        if r["annotated"]:
            continue
        current[r["key"]] = current.get(r["key"], 0) + 1
        first_seen.setdefault(r["key"], r)

    new_keys: list[str] = []
    for key, cnt in sorted(current.items()):
        allowed = int(baseline.get(key, {}).get("count", 0))
        if cnt > allowed:
            new_keys.append(key)

    resolved = sorted(
        k for k, v in baseline.items()
        if k not in current
    )

    if update:
        entries: dict[str, dict[str, Any]] = {}
        for key, cnt in current.items():
            rec = first_seen[key]
            entries[key] = {
                "count": cnt,
                "file": rec["file"],
                "func": rec["func"],
                "line": rec["line"],
                "kind": rec["kind"],
                "code": rec["code"],
                "status": "legacy",
                "justification": "存量代码（Issue #93 立项前既有），按 ratchet 豁免，"
                                 "新增同类写法将被 CI 拒绝",
            }
        _dump_json(baseline_path, {
            "version": 1,
            "generator": "scripts/tools/quality_gate.py bare-except --update",
            "total": sum(current.values()),
            "entries": entries,
        })
        print(f"[基线已更新] 未标注裸 except：{sum(current.values())} 处 "
              f"（{len(current)} 个 key）→ {_rel(baseline_path)}")
        if resolved:
            print(f"[提示] 已修复并从基线移除：{len(resolved)} 项")
        return 0

    total_unannotated = sum(current.values())
    total_annotated = sum(1 for r in records if r["annotated"])
    print(f"[裸 except] 存量未标注 {total_unannotated} 处，"
          f"已标注 {total_annotated} 处，基线 {len(baseline)} 项")

    failed = False
    if bad_annotations:
        failed = True
        print("[FAIL] 以下裸 except 的标注字段不完整"
              f"（缺 {'/'.join(ANNOTATION_FIELDS)}）：")
        for r, missing in bad_annotations[:30]:
            print(f"  - {r['file']}:{r['line']} 缺 {','.join(missing)}")
    if new_keys:
        failed = True
        print("[FAIL] 检测到**新增**未标注裸 except（CI 拒绝）：")
        for key in new_keys[:30]:
            rec = first_seen[key]
            print(f"  - {rec['file']}:{rec['line']}  {rec['code']}")
        print("整改方式（二选一）：")
        print("  1) 改写为具体异常类型（推荐）：except (OSError, ValueError): ...")
        print("  2) 保留兜底但必须内联标注三要素：")
        print("     # aikit-bare-except: 预期=OSError 兜底=跳过该部件 降级=是")
        print("     （降级=是 表示已登记进 manifest degradations）")
    if resolved:
        print(f"[提示] {len(resolved)} 项存量违规已修复，"
              f"执行 --update 可收缩基线")
    if failed:
        return 1
    print("[OK] 裸 except 门禁通过（无新增未标注项）")
    return 0


# ---------------------------------------------------------------------------
# 2. ruff 门禁（基线差分）
# ---------------------------------------------------------------------------

def _ruff_violations() -> tuple[list[dict[str, Any]], str | None]:
    """运行 ruff，返回 (违规列表, 错误信息)。"""
    code, out, err = _run(["ruff", "check", "--output-format=json", "."])
    if code == 127:
        return [], "ruff 未安装"
    if not out.strip():
        return [], None if code == 0 else (err.strip() or f"ruff 退出码 {code}")
    try:
        data = json.loads(out)
    except ValueError:
        return [], f"ruff 输出无法解析: {out[:200]}"
    return data, None


def check_ruff(update: bool = False, strict: bool = False) -> int:
    """ruff 增量门禁：新增违规失败。"""
    violations, err = _ruff_violations()
    if err:
        print(f"[提示] ruff 不可用（{err}）——跳过。"
              f"CI 环境应通过 requirements-dev.txt 安装 ruff。")
        return 2 if strict else 0

    current: dict[str, int] = {}
    detail: dict[str, dict[str, Any]] = {}
    for v in violations:
        fname = _rel(v.get("filename", ""))
        code_ = v.get("code") or ""
        symbol = v.get("symbol") or ""
        key = f"{fname}|{code_}|{symbol}"
        current[key] = current.get(key, 0) + 1
        detail.setdefault(key, {"file": fname, "code": code_,
                                 "symbol": symbol})

    baseline = _baseline_counts(RUFF_BASELINE)
    new_keys = [k for k, c in sorted(current.items())
                if c > int(baseline.get(k, {}).get("count", 0))]

    if update:
        entries = {
            k: {
                "count": c,
                "file": detail[k]["file"],
                "code": detail[k]["code"],
                "symbol": detail[k]["symbol"],
                "status": "legacy",
                "justification": "存量违规（Issue #93 立项前既有），ratchet 豁免",
            }
            for k, c in current.items()
        }
        _dump_json(RUFF_BASELINE, {
            "version": 1,
            "generator": "scripts/tools/quality_gate.py ruff --update",
            "total": sum(current.values()),
            "entries": entries,
        })
        print(f"[基线已更新] ruff 违规 {sum(current.values())} 条 → {_rel(RUFF_BASELINE)}")
        return 0

    print(f"[ruff] 违规 {sum(current.values())} 条，基线 {len(baseline)} 项")
    if new_keys:
        print("[FAIL] 检测到**新增** ruff 违规（CI 拒绝）：")
        for k in new_keys[:40]:
            d = detail[k]
            print(f"  - {d['file']}  {d['code']} {d['symbol']}")
        print("整改方式：修复该处；确属误报则写 `# noqa: <规则码>` 并注明理由。")
        return 1
    print("[OK] ruff 门禁通过（无新增违规）")
    return 0


# ---------------------------------------------------------------------------
# 3. mypy 门禁（基线差分）
# ---------------------------------------------------------------------------

MYPY_LINE_RE = re.compile(
    r"^(?P<file>[^:]+):(?P<line>\d+)(?::(?P<col>\d+))?:\s+"
    r"(?P<level>error|note|warning):\s+(?P<msg>.*?)"
    r"(?:\s+\[(?P<code>[A-Za-z0-9_-]+)\])?$")


def _mypy_errors() -> tuple[list[dict[str, Any]], str | None]:
    """运行 mypy，返回 (错误列表, 错误信息)。"""
    code, out, err = _run(
        ["mypy", "--config-file", os.path.join(REPO_ROOT, "pyproject.toml")])
    if code == 127:
        return [], "mypy 未安装"
    if code not in (0, 1):
        return [], (err.strip() or out.strip() or f"mypy 异常退出 {code}")[:300]
    errors: list[dict[str, Any]] = []
    for raw in (out + "\n" + err).splitlines():
        m = MYPY_LINE_RE.match(raw.strip())
        if not m:
            continue
        if m.group("level") != "error":
            continue
        msg = m.group("msg").strip()
        ecode = m.group("code") or ""
        errors.append({
            "file": _rel(m.group("file")),
            "line": int(m.group("line")),
            "code": ecode,
            "msg": msg,
            "key": f"{_rel(m.group('file'))}|{ecode}|{msg[:80]}",
        })
    return errors, None


def check_mypy(update: bool = False, strict: bool = False) -> int:
    """mypy 增量门禁：新增类型错误失败。"""
    errors, err = _mypy_errors()
    if err:
        print(f"[提示] mypy 不可用（{err}）——跳过。"
              f"CI 环境应通过 requirements-dev.txt 安装 mypy。")
        return 2 if strict else 0

    current: dict[str, int] = {}
    detail: dict[str, dict[str, Any]] = {}
    for e in errors:
        current[e["key"]] = current.get(e["key"], 0) + 1
        detail.setdefault(e["key"], e)

    baseline = _baseline_counts(MYPY_BASELINE)
    new_keys = [k for k, c in sorted(current.items())
                if c > int(baseline.get(k, {}).get("count", 0))]

    if update:
        entries = {
            k: {
                "count": c,
                "file": detail[k]["file"],
                "line": detail[k]["line"],
                "code": detail[k]["code"],
                "message": detail[k]["msg"][:160],
                "status": "legacy",
                "justification": "存量类型错误（Issue #93 立项前既有），ratchet 豁免",
            }
            for k, c in current.items()
        }
        _dump_json(MYPY_BASELINE, {
            "version": 1,
            "generator": "scripts/tools/quality_gate.py mypy --update",
            "total": sum(current.values()),
            "entries": entries,
        })
        print(f"[基线已更新] mypy 错误 {sum(current.values())} 条 → {_rel(MYPY_BASELINE)}")
        return 0

    print(f"[mypy] 类型错误 {len(errors)} 条，基线 {len(baseline)} 项")
    if new_keys:
        print("[FAIL] 检测到**新增** mypy 错误（CI 拒绝）：")
        for k in new_keys[:40]:
            e = detail[k]
            print(f"  - {e['file']}:{e['line']}  {e['code']}  {e['msg'][:100]}")
        return 1
    print("[OK] mypy 门禁通过（无新增类型错误）")
    return 0


# ---------------------------------------------------------------------------
# 4. 覆盖率门槛
# ---------------------------------------------------------------------------

#: 核心模块（Issue #93 验收标准第二条点名）
CORE_MODULES = (
    "scripts/common_rules.py",
    "scripts/pipeline.py",
    "scripts/redact_word.py",
    "scripts/manifest.py",
)


def _normalize_cov_files(files: dict) -> dict:
    """把覆盖率报告的文件键统一为「相对仓库根」的路径。

    CI 用 `--cov=scripts` 生成相对路径键；本地若用绝对路径（--cov=/abs/path）
    生成，键是绝对路径，核心模块匹配会全部落空 → 门禁误红。
    这里统一归一化，两种写法都能命中同一批核心模块。
    """
    out: dict = {}
    for key, val in files.items():
        rel = key
        if os.path.isabs(key):
            rel = os.path.relpath(key, REPO_ROOT)
        out[rel.replace(os.sep, "/")] = val
    return out


def check_coverage(coverage_file: str | None = None,
                   update: bool = False,
                   thresholds_path: str = COVERAGE_THRESHOLDS) -> int:
    """覆盖率门槛门禁。"""
    cov_path = coverage_file or os.path.join(REPO_ROOT, "coverage.json")
    if not os.path.exists(cov_path):
        print(f"[FAIL] 未找到覆盖率文件：{_rel(cov_path)}"
              f"（先跑 pytest --cov 并生成 json 报告）")
        return 1
    data = _load_json(cov_path, {}) or {}
    files = _normalize_cov_files(data.get("files") or {})
    totals = data.get("totals") or {}

    measured: dict[str, float] = {}
    for rel_path in CORE_MODULES:
        f = files.get(rel_path)
        if not f:
            continue
        summary = f.get("summary") or {}
        total = summary.get("num_statements") or 0
        covered = summary.get("covered_lines") or 0
        if total:
            measured[rel_path] = round(covered * 100.0 / total, 2)
    overall = 0.0
    if totals:
        t = totals.get("percent_covered")
        if t is not None:
            overall = round(float(t), 2)

    thresholds = _load_json(thresholds_path, {}) or {}
    mods = thresholds.get("modules", {}) or {}

    if update:
        new_mods = dict(mods)
        for k, v in measured.items():
            # 下留 0.5 个百分点的余量：本地与 CI 的 Python 版本/平台不同，
            # 覆盖率会有零点几个百分点的自然波动；余量避免"因环境差异误红"。
            new_mods[k] = max(0.0, round(v - 0.5, 2))
        payload = {
            "version": 1,
            "generator": "scripts/tools/quality_gate.py coverage --update",
            "note": "阈值为实测基线下浮 0.5 个百分点（ratchet 口径）："
                    "不得低于本值；覆盖率提升后应同步上调本文件",
            "modules": new_mods,
            "overall": max(0.0, round(overall - 0.5, 2)),
        }
        _dump_json(thresholds_path, payload)
        print(f"[阈值已更新] {measured} overall={overall} "
              f"→ {_rel(thresholds_path)}")
        return 0

    print("[覆盖率] 实测：" +
          ", ".join(f"{k.split('/')[-1]}={v}%" for k, v in sorted(measured.items())))
    print(f"[覆盖率] 全仓库 overall={overall}%")
    failed = False
    for mod, thr in sorted(mods.items()):
        actual = measured.get(mod)
        if actual is None:
            print(f"[FAIL] 覆盖率报告中缺少核心模块：{mod}")
            failed = True
            continue
        if actual + 1e-9 < float(thr):
            print(f"[FAIL] {mod} 覆盖率 {actual}% < 门槛 {thr}%")
            failed = True
    thr_overall = thresholds.get("overall")
    if thr_overall is not None and overall + 1e-9 < float(thr_overall):
        print(f"[FAIL] 全仓库覆盖率 {overall}% < 门槛 {thr_overall}%")
        failed = True
    if failed:
        print("整改方式：补测试；确需下调门槛请同步修改 "
              f"{_rel(thresholds_path)} 并在 CHANGELOG 说明理由。")
        return 1
    print("[OK] 覆盖率门禁通过")
    return 0


# ---------------------------------------------------------------------------
# 5. 变更影响面门禁
# ---------------------------------------------------------------------------

def _changed_files(base_ref: str | None = None) -> tuple[list[str], str]:
    """返回 (变更文件列表, base 引用说明)。"""
    base = base_ref
    if not base:
        code, out, _ = _run(["git", "merge-base", "HEAD", "origin/main"])
        base = out.strip() if code == 0 and out.strip() else ""
    if not base:
        code, out, _ = _run(["git", "rev-parse", "HEAD~1"])
        base = out.strip() if code == 0 else ""
    if not base:
        return [], "HEAD"
    code, out, _ = _run(["git", "diff", "--name-only", f"{base}..HEAD"])
    if code != 0:
        return [], base
    files = [f.strip() for f in out.splitlines() if f.strip()]
    # 未提交的工作区改动也要纳入（本地复跑时才有意义）
    code, out, _ = _run(["git", "status", "--porcelain"])
    if code == 0:
        for raw in out.splitlines():
            name = raw[3:].strip() if len(raw) > 3 else ""
            if " -> " in name:
                name = name.split(" -> ", 1)[1]
            name = name.strip().strip('"')
            if name and name not in files:
                files.append(name)
    return files, base


def _parse_impact_report(path: str) -> tuple[dict[str, dict[str, str]], list[str]]:
    """解析影响面报告的指标表，返回 (指标字典, 缺失指标列表)。"""
    metrics: dict[str, dict[str, str]] = {}
    if not os.path.exists(path):
        return metrics, list(GATE_METRICS)
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 3:
                continue
            name = cells[0].strip("`* ")
            if name not in GATE_METRICS:
                continue
            metrics[name] = {"before": cells[1], "after": cells[2]}
    missing = [m for m in GATE_METRICS if m not in metrics]
    return metrics, missing


def check_impact(base_ref: str | None = None,
                  changed_files: list[str] | None = None,
                  report_path: str = IMPACT_REPORT) -> int:
    """变更影响面门禁：改了规则/配置必须附八项指标前后对比。"""
    if changed_files is not None:
        files, base = list(changed_files), "(注入)"
    else:
        files, base = _changed_files(base_ref)
    triggers = [f for f in files
                if f in IMPACT_TRIGGER_FILES
                or any(f.startswith(p) for p in IMPACT_TRIGGER_PREFIXES)]
    print(f"[影响面] 对比基线 {base}，变更 {len(files)} 个文件")
    if not triggers:
        print("[OK] 本次变更未触及规则/配置文件，无需影响面对比")
        return 0

    print(f"[影响面] 检测到规则/配置变更：{', '.join(triggers)}")
    report_abs = os.path.join(REPO_ROOT, report_path)
    rel_report = report_path.replace(os.sep, "/")
    if rel_report not in [f.replace(os.sep, "/") for f in files]:
        print(f"[FAIL] 规则变更但未更新影响面报告：{rel_report}")
        print("请在本次提交中同步更新该文件，填写八项指标的「变更前 / 变更后」。")
        return 1

    metrics, missing = _parse_impact_report(report_abs)
    if missing:
        print(f"[FAIL] 影响面报告缺少指标：{', '.join(missing)}")
        print(f"  模板：{rel_report}（八项指标口径见 scripts/bench_metrics.py）")
        return 1

    bad = []
    for name, row in sorted(metrics.items()):
        for side in ("before", "after"):
            val = row.get(side, "")
            if not re.match(r"^-?\d+(\.\d+)?%?$", val.strip()):
                bad.append(f"{name}.{side}={val!r}")
    if bad:
        print("[FAIL] 影响面报告的指标取值不是数值：")
        for b in bad:
            print("  -", b)
        return 1

    print("[OK] 影响面门禁通过（八项指标前后对比齐备）")
    return 0


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Issue #93 工程质量门禁（静态检查 / 覆盖率 / 变更影响面）")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("bare-except", help="裸 except 增量门禁")
    p.add_argument("--update", action="store_true", help="重写基线")

    p = sub.add_parser("ruff", help="ruff 增量门禁")
    p.add_argument("--update", action="store_true", help="重写基线")
    p.add_argument("--strict", action="store_true", help="ruff 缺失即失败")

    p = sub.add_parser("mypy", help="mypy 增量门禁")
    p.add_argument("--update", action="store_true", help="重写基线")
    p.add_argument("--strict", action="store_true", help="mypy 缺失即失败")

    p = sub.add_parser("coverage", help="覆盖率门槛门禁")
    p.add_argument("--coverage-file", default=None)
    p.add_argument("--update", action="store_true", help="重写阈值")

    p = sub.add_parser("impact", help="变更影响面门禁")
    p.add_argument("--base", default=None, help="对比基线 git 引用")

    p = sub.add_parser("all", help="依次执行全部门禁")
    p.add_argument("--coverage-file", default=None,
                   help="覆盖率报告路径（默认 coverage.json）")

    args = ap.parse_args(argv)
    cmd = args.cmd or "all"

    if cmd == "bare-except":
        return check_bare_except(update=args.update)
    if cmd == "ruff":
        return check_ruff(update=args.update, strict=args.strict)
    if cmd == "mypy":
        return check_mypy(update=args.update, strict=args.strict)
    if cmd == "coverage":
        return check_coverage(coverage_file=args.coverage_file,
                              update=args.update)
    if cmd == "impact":
        return check_impact(base_ref=args.base)

    if cmd == "all":
        rc = 0
        for fn in (lambda: check_bare_except(),
                   lambda: check_ruff(strict=True),
                   lambda: check_mypy(strict=True),
                   lambda: check_coverage(coverage_file=args.coverage_file),
                   lambda: check_impact()):
            try:
                r = fn()
            except Exception as exc:  # aikit-bare-except: 预期=门禁自身异常 兜底=按失败处理(fail-closed) 降级=否
                print(f"[FAIL] 门禁执行异常：{exc}")
                r = 1
            rc = rc or r
        return rc

    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
