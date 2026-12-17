#!/usr/bin/env python3
"""
test_issue97_roster_scan.py — Issue #97 回归测试（名册检测 + 内容指纹豁免）

【缺陷】原 `scripts/scan_repo_pii.py` 只检查四家机构名，**从不检测人名清单**。
于是 `scripts/config.json` 的 7,399 条客户真实姓名、`rules/name.json` 的同一份
名单、以及两个公开分发包，在整个 CI 生命周期里始终是绿的。

【本测试锁定什么】
  1. 名册指纹能命中真实形态（2-4 字中文、以常见姓氏开头、与公共词典零重合）；
  2. **不误报**常见词表形态（短语、词边界对、机构词根）——这是最容易翻车的一侧，
     实测未加姓氏判据时误报 10 处；
  3. 与公共词典高度重合的数组（合成夹具 / 通用人名词库）不判为名册；
  4. **内容指纹豁免**（Issue #96 收口后的豁免机制）：
     - 合成夹具 / 非 PII 通用词表按**内容**豁免，不按路径豁免；
     - 内容一旦增删即失配，立刻恢复阻断（不得形成永久盲区）；
     - 路径或 JSON 位置变化即失配；
  5. 按路径的存量基线机制本身仍然可用（用临时仓库验证，不再依赖本仓库存量）；
  6. 分发包模式：`--package` 能扫出包内名册，`--manifest` 能断言 `pii_stripped`；
  7. 输出永不回显名单内容（只报条数与指纹），避免扫描日志二次泄露。

【与 Issue #96 收口的关系】
#96 把仓库内的真实名册整体替换为**合成夹具**，因此本仓库当前**不应**再有
名册命中——`scan_repo_pii.py --strict` 必须绿，但这份绿是靠内容指纹豁免达成的，
而不是靠把检测器关掉。下面 `test_repo_synthetic_roster_is_detected_but_exempted`
锁定这一点：检测器**仍然看得见**这份名单（形态判定命中），只是被内容指纹豁免。
"""
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import scan_repo_pii as srp  # noqa: E402


# ---------------------------------------------------------------------------
# 夹具：合成"真实名册"与"词表"（不引入任何真实姓名）
# ---------------------------------------------------------------------------
def _fake_roster(n: int = 60):
    """构造 n 条合成姓名：常见姓氏 + 2 个随机汉字，保证与公共词典不重合。"""
    surnames = list("赵钱孙杨戈藏吴郑王冯陈褚卫蒋沈曾符朱秦尤许何吕施张孔曹严华")
    tails = "泽宇宁轩晨宇涵睿彤欣怡嘉铭彦博"
    out = []
    i = 0
    while len(out) < n:
        s = surnames[i % len(surnames)]
        a = tails[(i * 7) % len(tails)]
        b = tails[(i * 13 + 5) % len(tails)]
        name = f"{s}{a}{b}"
        if name not in out:
            out.append(name)
        i += 1
    return out


def _phrase_list(n: int = 60):
    """构造 n 条"中文短词组"，以非姓氏字开头（模拟 skip_phrases / word_boundary_pairs）。"""
    heads = "关问对公银票审签批办查冻结解质抵按贷还"
    tails = "注户行卡证单表据议案流书文案"
    out = []
    for i in range(n):
        out.append(f"{heads[i % len(heads)]}{tails[(i * 5) % len(tails)]}"
                   f"{tails[(i * 11 + 3) % len(tails)]}")
    return out


@pytest.fixture(scope="module")
def common_dict():
    path = REPO / srp.COMMON_DICT_REL
    if not path.exists():
        pytest.skip("公共人名词典缺失，跳过重合率相关用例")
    words = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        w = line.strip()
        if w and not w.startswith("#"):
            words.add(w)
    return words


def _repo_full_name_list() -> list[str]:
    cfg = json.loads((REPO / "scripts/config.json").read_text(encoding="utf-8"))
    return list(cfg.get("full_name_list") or [])


# ---------------------------------------------------------------------------
# 1) 指纹识别能力
# ---------------------------------------------------------------------------
def test_roster_fingerprint_hits_real_shaped_list(common_dict):
    roster = _fake_roster(60)
    hit = srp._judge_roster("full_name_list", roster, common_dict)
    assert hit is not None, "合成真实名册未被识别"
    assert hit["count"] == 60
    assert hit["surname_ratio"] >= srp._ROSTER_MIN_SURNAME_RATIO


def test_phrase_list_is_not_flagged(common_dict):
    """关键反例：短语/词边界表不得判为名册（否则门禁变成噪音源）。"""
    phrases = _phrase_list(80)
    hit = srp._judge_roster("word_boundary_pairs", phrases, common_dict)
    assert hit is None, f"短语表被误判为名册：{hit}"


def test_common_dictionary_overlap_exempts(common_dict):
    """与公共词典高度重合的数组（词库/合成夹具）不判名册。"""
    words = list(common_dict)[:300]
    hit = srp._judge_roster("some_public_dict", words, common_dict)
    assert hit is None, "公共词库被误判为真实名册"


def test_short_list_below_threshold_ignored(common_dict):
    hit = srp._judge_roster("full_name_list", _fake_roster(10), common_dict)
    assert hit is None


def test_json_walk_reports_path(common_dict):
    payload = json.dumps({"a": {"full_name_list": _fake_roster(60)}})
    hits = srp.detect_rosters_in_json(payload, common_dict)
    assert hits, "嵌套路径下的名册未检出"
    assert hits[0]["where"] == "$.a.full_name_list"


def test_txt_roster_detected(common_dict):
    text = "\n".join(_fake_roster(220))
    hit = srp.detect_roster_in_text(text, common_dict)
    assert hit is not None and hit["count"] == 220


# ---------------------------------------------------------------------------
# 2) 内容指纹豁免（Issue #96 收口的核心机制）
# ---------------------------------------------------------------------------
def test_fingerprint_algorithm_is_order_insensitive():
    """同名册换个排列顺序，指纹必须不变——否则每次重排都会误阻断。"""
    values = _fake_roster(60)
    assert srp.roster_fingerprint(values) == srp.roster_fingerprint(list(reversed(values)))


def test_fingerprint_algorithm_is_content_sensitive():
    """多塞一条即失配——这是"不按路径豁免"的核心保证。"""
    values = _fake_roster(60)
    before = srp.roster_fingerprint(values)
    after = srp.roster_fingerprint(values + ["钱多多"])
    assert before != after


def test_fingerprint_algorithm_normalizes_whitespace_and_duplicates():
    """去空白、去重是算法的一部分：否则重排+重复会污染指纹。"""
    values = _fake_roster(60)
    noisy = [f" {v} " for v in values] + [values[0]]
    assert srp.roster_fingerprint(noisy) == srp.roster_fingerprint(values)


def test_exemption_table_exists_and_covers_synthetic_fixture():
    """豁免表必须登记仓库内的合成夹具路径与位置。"""
    table = srp.load_fingerprint_exemptions(REPO)
    assert table, "内容指纹豁免表缺失或为空"
    assert ("scripts/config.json", "$.full_name_list") in table
    assert ("scripts/rules/name.json", "$.full_name_list") in table


def test_exemption_table_entries_are_self_consistent():
    """表内每条 entry 的指纹必须与实际内容对得上（防止表与代码漂移）。"""
    table = srp.load_fingerprint_exemptions(REPO)
    checked = 0
    for (rel_path, where), entry in table.items():
        target = REPO / rel_path
        if not target.exists():
            continue
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        values = _dig(data, where)
        if values is None:
            continue
        assert srp.roster_fingerprint(values) == entry["fingerprint"], \
            f"{rel_path} :: {where} 的指纹与内容不一致，豁免表已失效"
        if isinstance(entry.get("count"), int):
            assert entry["count"] == len(values), \
                f"{rel_path} :: {where} 的条数与内容不一致"
        checked += 1
    assert checked >= 4, f"实际校验的 entry 过少（{checked}），豁免表可能整体失效"


def _dig(data, where: str):
    """按 `$.a.b` / `$.a[0]` 形式的路径取值，取不到返回 None。"""
    if not where or not where.startswith("$"):
        return None
    node = data
    for part in where[1:].split("."):
        if not part:
            continue
        idx = None
        if "[" in part:
            part, _, idx_s = part.partition("[")
            idx = int(idx_s.rstrip("]"))
        if part:
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        if idx is not None:
            if not isinstance(node, list) or idx >= len(node):
                return None
            node = node[idx]
    return node if isinstance(node, list) else None


def test_repo_synthetic_roster_is_detected_but_exempted(common_dict):
    """关键断言：检测器**仍然看得见**这份名单，只是被内容指纹豁免。

    #96 收口后本仓库不再有真实名册，扫描必须绿；但绿的原因必须是
    "豁免表命中"，而**不是**"检测被关掉"或"检测器坏了"。
    """
    values = _repo_full_name_list()
    assert values, "合成夹具缺失，#96 收口状态异常"
    common = srp._load_common_dict(REPO)
    hit = srp._judge_roster("full_name_list", values, common)
    assert hit is not None, "形态判定失效：检测器已看不见这份名单"
    entry = srp.is_fingerprint_exempt(REPO, "scripts/config.json",
                                      "$.full_name_list", values)
    assert entry is not None, "合成夹具未被内容指纹豁免"


def test_detect_json_marks_exempted_findings(common_dict):
    """detect_rosters_in_json 必须把豁免项**标记出来**而不是静默丢弃。

    静默丢弃会让上层拿不到豁免计数，日志里看不出"为什么没命中"。
    """
    text = (REPO / "scripts/config.json").read_text(encoding="utf-8")
    hits = srp.detect_rosters_in_json(text, common_dict, REPO, "scripts/config.json")
    assert hits, "合成夹具未被形态判定命中"
    marked = [h for h in hits if h.get("exempted")]
    assert marked, "豁免项未打 exempted 标记（会被静默丢弃，豁免审计失效）"
    assert all(h.get("exempt_reason") for h in marked)


def test_fingerprint_exemption_breaks_when_content_changes():
    """内容被篡改 → 立刻恢复阻断（按路径豁免的永久盲区必须不存在）。"""
    values = _repo_full_name_list()
    tampered = values + ["钱多多"]
    entry = srp.is_fingerprint_exempt(REPO, "scripts/config.json",
                                      "$.full_name_list", tampered)
    assert entry is None, "内容被篡改后仍被豁免——存在永久盲区"


def test_fingerprint_exemption_breaks_when_path_changes():
    """同一份内容挪到别的路径 → 不豁免。"""
    values = _repo_full_name_list()
    entry = srp.is_fingerprint_exempt(REPO, "scripts/config.json.bak",
                                      "$.full_name_list", values)
    assert entry is None, "换路径后仍被豁免——存在永久盲区"


def test_fingerprint_exemption_breaks_when_position_changes():
    """同一份内容挪到别的 JSON 位置 → 不豁免。"""
    values = _repo_full_name_list()
    entry = srp.is_fingerprint_exempt(REPO, "scripts/config.json",
                                      "$.some_other_list", values)
    assert entry is None, "换位置后仍被豁免——存在永久盲区"


# ---------------------------------------------------------------------------
# 3) 存量基线机制（用临时仓库验证，不再依赖本仓库存量）
# ---------------------------------------------------------------------------
def test_baseline_is_cleared_after_issue96():
    """#96 收口后按路径基线必须为空——按路径豁免是永久盲区，不得再累积。"""
    baseline = srp.load_baseline(REPO)
    assert baseline == set(), f"存量基线应为空，实际有 {len(baseline)} 条"


def test_baseline_file_documents_why_it_was_cleared():
    path = REPO / srp.BASELINE_REL
    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data.get("entries") == []
    assert data.get("_cleared"), "基线文件缺少清空原因说明"


def _build_min_repo(tmp_path: Path) -> Path:
    """构造一个最小可扫描仓库：config.json 结构合规 + 一份可命中名册。

    必须带上公共人名词典：名册判据依赖「与公共词典的重合率」，
    词典缺失时 overlap 为 None，形态判据不成立 —— 那样测的就不是名册检测了。
    """
    repo = tmp_path / "mini"
    (repo / "scripts" / "data").mkdir(parents=True)
    (repo / "scripts" / "config.json").write_text(json.dumps({
        "bank_names": [],
        "bank_names_file": "scripts/data/bank_names.txt",
    }, ensure_ascii=False), encoding="utf-8")
    (repo / "scripts" / "data" / "bank_names.txt").write_text("", encoding="utf-8")
    shutil.copyfile(REPO / srp.COMMON_DICT_REL,
                    repo / "scripts" / "data" / "common_name_dict.txt")
    (repo / "roster.json").write_text(json.dumps({
        "roster": _fake_roster(60),
    }, ensure_ascii=False), encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=False,
                   capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=False,
                   capture_output=True)
    return repo


def test_baseline_exempts_existing_but_not_new(tmp_path):
    """基线机制本身仍然可用：存量登记后不阻断，新增名册一律阻断。"""
    repo = _build_min_repo(tmp_path)
    common = srp._load_common_dict(repo)

    files = [repo / "roster.json"]
    findings = srp.check_name_rosters(repo, files)
    assert findings, "新名册未被检出"

    # 登记为存量基线后，非 strict 模式不阻断
    baseline_path = repo / srp.BASELINE_REL
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(json.dumps({"entries": [{
        "path": "roster.json", "where": "$.roster"}]}, ensure_ascii=False),
        encoding="utf-8")
    baseline = srp.load_baseline(repo)
    assert ("roster.json", "$.roster") in baseline

    findings = srp.check_name_rosters(repo, files)
    new_hits = [h for h in findings
                if (h.get("path", ""), h.get("where") or "") not in baseline]
    assert new_hits == [], "已登记的存量名册未被基线豁免"


def test_strict_mode_ignores_baseline(tmp_path):
    """--strict 不豁免基线：发布路径必须零名册。

    注意：strict 的语义在 `main()` 里实现（`baseline = set() if args.strict`），
    `check_name_rosters()` 本身不看基线，所以这里必须走 CLI 才能验到。
    """
    repo = _build_min_repo(tmp_path)
    baseline_path = repo / srp.BASELINE_REL
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(json.dumps({"entries": [{
        "path": "roster.json", "where": "$.roster"}]}, ensure_ascii=False),
        encoding="utf-8")

    # 非 strict：基线登记后不阻断
    proc = subprocess.run([sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
                           "--repo", str(repo)],
                          capture_output=True, text=True)
    assert proc.returncode == 0, f"已登记的存量名册未被基线豁免：{proc.stderr}"

    # strict：基线一律不算豁免 → 必须阻断
    proc = subprocess.run([sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
                           "--repo", str(repo), "--strict"],
                          capture_output=True, text=True)
    assert proc.returncode == 1, "--strict 语义下基线未被忽略"


# ---------------------------------------------------------------------------
# 4) CLI 行为（#96 收口后的仓库现状）
# ---------------------------------------------------------------------------
def test_cli_passes_after_issue96():
    """收口后仓库扫描必须通过，且名册命中为 0（豁免不算命中）。"""
    proc = subprocess.run([sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
                           "--repo", str(REPO)],
                          capture_output=True, text=True)
    assert proc.returncode == 0, f"收口后仓库扫描应通过：{proc.stderr}"
    assert "名册命中 0 处" in proc.stdout


def test_cli_reports_fingerprint_exemption():
    """CLI 必须把豁免数打出来——否则"为什么没命中"无从追溯。"""
    proc = subprocess.run([sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
                           "--repo", str(REPO), "--strict"],
                          capture_output=True, text=True)
    assert proc.returncode == 0, f"--strict 应通过：{proc.stderr}"
    assert "内容指纹豁免" in proc.stdout, "CLI 未输出豁免计数"
    assert srp.FINGERPRINT_EXEMPTIONS_REL in proc.stdout


def test_cli_strict_passes_after_issue96():
    """--strict 发布路径在收口后必须绿（豁免在 strict 下同样生效）。"""
    proc = subprocess.run([sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
                           "--repo", str(REPO), "--strict"],
                          capture_output=True, text=True)
    assert proc.returncode == 0, f"--strict 未通过：{proc.stderr}"


def test_cli_blocks_injected_roster(tmp_path):
    """向扫描目录注入一份新名册 → 必须阻断（这是 #97 的核心目的）。"""
    repo = _build_min_repo(tmp_path)
    proc = subprocess.run([sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
                           "--repo", str(repo), "--strict"],
                          capture_output=True, text=True)
    assert proc.returncode == 1, "注入名册未被 --strict 阻断"
    assert "roster.json" in proc.stdout + proc.stderr


def test_cli_output_never_leaks_names():
    """扫描输出不得出现名册条目原文。"""
    names = [n for n in _repo_full_name_list()[:5] if isinstance(n, str) and len(n) >= 2]
    if not names:
        pytest.skip("合成夹具缺失")
    proc = subprocess.run([sys.executable, str(REPO / "scripts/scan_repo_pii.py"),
                           "--repo", str(REPO), "--strict"],
                          capture_output=True, text=True)
    for n in names:
        assert n not in proc.stdout and n not in proc.stderr


# ---------------------------------------------------------------------------
# 5) 分发包模式（Issue #96 的发布断言）
# ---------------------------------------------------------------------------
def _make_pkg(tmp_path: Path, with_roster: bool) -> Path:
    zip_path = tmp_path / "pkg.zip"
    cfg = {"full_name_list": _fake_roster(60) if with_roster else [],
           "extra_name_list": []}
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("scripts/config.json", json.dumps(cfg, ensure_ascii=False))
    return zip_path


def test_package_mode_flags_roster(tmp_path):
    zip_path = _make_pkg(tmp_path, with_roster=True)
    problems = srp.scan_package(zip_path)
    assert problems, "含名册的分发包未被拦截"
    assert "full_name_list" in problems[0]


def test_package_mode_passes_clean_pkg(tmp_path):
    zip_path = _make_pkg(tmp_path, with_roster=False)
    assert srp.scan_package(zip_path) == []


def test_package_mode_exempts_matching_synthetic_fixture(tmp_path):
    """包内路径与内容都对上豁免表 → 放行（发布包内含合成夹具是预期状态）。"""
    values = _repo_full_name_list()
    zip_path = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("scripts/config.json", json.dumps({
            "full_name_list": values}, ensure_ascii=False))
    assert srp.scan_package(zip_path) == [], "内容一致的合成夹具包被误拦"


def test_package_mode_blocks_tampered_fixture(tmp_path):
    """包内内容被篡改 → 立刻阻断（豁免不得随包外泄）。"""
    values = _repo_full_name_list() + ["钱多多"]
    zip_path = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("scripts/config.json", json.dumps({
            "full_name_list": values}, ensure_ascii=False))
    problems = srp.scan_package(zip_path)
    assert problems, "被篡改的合成夹具包未被拦截"


def test_manifest_assertion(tmp_path):
    good = tmp_path / "m1.json"
    good.write_text(json.dumps({"pii_stripped": True}), encoding="utf-8")
    assert srp.check_manifest_stripped(good) == []

    bad = tmp_path / "m2.json"
    bad.write_text(json.dumps({"pii_stripped": False}), encoding="utf-8")
    assert srp.check_manifest_stripped(bad), "pii_stripped=false 未被拦截"

    missing = tmp_path / "m3.json"
    assert srp.check_manifest_stripped(missing), "manifest 缺失未被拦截"


def test_real_v161_package_is_blocked():
    """实测证据锁定：v1.6.1 公开包确实含名册，必须被 --strict 拦截。"""
    pkg = (Path.home() / "Cework/MyWorkspace/文档脱敏项目/packages/"
           "v1.6.1-dist/doc-redact-1.6.1.zip")
    if not pkg.exists():
        pytest.skip("本机无 v1.6.1 分发包样本")
    problems = srp.scan_package(pkg)
    assert problems, "历史泄漏包未被拦截"
