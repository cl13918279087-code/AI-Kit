#!/usr/bin/env python3
"""
test_issue102_history_and_release_audit.py — Issue #102 回归测试

【缺陷】#96 收口后，`scan_repo_pii.py` 能守住工作区快照与**待发布**产物，
但两个面完全没覆盖：
  1. **git 历史**：`git show <旧提交>:scripts/config.json` 仍可导出 7,399 条真实吴艾；
  2. **已发布资产**：v1.6.0 / v1.6.1 的 `.zip` 仍可匿名下载，manifest 的
     `pii_stripped` 为 `false`。
「HEAD 干净」被当成「仓库干净」，「本次构建达标」被当成「线上资产达标」。

【本测试锁定什么】
  1. 历史扫描能命中「只存在于历史、当前快照已删除」的名册（这是核心场景：
     只在 HEAD 扫的话永远是绿的）；
  2. 历史扫描**不回显名单条目**（只报条数与指纹），避免日志二次泄露；
  3. 历史存量按指纹登记后默认放行并 WARN，`--strict` 下仍失败——
     存量可见但不遮挡新增；
  4. 干净仓库不误报；
  5. 已发布资产审计：`pii_stripped=false` / 缺 manifest / 缺 zip 均判失败；
  6. 资产存量登记必须带**到期日**，到期即失败（不允许无限期挂账）；
  7. 两个脚本都以 `main()` 返回码对外，便于接入 CI。

全部夹具使用合成吴艾，不引入任何真实吴艾。
"""
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import audit_release_assets as ara  # noqa: E402
import scan_history_pii as shp  # noqa: E402
import scan_repo_pii as srp  # noqa: E402


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------
def _fake_roster(n: int = 600) -> list[str]:
    """构造 n 条合成吴艾：常见姓氏 + 2 个汉字。

    条数默认取 600：临时仓库里没有 `common_name_dict.txt`，无法走「重合率」
    判据，故让夹具落到 `*_name_list` 键名的条数判据（阈值 500）上，
    使测试不依赖外置词典也保持确定性。
    """
    surnames = list("赵钱孙杨戈藏吴郑王冯陈褚卫蒋沈曾符朱秦尤许何吕施张孔曹严华")
    tails = "泽宇宁轩晨涵睿彤欣怡嘉铭彦博"
    common = srp._load_common_dict(REPO)
    out: list[str] = []
    # 用「进制编码」展开组合，避免 (i*7)%14 / (i*13+5)%14 周期性重复→死循环
    for i in range(len(surnames) * len(tails) * len(tails)):
        if len(out) >= n:
            break
        name = (f"{surnames[i % len(surnames)]}"
                f"{tails[(i // len(surnames)) % len(tails)]}"
                f"{tails[(i // (len(surnames) * len(tails))) % len(tails)]}")
        if name not in out and (common is None or name not in common):
            out.append(name)
    return out


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e",
             "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
    )


@pytest.fixture()
def repo_with_history_roster(tmp_path: Path) -> Path:
    """仓库：先提交含名册的 config.json，再提交一次把它清空的版本。

    这样当前快照是干净的（工作区扫描绿），只有历史里留着名册——
    正是 Issue #102 描述的形态。
    """
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "config.json").write_text(
        json.dumps({"full_name_list": _fake_roster()}, ensure_ascii=False),
        encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "add roster")
    (repo / "scripts" / "config.json").write_text(
        json.dumps({"full_name_list": []}, ensure_ascii=False), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "strip roster")
    return repo


def _release(tag: str, stripped: bool | None, *,
             with_manifest: bool = True, with_zip: bool = True) -> dict:
    assets = []
    if with_zip:
        assets.append({"name": "doc-redact-x.zip",
                       "browser_download_url": "https://example.invalid/z"})
    if with_manifest:
        payload = {} if stripped is None else {"pii_stripped": stripped}
        assets.append({"name": "doc-redact-x.manifest.json",
                       "browser_download_url": f"https://example.invalid/{tag}",
                       "payload": json.dumps(payload)})
    return {"tag_name": tag, "name": tag, "draft": False, "assets": assets}


def _loader(release: dict):
    """把 release 里的 payload 当作「下载到的 manifest」。"""
    table = {a["browser_download_url"]: a.get("payload", "")
             for a in release["assets"]}
    return lambda url: table[url]


# ---------------------------------------------------------------------------
# 历史扫描
# ---------------------------------------------------------------------------
def test_history_scan_finds_roster_only_present_in_history(repo_with_history_roster: Path):
    """当前快照已清空，但历史 blob 仍应命中。"""
    hits = shp.scan_history(repo_with_history_roster)
    assert hits, "历史中的名册未被发现——HEAD 干净不等于仓库干净"
    assert any(h.count >= 500 for h in hits)
    assert any("scripts/config.json" in p for h in hits for p in h.paths)


def test_history_scan_never_echoes_entries(repo_with_history_roster: Path, capsys):
    """输出只含条数与指纹，不得出现任何名单条目。"""
    rc = shp.main(["--repo", str(repo_with_history_roster)])
    out = capsys.readouterr().out
    assert rc == 1
    for name in _fake_roster():
        assert name not in out, "扫描输出泄露了名单条目"


def test_history_scan_baseline_exempts_but_strict_fails(repo_with_history_roster: Path):
    """指纹登记后默认放行（WARN），--strict 仍失败。

    `--update-baseline` 写出的条目**不带** synthetic 标记（那是人工确认“真实姓名已清除”
    之后才允许置位），所以 --strict 仍必须失败。
    """
    rc_base = shp.main(["--repo", str(repo_with_history_roster), "--update-baseline"])
    assert rc_base == 0
    baseline = json.loads((repo_with_history_roster / shp.BASELINE_REL)
                          .read_text(encoding="utf-8"))
    assert baseline["entries"], "基线应登记至少一条指纹"
    assert not any(e.get("synthetic") for e in baseline["entries"].values()), \
        "--update-baseline 不得自动置 synthetic"

    assert shp.main(["--repo", str(repo_with_history_roster)]) == 0
    assert shp.main(["--repo", str(repo_with_history_roster), "--strict"]) == 1


def test_history_scan_synthetic_entry_passes_even_strict(repo_with_history_roster: Path):
    """标了 synthetic 的指纹（真实姓名已清除的合成夹具）连 --strict 也放行，但仍逐条打印。"""
    assert shp.main(["--repo", str(repo_with_history_roster), "--update-baseline"]) == 0
    path = repo_with_history_roster / shp.BASELINE_REL
    data = json.loads(path.read_text(encoding="utf-8"))
    for entry in data["entries"].values():
        entry["synthetic"] = True
        entry["reason"] = "测试：合成夹具"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    assert shp.main(["--repo", str(repo_with_history_roster), "--strict"]) == 0


def test_history_scan_new_fingerprint_fails_even_with_synthetic_entries(
        repo_with_history_roster: Path, tmp_path: Path):
    """synthetic 标记只能覆盖已登记指纹， novos指纹仍然 FAIL。"""
    assert shp.main(["--repo", str(repo_with_history_roster), "--update-baseline"]) == 0
    path = repo_with_history_roster / shp.BASELINE_REL
    data = json.loads(path.read_text(encoding="utf-8"))
    for entry in data["entries"].values():
        entry["synthetic"] = True
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert shp.main(["--repo", str(repo_with_history_roster)]) == 0

    # 新提交带来一份**不同**的名册 -> 新指纹 -> 必须失败
    # （指纹对顺序不敏感，所以必须改内容而不能只改顺序）
    roster = list(_fake_roster())
    roster[0] = "钱丰丰"
    assert roster != _fake_roster()
    (repo_with_history_roster / "scripts").mkdir(exist_ok=True)
    (repo_with_history_roster / "scripts" / "config2.json").write_text(
        json.dumps({"full_name_list": roster}, ensure_ascii=False),
        encoding="utf-8")
    _git(repo_with_history_roster, "add", "-A")
    _git(repo_with_history_roster, "commit", "-qm", "add another roster")
    assert shp.main(["--repo", str(repo_with_history_roster)]) == 1


def test_history_scan_clean_repo_passes(tmp_path: Path):
    """无历史名册的仓库应通过且无 WARN。"""
    repo = tmp_path / "clean"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.json").write_text(json.dumps({"k": ["值一", "值二"]}),
                                 encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    assert shp.main(["--repo", str(repo)]) == 0
    assert shp.scan_history(repo) == []


# ---------------------------------------------------------------------------
# 已发布资产审计
# ---------------------------------------------------------------------------
def test_audit_flags_unstripped_release():
    """pii_stripped=false 必须判失败（v1.6.0 / v1.6.1 的实际形态）。"""
    rel = _release("v1.6.1", False)
    finding = ara.audit_one(rel, _loader(rel))
    assert finding.pii_stripped is False
    assert finding.problems
    text, failed = ara.render([finding], strict=False)
    assert failed and "pii_stripped" in text


def test_audit_passes_stripped_release():
    rel = _release("v1.6.2", True)
    finding = ara.audit_one(rel, _loader(rel))
    assert not finding.problems
    _, failed = ara.render([finding], strict=False)
    assert not failed


def test_audit_flags_missing_manifest_and_zip():
    """缺 manifest 无法自证已剥离；缺 zip 说明资产不完整。"""
    no_manifest = _release("v0.1", True, with_manifest=False)
    f1 = ara.audit_one(no_manifest, _loader(no_manifest))
    assert any("manifest" in p for p in f1.problems)

    no_zip = _release("v0.2", True, with_zip=False)
    f2 = ara.audit_one(no_zip, _loader(no_zip))
    assert any(".zip" in p for p in f2.problems)


def test_audit_baseline_requires_expiry_and_expires():
    """存量登记：未到期 WARN 放行，到期即 FAIL；缺到期日视为已到期。"""
    rel = _release("v1.6.1", False)
    finding = ara.audit_one(rel, _loader(rel))

    fresh = {"v1.6.1": {"expires": "2026-12-31", "reason": "待下架"}}
    ara.apply_baseline([finding], fresh, date(2026, 12, 19))
    _, failed = ara.render([finding], strict=False)
    assert not failed, "未到期的存量应放行（保持 CI 可见且不遮挡新增）"

    finding = ara.audit_one(rel, _loader(rel))
    ara.apply_baseline([finding], fresh, date(2027, 1, 1))
    _, failed = ara.render([finding], strict=False)
    assert failed, "存量登记到期后必须失败，不允许无限期挂账"

    finding = ara.audit_one(rel, _loader(rel))
    no_expiry = {"v1.6.1": {"reason": "忘了写到期日"}}
    ara.apply_baseline([finding], no_expiry, date(2026, 12, 19))
    _, failed = ara.render([finding], strict=False)
    assert failed, "缺到期日的存量登记应按已到期处理"


def test_audit_strict_ignores_baseline():
    rel = _release("v1.6.1", False)
    finding = ara.audit_one(rel, _loader(rel))
    ara.apply_baseline([finding], {"v1.6.1": {"expires": "2099-01-01"}},
                       date(2026, 12, 19))
    _, failed = ara.render([finding], strict=True)
    assert failed


# ---------------------------------------------------------------------------
# 基线与登记文件
# ---------------------------------------------------------------------------
def test_release_baseline_entries_are_wellformed():
    """仓库内的存量登记必须条目齐备且带到期日。"""
    path = REPO / ara.BASELINE_REL
    if not path.exists():
        pytest.skip("尚未登记 Release 存量")
    entries = ara.load_baseline(path)
    for tag, entry in entries.items():
        assert entry.get("expires"), f"{tag} 缺到期日"
        assert entry.get("reason"), f"{tag} 缺处置理由"


def test_history_baseline_entries_are_wellformed():
    """历史存量登记必须只含指纹/条数/路径，不得含名单内容。"""
    path = REPO / shp.BASELINE_REL
    if not path.exists():
        pytest.skip("尚未登记历史存量")
    entries = json.loads(path.read_text(encoding="utf-8"))["entries"]
    for fingerprint, entry in entries.items():
        assert len(fingerprint) == shp.FINGERPRINT_LEN
        assert isinstance(entry.get("count"), int)
        assert isinstance(entry.get("paths"), list)
