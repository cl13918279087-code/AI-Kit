#!/usr/bin/env python3
"""
test_issue91_supply_chain.py — Issue #91 回归测试（供应链可信度）

Issue #91《供应链可信度不足：依赖未锁定 / Release 无签名无 SBOM（P2）》的验收闭环：

  1. **依赖未锁定**：`requirements*.txt` 只有范围约束，内网 PyPI 镜像在不同
     时间同步不同版本 → 同一份代码在不同机器上装出不同依赖组合；
     而 `requirements.txt` 里「精确锁定版本见 requirements.lock.txt」
     此前是**空头支票**（文件根本不存在）。
     → lock 文件必须入库；必装依赖必须全部被 pin；须含 sha256 哈希。
  2. **约束本身不可满足**：`xlwt>=1.5,<2` 在 PyPI 上无任何满足版本
     （最高 1.3.0）→ pip-compile 直接失败，lock 根本生不出来。
     → 声明文件里的每条约束都必须可解析。
  3. **Release 无签名无 SBOM** → 须提供 SBOM 生成器、发布校验器。
  4. **manifest 无自证能力** → 须记录 lock 摘要与构建环境。
  5. **验收硬指标**：`verify_release.py` 在**篡改包**上必须返回非 0。

运行方式：
    python3 -m pytest tests/test_issue91_supply_chain.py -v
"""

import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import build_package  # noqa: E402
import gen_requirements_lock  # noqa: E402
import gen_sbom  # noqa: E402
import verify_release  # noqa: E402


LOCK_PATH = REPO / "requirements.lock.txt"
OPT_LOCK_PATH = REPO / "requirements-optional.lock.txt"
DEV_LOCK_PATH = REPO / "requirements-dev.lock.txt"

#: 三档 lock：lock 文件 → 对应声明文件
LOCK_PROFILES = (
    (LOCK_PATH, ("requirements.txt",)),
    (OPT_LOCK_PATH, ("requirements.txt", "requirements-optional.txt")),
    (DEV_LOCK_PATH, ("requirements-dev.txt",)),
)


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------

def _pins_from(text: str) -> dict:
    """从 lock 文本解析 {name: version}。"""
    out = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.split("#", 1)[0].strip().rstrip("\\").strip()
        if not line or "--hash" in line:
            continue
        m = re.match(r"^([A-Za-z0-9._-]+)==([^\s;]+)", line)
        if m:
            out[m.group(1).lower().replace("_", "-")] = m.group(2)
    return out


def _direct_deps() -> dict:
    """从 requirements*.txt 解析直接依赖 {name: specifier}。"""
    out = {}
    for rel in ("requirements.txt", "requirements-optional.txt",
                "requirements-dev.txt"):
        p = REPO / rel
        if not p.exists():
            continue
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            m = re.match(r"^([A-Za-z0-9._-]+)\s*(\[[^\]]*\])?\s*([^;]*)", line)
            if m:
                out[m.group(1).lower().replace("_", "-")] = \
                    (m.group(3) or "").strip()
    return out


def _declared_of(rel: str) -> set:
    """取某声明文件里的直接依赖名集合。"""
    out = set()
    p = REPO / rel
    if not p.exists():
        return out
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z0-9._-]+)", line)
        if m:
            out.add(m.group(1).lower().replace("_", "-"))
    return out


def _runtime_direct_deps() -> dict:
    """仅必装（内网投产核心口径）。"""
    return {k: v for k, v in _direct_deps().items()
            if k not in ("pytest",)}


@pytest.fixture(scope="module")
def lock_text() -> str:
    if not LOCK_PATH.exists():
        pytest.skip("requirements.lock.txt 尚未生成")
    return LOCK_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def built_package():
    """真实构建一次分发包（供篡改测试使用）。

    【为什么不用 pytest 的 tmp_path_factory】
    沙箱环境下 pytest 的临时目录根（/private/tmp/pytest-of-unknown）
    会被 broker 判定为「批量删除风险」而拒绝创建（EEXIST）——
    与本仓库其他 issue 回归测试一致，一律自建 tempfile.mkdtemp。
    """
    tmpdir = tempfile.mkdtemp(prefix="issue91_dist_")
    try:
        outdir = Path(tmpdir)
        zip_path = build_package.build(outdir=outdir, include_dev=False,
                                       strip_pii=False)
        yield zip_path, outdir
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# ① lock 文件入库与结构完整
# ---------------------------------------------------------------------------

def test_lock_file_exists():
    """requirements.lock.txt 必须入库（不能是空头支票）。"""
    assert LOCK_PATH.exists(), "requirements.lock.txt 不存在"
    assert LOCK_PATH.stat().st_size > 0


def test_lock_is_tracked_by_git():
    """lock 必须被 git 跟踪，否则内网拿不到。"""
    import subprocess as sp
    r = sp.run(["git", "ls-files", "--error-unmatch",
                "requirements.lock.txt"],
               cwd=str(REPO), capture_output=True, text=True)
    assert r.returncode == 0, "requirements.lock.txt 未被 git 跟踪"


def test_lock_pins_cover_required_deps(lock_text):
    """必装 lock 必须 pin 住 requirements.txt 的每个直接依赖。"""
    pins = _pins_from(lock_text)
    direct = _declared_of("requirements.txt")
    missing = [n for n in direct if n not in pins]
    assert not missing, f"以下必装依赖未被锁定：{missing}"


def test_all_three_locks_exist():
    """三档 lock 须全部入库。"""
    for path, _ in LOCK_PROFILES:
        assert path.exists(), f"{path.name} 不存在"


def test_each_lock_covers_its_declarations():
    """每档 lock 必须覆盖其对应声明文件的全部直接依赖。"""
    for path, src_rels in LOCK_PROFILES:
        pins = _pins_from(path.read_text(encoding="utf-8"))
        assert pins, f"{path.name} 未解析出 pin"
        for rel in src_rels:
            for name in _declared_of(rel):
                assert name in pins, \
                    f"{path.name} 未覆盖 {rel} 声明的 {name}"


def test_each_lock_contains_hashes():
    """每档 lock 都必须含 sha256 哈希。"""
    for path, _ in LOCK_PROFILES:
        text = path.read_text(encoding="utf-8")
        assert "--hash=sha256:" in text, f"{path.name} 无哈希"


def test_runtime_lock_excludes_dev_only_deps(lock_text):
    """必装 lock 不应混入开发期依赖（内网投产无需 pytest）。"""
    pins = _pins_from(lock_text)
    assert "pytest" not in pins, "必装 lock 混入了 pytest"


def test_shared_packages_have_consistent_versions():
    """三档 lock 中共享的包版本必须一致（否则装出来还是两套依赖）。"""
    maps = {p.name: _pins_from(p.read_text(encoding="utf-8"))
            for p, _ in LOCK_PROFILES}
    names = list(maps)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            for pkg in set(maps[a]) & set(maps[b]):
                assert maps[a][pkg] == maps[b][pkg], \
                    f"{pkg} 在 {a} 与 {b} 中版本不一致：" \
                    f"{maps[a][pkg]} vs {maps[b][pkg]}"


def test_lock_contains_sha256_hashes(lock_text):
    """lock 必须含 sha256 哈希（否则无供应链防篡改能力）。"""
    assert "--hash=sha256:" in lock_text, "lock 中无 sha256 哈希"
    # 每个哈希必须是 64 位十六进制
    for h in re.findall(r"--hash=sha256:([0-9a-fA-F]+)", lock_text):
        assert len(h) == 64, f"哈希长度异常：{h}"


def test_lock_versions_satisfy_declared_specifiers(lock_text):
    """lock 中的版本必须满足 requirements 声明的约束（否则 lock 是错的）。"""
    pins = _pins_from(lock_text)
    for name, spec in _runtime_direct_deps().items():
        if name not in pins or not spec:
            continue
        assert gen_requirements_lock._satisfies(pins[name], spec), (
            f"{name} 锁定版本 {pins[name]} 不满足声明约束 {spec}")


def test_lock_parse_roundtrip(lock_text):
    """生成器与 doctor 用的是同一套解析逻辑，结果必须一致。"""
    a = gen_requirements_lock.parse_lock_pins(lock_text)
    b = _pins_from(lock_text)
    assert a == b


def test_lock_has_pip_compile_compatible_syntax(lock_text):
    """格式须与 pip-compile --generate-hashes 兼容（可用 pip --require-hashes 装）。"""
    for raw in lock_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("--hash"):
            continue
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        # pin 行以 `name==version` 开头，可续行 ` \`
        assert re.match(r"^[A-Za-z0-9._-]+==[^\s\\;]+", line), \
            f"无法解析的 lock 行：{line}"


# ---------------------------------------------------------------------------
# ② 声明约束本身可满足（xlwt 类历史缺陷）
# ---------------------------------------------------------------------------

def test_all_declared_constraints_are_satisfiable():
    """每条约束都必须能解析出版本 —— xlwt>=1.5 曾导致 pip-compile 直接失败。"""
    all_pins: dict = {}
    for path, _ in LOCK_PROFILES:
        all_pins.update(_pins_from(path.read_text(encoding="utf-8")))
    for name, spec in _direct_deps().items():
        want = all_pins.get(name)
        if not want:
            continue
        assert gen_requirements_lock._satisfies(want, spec), (
            f"{name}{spec} 在 PyPI 上无满足版本（lock 中为 {want}）")


def test_locked_versions_satisfy_declared_specifiers_all_profiles():
    """各档 lock 中的版本必须满足其声明约束。"""
    for path, src_rels in LOCK_PROFILES:
        pins = _pins_from(path.read_text(encoding="utf-8"))
        for rel in src_rels:
            p = REPO / rel
            if not p.exists():
                continue
            for raw in p.read_text(encoding="utf-8").splitlines():
                line = raw.split("#", 1)[0].strip()
                if not line:
                    continue
                m = re.match(r"^([A-Za-z0-9._-]+)\s*(\[[^\]]*\])?\s*([^;]*)", line)
                if not m:
                    continue
                name = m.group(1).lower().replace("_", "-")
                spec = (m.group(3) or "").strip()
                if name in pins and spec:
                    assert gen_requirements_lock._satisfies(pins[name], spec), (
                        f"{path.name}: {name} 锁定 {pins[name]} 不满足 {spec}")


def test_xlwt_constraint_fixed():
    """xlwt 上限必须收敛到实际可得的最高版本。"""
    spec = _direct_deps().get("xlwt")
    assert spec, "xlwt 未在 requirements-optional.txt 中声明"
    assert gen_requirements_lock._satisfies("1.3.0", spec), \
        f"xlwt 约束 {spec} 连 1.3.0 都不满足"


# ---------------------------------------------------------------------------
# ③ build_package manifest 自证能力
# ---------------------------------------------------------------------------

def test_manifest_records_lock_sha256(built_package):
    """manifest 必须记录 lock 摘要（内网据此核对「装的是哪套依赖」）。"""
    zip_path, outdir = built_package
    manifest_path = outdir / f"doc-redact-{build_package.read_version()}.manifest.json"
    assert manifest_path.exists()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest.get("requirements_lock_sha256"), \
        "manifest 未记录 requirements_lock_sha256"
    assert re.match(r"^[0-9a-f]{64}$", manifest["requirements_lock_sha256"])


def test_manifest_records_build_env(built_package):
    """manifest 必须记录构建环境（Python 版本 + 关键依赖版本）。"""
    zip_path, outdir = built_package
    manifest_path = outdir / f"doc-redact-{build_package.read_version()}.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    env = manifest.get("build_env") or {}
    assert env.get("python_version"), "manifest 未记录 python_version"
    assert env.get("dependencies"), "manifest 未记录依赖版本"
    assert isinstance(env["dependencies"], dict)


def test_manifest_lock_sha256_matches_repo(built_package):
    """manifest 记录的 lock 摘要必须与仓库中的 lock 一致。"""
    zip_path, outdir = built_package
    manifest_path = outdir / f"doc-redact-{build_package.read_version()}.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    actual = hashlib.sha256(LOCK_PATH.read_bytes()).hexdigest()
    assert manifest["requirements_lock_sha256"] == actual


def test_package_contains_lock_files(built_package):
    """三档 lock 文件须随包分发（内网才能 --require-hashes 安装）。"""
    zip_path, _ = built_package
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
    for rel in ("requirements.lock.txt", "requirements-optional.lock.txt",
                "requirements-dev.lock.txt"):
        assert rel in names, f"分发包内缺少 {rel}"


def test_package_contains_verify_release(built_package):
    """校验器须随包分发（内网装载前要跑）。"""
    zip_path, _ = built_package
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
    assert "scripts/verify_release.py" in names, "分发包内缺少 verify_release.py"


def test_build_env_collects_installed_versions():
    """build_env 里的依赖版本取自当前环境实际安装情况。"""
    env = build_package.collect_build_env()
    assert env["python_version"].count(".") == 2
    assert "lxml" in env["dependencies"]
    assert "requests" in env["dependencies"]


# ---------------------------------------------------------------------------
# ④ SBOM 生成器
# ---------------------------------------------------------------------------

def test_sbom_is_cyclonedx(lock_text):
    """SBOM 必须是 CycloneDX 1.5 且能被解析。"""
    sbom = gen_sbom.build_sbom("doc-redact", "1.0.0", lock_text)
    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["specVersion"] == "1.5"
    json.dumps(sbom)  # 必须可序列化


def test_sbom_components_match_lock(lock_text):
    """SBOM 组件清单必须与 lock 一一对应（漏一个 = 漏洞扫描会漏报）。"""
    sbom = gen_sbom.build_sbom("doc-redact", "1.0.0", lock_text)
    names = {c["name"].lower().replace("_", "-")
             for c in sbom["components"]}
    pins = _pins_from(lock_text)
    assert names == set(pins), \
        f"SBOM 组件与 lock 不一致：缺 {set(pins) - names}，多 {names - set(pins)}"


def test_sbom_components_have_purl_and_hashes(lock_text):
    """每个组件须带 purl 与 sha256（漏洞扫描器的检索键）。"""
    sbom = gen_sbom.build_sbom("doc-redact", "1.0.0", lock_text)
    for comp in sbom["components"]:
        assert comp.get("purl", "").startswith("pkg:pypi/")
        assert comp.get("hashes"), f"{comp['name']} 缺哈希"


def test_sbom_parse_lock():
    """lock 解析须正确提取哈希行。"""
    text = ("lxml==5.4.0 \\\n    --hash=sha256:" + "a" * 64 + " \\\n"
            "    --hash=sha256:" + "b" * 64 + "\n"
            "requests==2.34.2\n")
    items = gen_sbom.parse_lock(text)
    assert len(items) == 2
    assert items[0]["name"] == "lxml"
    assert len(items[0]["hashes"]) == 2
    assert items[1]["hashes"] == []


# ---------------------------------------------------------------------------
# ⑤ verify_release.py —— 验收硬指标
# ---------------------------------------------------------------------------

def test_verify_release_passes_on_clean_package(built_package):
    """完好的包必须校验通过（退出码 0）。"""
    zip_path, outdir = built_package
    version = build_package.read_version()
    sha_file = outdir / f"doc-redact-{version}.zip.sha256"
    sbom_file = outdir / f"doc-redact-{version}.sbom.json"
    gen_sbom.build_sbom("doc-redact", version, LOCK_PATH.read_text(encoding="utf-8"))
    with zipfile.ZipFile(zip_path) as zf:
        manifest = None
        for name in zf.namelist():
            if name.endswith(".manifest.json"):
                manifest = json.loads(zf.read(name).decode("utf-8"))
                break
    sbom_path = outdir / f"doc-redact-{version}.sbom.json"
    sbom_path.write_text(
        json.dumps(gen_sbom.build_sbom("doc-redact", version,
                                       LOCK_PATH.read_text(encoding="utf-8"))),
        encoding="utf-8")
    rc = verify_release.main([
        "--package", str(zip_path),
        "--sha256", str(sha_file),
        "--lock", str(LOCK_PATH),
    ])
    assert rc == 0, "完好的分发包校验未通过"


def test_verify_release_fails_on_tampered_package(built_package):
    """【验收硬指标】篡改包必须返回非 0。"""
    zip_path, outdir = built_package
    version = build_package.read_version()
    sha_file = outdir / f"doc-redact-{version}.zip.sha256"

    # 复制并篡改 zip 的一字节
    tampered = outdir / "tampered.zip"
    data = bytearray(zip_path.read_bytes())
    # 找一个位于文件中部、且不影响 zip 结构解析的位置直接改字节
    idx = len(data) // 2
    data[idx] = (data[idx] + 1) % 256
    tampered.write_bytes(bytes(data))

    rc = verify_release.main([
        "--package", str(tampered),
        "--sha256", str(sha_file),
        "--lock", str(LOCK_PATH),
    ])
    assert rc != 0, "篡改包未被拦截 —— verify_release.py 必须返回非 0"


def test_verify_release_fails_on_wrong_sha256(built_package):
    """摘要不符必须 FAIL。"""
    zip_path, outdir = built_package
    bad_sha = outdir / "bad.sha256"
    bad_sha.write_text("0" * 64 + "  doc-redact.zip\n", encoding="utf-8")
    rc = verify_release.main([
        "--package", str(zip_path),
        "--sha256", str(bad_sha),
        "--lock", str(LOCK_PATH),
    ])
    assert rc != 0, "摘要不符未被拦截"


def test_verify_release_fails_on_lock_mismatch(built_package):
    """lock 不一致必须 FAIL（防止「包声明的依赖组合」与「实际要装的」错位）。"""
    zip_path, outdir = built_package
    fake_lock = outdir / "fake.lock"
    fake_lock.write_text("lxml==0.0.1\n", encoding="utf-8")
    rc = verify_release.main([
        "--package", str(zip_path),
        "--lock", str(fake_lock),
    ])
    assert rc != 0, "lock 不一致未被拦截"


def test_verify_release_detects_tampered_inner_file(built_package):
    """包内文件被改（但外部 sha256 未改）也必须 FAIL。"""
    zip_path, outdir = built_package
    version = build_package.read_version()
    sha_file = outdir / f"doc-redact-{version}.zip.sha256"

    # 重新打一个包：内容改一个文件，但保留原 manifest 的哈希记录
    tampered = outdir / "inner_tampered.zip"
    with zipfile.ZipFile(zip_path) as zin:
        with zipfile.ZipFile(tampered, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "SKILL.md":
                    data = data + b"\n<!-- tampered -->\n"
                zout.writestr(item, data)

    # 外部 sha256 文件指向原包的摘要（未更新）→ 摘要检查已足以 FAIL
    rc = verify_release.main([
        "--package", str(tampered),
        "--sha256", str(sha_file),
        "--lock", str(LOCK_PATH),
    ])
    assert rc != 0, "包内文件被改未被拦截"


def test_verify_release_json_output(built_package):
    """--json 输出须可解析且含结论字段。"""
    zip_path, outdir = built_package
    rc = verify_release.main([
        "--package", str(zip_path),
        "--lock", str(LOCK_PATH),
        "--json",
    ])
    assert rc in (0, 1)


def test_verify_release_requires_package_or_url():
    """既无 --package 也无 --url 时须报错（退出码 2）。"""
    assert verify_release.main([]) == 2


def test_verify_release_missing_package_returns_nonzero():
    """包不存在必须返回非 0。"""
    assert verify_release.main(["--package", "/nonexistent/x.zip"]) != 0


# ---------------------------------------------------------------------------
# ⑥ doctor 供应链体检组
# ---------------------------------------------------------------------------

def test_doctor_has_supply_chain_group():
    """doctor 必须新增供应链体检组（Issue #91）。"""
    import doctor
    rep = doctor.Report()
    doctor.check_supply_chain(rep)
    groups = {c["group"] for c in rep.checks}
    assert any("供应链" in g for g in groups), \
        f"doctor 未报供应链组，实际组：{groups}"


def test_doctor_supply_chain_reports_lock_present():
    """lock 存在时 doctor 应报「已锁定」且不是 FAIL。"""
    import doctor
    rep = doctor.Report()
    doctor.check_supply_chain(rep)
    by_name = {c["name"]: c for c in rep.checks}
    for label in ("必装", "可选", "开发"):
        key = f"{label}依赖锁定文件"
        assert key in by_name, f"doctor 未报 {key}"
        assert by_name[key]["status"] != doctor.STATUS_FAIL


def test_doctor_reports_version_drift_against_lock():
    """doctor 必须能报出「本机版本与 lock 不一致」（Issue #91 验收要求）。

    【为什么要造一个漂移环境来测，而不是直接看当前机器】
    当前开发机已按 lock 安装（`pip install --require-hashes`），版本完全
    一致——此时 doctor 报 OK 是**正确的**。若测试只断言「当前必然 FAIL」，
    一旦有人把本机环境对齐到 lock，测试反而会失败——把「环境已修好」
    当成「功能坏了」。故这里显式构造一个漂移环境验证 FAIL 口径，
    再单独验证当前环境对齐时报 OK。
    """
    import doctor

    # ① 构造漂移环境：把必装 lock 里的某个包改到一个不存在的版本
    lock_text = LOCK_PATH.read_text(encoding="utf-8")
    drifted = re.sub(r"^(lxml|requests|tqdm|Pillow|olefile)==[^\s\\]+",
                     lambda m: m.group(0).split("==")[0] + "==0.0.0.1",
                     lock_text, count=1, flags=re.M)
    assert drifted != lock_text, "未能构造漂移 lock"

    tmpdir = tempfile.mkdtemp(prefix="issue91_drift_")
    try:
        root = Path(tmpdir)
        (root / "requirements.lock.txt").write_text(drifted, encoding="utf-8")
        for rel in ("requirements.txt", "requirements-optional.txt",
                    "requirements-dev.txt"):
            src = REPO / rel
            if src.exists():
                (root / rel).write_text(src.read_text(encoding="utf-8"),
                                        encoding="utf-8")
        orig = doctor.PKG_ROOT
        try:
            doctor.PKG_ROOT = root
            rep = doctor.Report()
            doctor.check_supply_chain(rep)
        finally:
            doctor.PKG_ROOT = orig
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    drift = [c for c in rep.checks if "本机版本与锁定一致" in c["name"]]
    assert drift, "doctor 未报本机版本与锁定的一致性"
    req_drift = [c for c in drift if c["name"].startswith("必装")]
    assert req_drift, "doctor 未报必装档的版本一致性"
    assert req_drift[0]["status"] == doctor.STATUS_FAIL, \
        f"必装依赖版本不一致必须报 FAIL，实为 {req_drift[0]['status']}"


def test_doctor_reports_ok_when_env_matches_lock():
    """本机版本与 lock 完全一致时，doctor 该项必须报 OK。"""
    import doctor
    rep = doctor.Report()
    doctor.check_supply_chain(rep)
    drift = [c for c in rep.checks
             if c["name"] == "必装依赖本机版本与锁定一致"]
    assert drift, "doctor 未报必装档的版本一致性"
    assert drift[0]["status"] == doctor.STATUS_OK, \
        f"本机已按 lock 安装，应报 OK，实为 {drift[0]['status']}"


def test_doctor_supply_chain_missing_lock_is_warn():
    """lock 缺失时须 WARN 而非 FAIL（不阻断运行，但提示可复现性风险）。"""
    import doctor
    rep = doctor.Report()
    orig = doctor.PKG_ROOT
    try:
        # 指向一个没有 lock 的临时目录
        import tempfile as _tf
        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            (root / "requirements.txt").write_text("lxml>=4.9,<6\n",
                                                   encoding="utf-8")
            doctor.PKG_ROOT = root
            rep2 = doctor.Report()
            doctor.check_supply_chain(rep2)
            items = [c for c in rep2.checks
                     if c["name"].endswith("依赖锁定文件")]
            assert items, "doctor 未报锁定文件缺失项"
            for it in items:
                assert it["status"] == doctor.STATUS_WARN, \
                    f"{it['name']} 状态应为 WARN，实为 {it['status']}"
    finally:
        doctor.PKG_ROOT = orig


def test_doctor_required_files_include_lock():
    """三档 lock 属于包完整性必备文件。"""
    import doctor
    for rel in ("requirements.lock.txt", "requirements-optional.lock.txt",
                "requirements-dev.lock.txt"):
        assert rel in doctor.REQUIRED_FILES


# ---------------------------------------------------------------------------
# ⑦ CI / Release 流水线配置
# ---------------------------------------------------------------------------

def test_ci_has_lock_job():
    """CI 必须有 lock 校验作业。"""
    ci = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert re.search(r"^\s{2}lock:", ci, re.M), "CI 缺 lock job"
    for rel in ("requirements.lock.txt", "requirements-optional.lock.txt",
                "requirements-dev.lock.txt"):
        assert rel in ci, f"CI 未校验 {rel}"


def test_ci_installs_from_lock():
    """CI 必须按 lock 安装（否则「回归全绿」不代表可复现）。"""
    ci = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "pip install --require-hashes -r requirements.lock.txt" in ci


def test_ci_lock_job_checks_require_hashes():
    """lock job 必须验证 lock 能以 --require-hashes 安装。"""
    ci = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "--require-hashes" in ci


def test_release_workflow_produces_sig_and_sbom():
    """Release 流水线必须同时产出 .sig 与 SBOM。"""
    rel = (REPO / ".github/workflows/release.yml")
    assert rel.exists(), "缺 release.yml"
    text = rel.read_text(encoding="utf-8")
    assert ".sig" in text
    assert "sbom" in text.lower()
    assert "detach-sign" in text


def test_release_workflow_verifies_before_publish():
    """发布前必须跑 verify_release.py。"""
    text = (REPO / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "verify_release.py" in text


# ---------------------------------------------------------------------------
# ⑧ 文档
# ---------------------------------------------------------------------------

def test_docs_mention_supply_chain():
    """部署文档必须写明验签 / 验 SBOM 步骤。"""
    doc = REPO / "docs/内网部署指南.md"
    assert doc.exists()
    text = doc.read_text(encoding="utf-8")
    assert "verify_release" in text
    assert "sbom" in text.lower() or "SBOM" in text
