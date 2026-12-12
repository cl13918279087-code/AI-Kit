#!/usr/bin/env python3
"""
test_issue90_temp_lifecycle.py — Issue #90 回归测试（临时区与产物生命周期）

Issue #90《临时区与产物生命周期缺兜底：崩溃残留 / 权限过宽 / 无 TTL 清理（P1）》
的验收闭环：

  1. **崩溃残留**：进程被 `kill -9` / OOM / 断电时，`finally` 不执行，
     `/tmp/redact_docx_*/word/document.xml` 会带着全部明文留在磁盘上。
     → 临时目录须登记属主 PID，进程退出时（atexit / SIGTERM / SIGINT）兜底清理；
       **下次启动**时回收「属主已死」或「超 TTL」的历史残留。
  2. **权限过宽**：产出件与清单默认 0644 → 统一收敛到 0600，目录 0700。
  3. **无原件销毁能力** → 提供默认关闭的 `--shred-input`。
  4. **doctor 报不出临时区风险** → 新增「G. 临时区与生命周期」体检组。

运行方式：
    python3 -m pytest tests/test_issue90_temp_lifecycle.py -v
"""

import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import secure_tmp  # noqa: E402


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

@pytest.fixture()
def tmpdir():
    """自建临时目录（沙箱下 pytest 内置 tmp_path 可能报 EEXIST）。"""
    d = tempfile.mkdtemp(prefix="issue90_")
    try:
        yield Path(d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _make_docx(path: Path, text: str = "联系人张三，手机13812345678") -> Path:
    """构造一个最小可用的 .docx。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   '</Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   '</Relationships>')
        z.writestr("word/document.xml",
                   '<?xml version="1.0" encoding="UTF-8"?>'
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   f'<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    return path


# ---------------------------------------------------------------------------
# 1. 临时目录创建即管控
# ---------------------------------------------------------------------------

def test_mkdtemp_secure_creates_0700(tmpdir):
    """新建临时目录权限必须是 0700（不继承 umask 的不确定结果）。"""
    d = secure_tmp.mkdtemp_secure("redact_docx_", base_dir=str(tmpdir))
    try:
        mode = stat.S_IMODE(d.stat().st_mode)
        assert mode == 0o700, f"临时目录权限应为 0700，实际 {oct(mode)}"
    finally:
        secure_tmp.unregister(d)
        shutil.rmtree(d, ignore_errors=True)


def test_mkdtemp_secure_writes_owner_marker(tmpdir):
    """临时目录须写入属主标记（供下次启动判定「属主是否已死」）。"""
    d = secure_tmp.mkdtemp_secure("redact_docx_", base_dir=str(tmpdir))
    try:
        pid, ts = secure_tmp._read_owner(d)
        assert pid == os.getpid(), f"属主 PID 记录错误：{pid}"
        assert ts and ts > 0, "属主时间戳缺失"
    finally:
        secure_tmp.unregister(d)
        shutil.rmtree(d, ignore_errors=True)


def test_mkdtemp_secure_registers_for_atexit(tmpdir):
    """临时目录必须登记到进程级注册表（atexit 兜底的依据）。"""
    d = secure_tmp.mkdtemp_secure("redact_docx_", base_dir=str(tmpdir))
    try:
        assert str(d) in secure_tmp._registry, "临时目录未登记，atexit 不会清理"
    finally:
        secure_tmp.unregister(d)
        shutil.rmtree(d, ignore_errors=True)


def test_cleanup_registered_removes_all(tmpdir):
    """cleanup_registered() 清理全部登记目录。"""
    dirs = [secure_tmp.mkdtemp_secure("redact_docx_", base_dir=str(tmpdir))
            for _ in range(3)]
    n = secure_tmp.cleanup_registered()
    assert n == 3, f"应清理 3 个，实际 {n}"
    for d in dirs:
        assert not d.exists(), f"残留未清理：{d}"


# ---------------------------------------------------------------------------
# 2. 进程兜底：atexit + signal
# ---------------------------------------------------------------------------

def test_install_process_guards_registers_atexit_and_signals():
    """安装兜底后：SIGTERM/SIGINT 已被接管为兜底处理器。"""
    old_term = signal.getsignal(signal.SIGTERM)
    old_int = signal.getsignal(signal.SIGINT)
    try:
        secure_tmp.install_process_guards()
        assert secure_tmp._guards_installed, "兜底未安装"
        assert signal.getsignal(signal.SIGTERM) is secure_tmp._handle_sigterm
        assert signal.getsignal(signal.SIGINT) is secure_tmp._handle_sigint
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)


def test_sigint_handler_cleans_registered_temp(tmpdir):
    """SIGINT 兜底：先清临时区，再抛 KeyboardInterrupt。"""
    d = secure_tmp.mkdtemp_secure("redact_docx_", base_dir=str(tmpdir))
    with pytest.raises(KeyboardInterrupt):
        secure_tmp._handle_sigint(signal.SIGINT, None)
    assert not d.exists(), "SIGINT 后临时目录未清理"


def test_sigterm_handler_cleans_registered_temp(tmpdir, monkeypatch):
    """SIGTERM 兜底：先清临时区，再按原语义退出（退出动作以替身拦截）。"""
    d = secure_tmp.mkdtemp_secure("redact_docx_", base_dir=str(tmpdir))
    killed = {}

    def _fake_kill(pid, sig):
        killed["pid"] = pid
        killed["sig"] = sig
        raise SystemExit(143)

    monkeypatch.setattr(secure_tmp.os, "kill", _fake_kill)
    monkeypatch.setattr(secure_tmp.signal, "signal",
                        lambda *a, **k: None)  # 不改动真实信号处置
    with pytest.raises(SystemExit):
        secure_tmp._handle_sigterm(signal.SIGTERM, None)
    assert not d.exists(), "SIGTERM 后临时目录未清理"
    assert killed.get("sig") == signal.SIGTERM, "未按原语义转发 SIGTERM"


# ---------------------------------------------------------------------------
# 3. 启动清扫：历史残留
# ---------------------------------------------------------------------------

def test_cleanup_removes_orphan_dir_with_dead_owner(tmpdir):
    """属主进程已死的残留目录 → 立即清理（对应 kill -9 / OOM / 断电）。"""
    d = Path(tempfile.mkdtemp(prefix="redact_docx_", dir=str(tmpdir)))
    (d / secure_tmp._OWNER_FILE).write_text("999999\n0\n", encoding="utf-8")
    removed = secure_tmp.cleanup_stale_temp_dirs(roots=[str(tmpdir)])
    assert str(d) in removed, "属主已死的残留目录未被清理"
    assert not d.exists()


def test_cleanup_keeps_dir_with_live_owner(tmpdir):
    """属主进程仍存活 → 不得清理（避免误删并发任务的工作目录）。"""
    d = Path(tempfile.mkdtemp(prefix="redact_docx_", dir=str(tmpdir)))
    (d / secure_tmp._OWNER_FILE).write_text(
        f"{os.getpid()}\n{time.time()}\n", encoding="utf-8")
    removed = secure_tmp.cleanup_stale_temp_dirs(roots=[str(tmpdir)])
    assert str(d) not in removed, "误删了仍在使用中的临时目录"
    assert d.exists()
    shutil.rmtree(d, ignore_errors=True)


def test_cleanup_respects_ttl_for_unmarked_dirs(tmpdir):
    """无属主标记的目录：未超 TTL 不清理，超 TTL 清理。"""
    young = Path(tempfile.mkdtemp(prefix="redact_docx_", dir=str(tmpdir)))
    old = Path(tempfile.mkdtemp(prefix="redact_docx_", dir=str(tmpdir)))
    os.utime(old, (time.time() - 72 * 3600, time.time() - 72 * 3600))
    removed = secure_tmp.cleanup_stale_temp_dirs(ttl_hours=24, roots=[str(tmpdir)])
    assert str(old) in removed, "超 TTL 的残留目录未清理"
    assert str(young) not in removed, "未超 TTL 的目录被误删"
    shutil.rmtree(young, ignore_errors=True)


def test_cleanup_ignores_unrelated_prefix(tmpdir):
    """只清理本工具前缀的目录，绝不越界删用户自有目录。"""
    other = Path(tempfile.mkdtemp(prefix="my_own_dir_", dir=str(tmpdir)))
    old = Path(tempfile.mkdtemp(prefix="redact_docx_", dir=str(tmpdir)))
    os.utime(old, (time.time() - 72 * 3600, time.time() - 72 * 3600))
    secure_tmp.cleanup_stale_temp_dirs(ttl_hours=24, roots=[str(tmpdir)])
    assert other.exists(), "误删了非本工具的目录"
    shutil.rmtree(other, ignore_errors=True)


def test_stale_temp_dirs_reports_residue(tmpdir):
    """doctor 用的残留清单：应能报出孤儿目录并给出年龄。"""
    d = Path(tempfile.mkdtemp(prefix="redact_docx_", dir=str(tmpdir)))
    (d / secure_tmp._OWNER_FILE).write_text("999999\n0\n", encoding="utf-8")
    items = secure_tmp.stale_temp_dirs(roots=[str(tmpdir)])
    assert any(i["path"] == str(d) for i in items), "残留清单未报出孤儿目录"
    entry = next(i for i in items if i["path"] == str(d))
    assert entry["state"] == "orphan"
    assert entry["age_hours"] >= 0


# ---------------------------------------------------------------------------
# 4. 权限收口
# ---------------------------------------------------------------------------

def test_secure_file_sets_0600(tmpdir):
    """产物文件权限收敛到 0600。"""
    f = tmpdir / "out.docx"
    f.write_bytes(b"x")
    os.chmod(f, 0o644)
    assert secure_tmp.secure_file(f, 0o600)
    assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_secure_dir_sets_0700(tmpdir):
    """产物目录权限收敛到 0700。"""
    d = tmpdir / "work"
    d.mkdir()
    os.chmod(d, 0o755)
    assert secure_tmp.secure_dir(d, 0o700)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_restrict_umask(tmpdir):
    """umask 077 上下文内新建文件默认 0600。"""
    old = os.umask(0o022)
    try:
        with secure_tmp.restrict_umask(0o077):
            f = tmpdir / "umask_probe.txt"
            f.write_text("x")
            assert stat.S_IMODE(f.stat().st_mode) == 0o600
    finally:
        os.umask(old)


# ---------------------------------------------------------------------------
# 5. 原件销毁（--shred-input）
# ---------------------------------------------------------------------------

def test_shred_file_removes_file(tmpdir):
    """shred_file 覆写并删除文件。"""
    f = tmpdir / "secret.docx"
    f.write_bytes(b"sensitive payload" * 100)
    assert secure_tmp.shred_file(f)
    assert not f.exists(), "原件未被删除"


def test_shred_file_missing_returns_false(tmpdir):
    """文件不存在时返回 False（不抛异常）。"""
    assert secure_tmp.shred_file(tmpdir / "not_exists.docx") is False


# ---------------------------------------------------------------------------
# 6. 端到端：产物权限 0600 + --shred-input
# ---------------------------------------------------------------------------

def _run_cli(args, cwd=None):
    env = dict(os.environ)
    env.setdefault("SKILLVAL_TEMPDIR", tempfile.gettempdir())
    return subprocess.run(
        [sys.executable, str(REPO / "scripts" / "redact_all.py"), *args],
        capture_output=True, text=True, cwd=str(cwd or REPO), env=env,
        check=False,
    )


def test_cli_output_file_is_0600(tmpdir):
    """端到端：脱敏产出件权限为 0600。"""
    src = _make_docx(tmpdir / "in.docx")
    out = tmpdir / "out.docx"
    r = _run_cli([str(src), "--output", str(out)])
    assert out.exists(), f"未产出结果文件：{r.stdout}\n{r.stderr}"
    mode = stat.S_IMODE(out.stat().st_mode)
    assert mode == 0o600, f"产出件权限应为 0600，实际 {oct(mode)}"


def test_cli_manifest_is_0600(tmpdir):
    """端到端：脱敏清单权限为 0600。"""
    src = _make_docx(tmpdir / "in2.docx")
    out = tmpdir / "out2.docx"
    r = _run_cli([str(src), "--output", str(out)])
    manifest = Path(str(out) + "_manifest.json")
    assert manifest.exists(), f"未产出清单：{r.stdout}\n{r.stderr}"
    mode = stat.S_IMODE(manifest.stat().st_mode)
    assert mode == 0o600, f"清单权限应为 0600，实际 {oct(mode)}"


def test_cli_shred_input_removes_source(tmpdir):
    """--shred-input：产出成功后原件被覆写并删除。"""
    src = _make_docx(tmpdir / "in3.docx")
    out = tmpdir / "out3.docx"
    r = _run_cli([str(src), "--output", str(out), "--shred-input"])
    assert out.exists(), f"未产出结果文件：{r.stdout}\n{r.stderr}"
    assert not src.exists(), "--shred-input 未销毁原件"
    assert "销毁" in (r.stdout + r.stderr)


def test_cli_without_shred_input_keeps_source(tmpdir):
    """默认不销毁原件（误删不可逆，必须显式请求）。"""
    src = _make_docx(tmpdir / "in4.docx")
    out = tmpdir / "out4.docx"
    _run_cli([str(src), "--output", str(out)])
    assert src.exists(), "默认不应销毁原件"


def test_cli_cleans_stale_temp_on_start(tmpdir):
    """启动即清扫：上次异常终止留下的残留目录被回收。"""
    residue = Path(tempfile.mkdtemp(prefix="redact_docx_", dir=str(tmpdir)))
    (residue / secure_tmp._OWNER_FILE).write_text("999999\n0\n", encoding="utf-8")
    src = _make_docx(tmpdir / "in5.docx")
    out = tmpdir / "out5.docx"
    env = dict(os.environ)
    env["TMPDIR"] = str(tmpdir)
    env["AIKIT_TMPDIR"] = str(tmpdir)
    r = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "redact_all.py"),
         str(src), "--output", str(out)],
        capture_output=True, text=True, cwd=str(REPO), env=env, check=False,
    )
    assert out.exists(), f"未产出结果文件：{r.stdout}\n{r.stderr}"
    assert not residue.exists(), "启动清扫未回收历史残留目录"


# ---------------------------------------------------------------------------
# 7. doctor 能报出临时区风险
# ---------------------------------------------------------------------------

def test_doctor_reports_temp_area_group():
    """doctor 输出须含「临时区与生命周期」体检组。"""
    r = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "doctor.py")],
        capture_output=True, text=True, cwd=str(REPO), check=False,
    )
    assert "临时区与生命周期" in r.stdout, f"doctor 未报出临时区体检组：\n{r.stdout}"


def test_doctor_json_contains_temp_checks():
    """doctor --json 须含临时区相关检查项。"""
    r = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "doctor.py"), "--json"],
        capture_output=True, text=True, cwd=str(REPO), check=False,
    )
    data = json.loads(r.stdout)
    names = [c["name"] for c in data["checks"]]
    for expected in ("临时目录可写", "临时区加密", "历史残留临时目录"):
        assert expected in names, f"doctor 缺少检查项：{expected}"


def test_temp_area_report_shape():
    """temp_area_report 结构稳定（doctor 依赖）。"""
    rep = secure_tmp.temp_area_report()
    for key in ("temp_dir", "exists", "writable", "mode", "encrypted",
                "encrypted_note", "stale_count", "stale_dirs"):
        assert key in rep, f"temp_area_report 缺字段：{key}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
