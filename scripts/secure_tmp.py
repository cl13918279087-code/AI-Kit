#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# secure_tmp.py — 临时区与产物生命周期管控（Issue #90）
# ---------------------------------------------------------------------------
# 【问题】
#   脱敏链路把文档解包到系统临时目录再处理，此前只有 `finally: rmtree` 一道
#   防线。进程被 `kill -9` / OOM / 断电时 `finally` 不执行，
#   `/tmp/redact_docx_*/word/document.xml` 会带着**全部明文**留在磁盘上；
#   而工具下次启动也不清扫，终端共享、备份系统、EDR 采集都会把这些
#   "影子副本"带走。此外输出件与清单默认 0644，同机其他账户可读。
#
# 【本模块的职责】
#   1. **临时目录创建即管控**：`mkdtemp_secure()` 建 0700 目录并登记，
#      进程正常退出（atexit）、收到 SIGTERM/SIGINT（signal）时兜底清理；
#   2. **启动即清扫**：`cleanup_stale_temp_dirs()` 在每次启动时清理
#      「属主进程已死」或「超过 TTL」的历史残留目录；
#   3. **权限收口**：`secure_file()` / `secure_dir()` / `restrict_umask()`
#      让新产出的文件为 0600、目录为 0700；
#   4. **原件销毁**：`shred_file()` 供 `--shred-input` 显式调用（默认关闭）。
#
# 【设计取舍】
#   · 信号处理器**只在 CLI 入口安装**（`install_process_guards()`），
#     不在 import 期安装——避免库调用方（如 IDE 插件、测试）的进程信号语义
#     被本模块劫持。
#   · 属主 PID 存活检查：避免把**并发运行中**的其他进程的临时区误删。
#   · 清扫只认「本模块登记过前缀」��目录，绝不越界删用户自有目录。
# ---------------------------------------------------------------------------

from __future__ import annotations

import atexit
import contextlib
import errno
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 本工具会创建的临时目录前缀（清扫时只认这些前缀）
TMP_PREFIXES = (
    "redact_",        # redact_docx_ / redact_xlsx_ / redact_pptx_ / redact_iter_
    "ole_docx_",      # OLE 包递归脱敏
    "ole_zip_",       # OLE zip 解包
    "doc_convert_",   # .doc -> .docx 转换
    "ppt_convert_",   # .ppt -> .pptx 转换
)

#: 历史残留清理的默认存活期（小时）
DEFAULT_TTL_HOURS = 24

#: 目录内记录属主进程的文件名
_OWNER_FILE = ".secure_tmp_owner"

#: 公开常量——调用方在「把临时目录内容打包进交付产物」时必须排除本文件。
#:
#: 【为什么需要公开】`mkdtemp_secure()` 会在临时目录根部写一个
#: `.secure_tmp_owner` 标记文件（记录属主 PID 与创建时间，供启动清扫
#: 判定「属主是否还活着」）。若调用方直接对该目录 `rglob("*")` 打包，
#: 这个**内部实现细节会被打进交付产物**——.docx / .xlsx 里多出一个
#: 无意义的隐藏文件，且泄露了处理机的 PID 与时间戳。
#: 典型受害点：redact_word.py 的 `_repack_docx()` 与
#: `_redact_ole_docx_inplace()` / `_redact_ole_zip_inplace()`。
OWNER_FILE_NAME = _OWNER_FILE

#: 已登记（待兜底清理）的临时目录
_registry: List[str] = []

#: 进程兜底是否已安装
_guards_installed = False

#: 原始 umask（供 context manager 还原）
_ORIG_UMASK = os.umask(0o022)
os.umask(_ORIG_UMASK)


# ---------------------------------------------------------------------------
# 权限收口
# ---------------------------------------------------------------------------

def secure_file(path, mode: int = 0o600) -> bool:
    """把文件权限收敛到 0600（默认）。返回是否成功。"""
    try:
        p = Path(path)
        if not p.exists():
            return False
        os.chmod(p, mode)
        return True
    except OSError:
        return False


def secure_dir(path, mode: int = 0o700) -> bool:
    """把目录权限收敛到 0700（默认）。返回是否成功。"""
    try:
        p = Path(path)
        if not p.exists():
            return False
        os.chmod(p, mode)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def restrict_umask(mask: int = 0o077):
    """上下文管理器：期间新建的文件默认 0600、目录默认 0700。"""
    old = os.umask(mask)
    try:
        yield
    finally:
        os.umask(old)


def set_restrictive_umask(mask: int = 0o077) -> int:
    """设置进程级 umask，返回原值。CLI 入口调用一次即可。"""
    old = os.umask(mask)
    return old


# ---------------------------------------------------------------------------
# 临时目录：创建与登记
# ---------------------------------------------------------------------------

def _write_owner_marker(d: Path) -> None:
    """记录属主 PID 与创建时间（供启动清扫判定「是否还活着」）。"""
    try:
        (d / _OWNER_FILE).write_text(
            f"{os.getpid()}\n{time.time()}\n", encoding="utf-8")
    except OSError:
        pass


def _read_owner(d: Path) -> tuple:
    """读取属主信息，返回 (pid, create_ts)；无标记返回 (None, None)。"""
    try:
        raw = (d / _OWNER_FILE).read_text(encoding="utf-8").split("\n")
        pid = int(raw[0]) if raw and raw[0].strip().isdigit() else None
        ts = float(raw[1]) if len(raw) > 1 and raw[1].strip() else None
        return pid, ts
    except (OSError, ValueError):
        return None, None


def _pid_alive(pid: int) -> bool:
    """判断 PID 是否存活（用于避免误删并发进程的工作目录）。"""
    if pid is None or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except OSError as exc:
        return exc.errno == errno.EPERM
    return True


def mkdtemp_secure(prefix: str, base_dir: Optional[str] = None) -> Path:
    """创建 0700 权限的临时目录并登记（进程退出时兜底清理）。

    与 `tempfile.mkdtemp` 的差异：
      · 目录权限强制 0700（不继承 umask 的不确定结果）；
      · 写入属主标记，供下次启动的清扫判定「属主是否已死」；
      · 登记到进程级注册表，由 atexit / signal 兜底清理。
    """
    d = Path(tempfile.mkdtemp(prefix=prefix, dir=base_dir))
    secure_dir(d, 0o700)
    _write_owner_marker(d)
    _registry.append(str(d))
    return d


def unregister(path) -> None:
    """从注册表移除（调用方已自行清理时使用，避免重复删除）。"""
    try:
        _registry.remove(str(path))
    except ValueError:
        pass


def cleanup_registered() -> int:
    """清理本进程登记的全部临时目录，返回清理数量。"""
    cleaned = 0
    while _registry:
        d = _registry.pop()
        try:
            if Path(d).exists():
                shutil.rmtree(d, ignore_errors=False)
                cleaned += 1
        except OSError:
            try:
                shutil.rmtree(d, ignore_errors=True)
                cleaned += 1
            except OSError:
                pass
    return cleaned


# ---------------------------------------------------------------------------
# 进程兜底（atexit + signal）
# ---------------------------------------------------------------------------

def _handle_sigterm(signum, frame):  # noqa: ANN001 — signal 回调签名固定
    """SIGTERM 兜底：清理临时区后按原语义退出（退出码 143）。"""
    cleanup_registered()
    with contextlib.suppress(Exception):
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)


def _handle_sigint(signum, frame):  # noqa: ANN001 — signal 回调签名固定
    """SIGINT 兜底：清理临时区后抛出 KeyboardInterrupt。"""
    cleanup_registered()
    raise KeyboardInterrupt


def install_process_guards() -> None:
    """安装进程兜底：atexit + SIGTERM/SIGINT。

    只在 CLI 入口调用（不放在 import 期），以免劫持库调用方的信号语义。
    """
    global _guards_installed
    if _guards_installed:
        return
    _guards_installed = True
    atexit.register(cleanup_registered)
    for sig, handler in ((signal.SIGTERM, _handle_sigterm),
                         (signal.SIGINT, _handle_sigint)):
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):
            # 非主线程 / 平台不支持 → 静默降级（atexit 仍生效）
            pass


# ---------------------------------------------------------------------------
# 启动清扫：历史残留
# ---------------------------------------------------------------------------

def _candidate_dirs(roots: Optional[Sequence[str]] = None) -> List[Path]:
    """列出待检查的候选目录（只认本工具前缀）。"""
    base_roots = list(roots) if roots else [tempfile.gettempdir()]
    out: List[Path] = []
    seen = set()
    for r in base_roots:
        try:
            base = Path(r)
            if not base.is_dir():
                continue
            for child in base.iterdir():
                if not child.is_dir():
                    continue
                if not child.name.startswith(TMP_PREFIXES):
                    continue
                key = str(child)
                if key in seen:
                    continue
                seen.add(key)
                out.append(child)
        except OSError:
            continue
    return out


def cleanup_stale_temp_dirs(ttl_hours: float = DEFAULT_TTL_HOURS,
                             roots: Optional[Sequence[str]] = None,
                             now: Optional[float] = None) -> List[str]:
    """清理历史残留临时目录，返回被清理的路径列表。

    判定规则（两条都覆盖）：
      1. **属主进程已死** —— 目录带属主标记且 PID 不存活 → 立即清理
        （对应 `kill -9` / OOM / 断电留下的残留；重启后即刻回收）；
      2. **超过 TTL** —— 目录修改时间早于 `ttl_hours` → 清理
        （兜底覆盖无属主标记的历史版本目录）。

    属主进程**仍存活**的目录一律跳过，避免误删并发任务的中间产物。
    """
    ts = now if now is not None else time.time()
    removed: List[str] = []
    for d in _candidate_dirs(roots):
        pid, _ = _read_owner(d)
        if pid is not None and _pid_alive(pid):
            continue
        try:
            age_hours = (ts - d.stat().st_mtime) / 3600.0
        except OSError:
            continue
        if pid is not None:
            # 属主已死 → 立即清理
            pass
        elif age_hours < ttl_hours:
            continue
        try:
            shutil.rmtree(d, ignore_errors=False)
            removed.append(str(d))
        except OSError:
            shutil.rmtree(d, ignore_errors=True)
            removed.append(str(d))
    return removed


def stale_temp_dirs(ttl_hours: float = DEFAULT_TTL_HOURS,
                    roots: Optional[Sequence[str]] = None,
                    now: Optional[float] = None) -> List[dict]:
    """列出（不删除）当前仍存在的历史残留目录，供 doctor 报风险。"""
    ts = now if now is not None else time.time()
    out: List[dict] = []
    for d in _candidate_dirs(roots):
        pid, _ = _read_owner(d)
        alive = bool(pid) and _pid_alive(pid)
        try:
            age_hours = (ts - d.stat().st_mtime) / 3600.0
        except OSError:
            continue
        if alive:
            continue
        if pid is None and age_hours < ttl_hours:
            # 无属主标记且未过 TTL —— 属可疑残留但未到清理线
            state = "young"
        elif pid is None:
            state = "expired"
        else:
            state = "orphan"
        out.append({
            "path": str(d),
            "age_hours": round(age_hours, 2),
            "state": state,
            "owner_pid": pid,
        })
    return out


# ---------------------------------------------------------------------------
# 原件销毁
# ---------------------------------------------------------------------------

def shred_file(path, passes: int = 1) -> bool:
    """覆写后删除文件（`--shred-input` 用）。

    覆写内容为随机字节（同一文件内不重复使用同一随机块，
    避免「优化型覆写」被识别），最后 `unlink`。
    仅在**显式请求**时调用——误删原件不可逆。
    """
    p = Path(path)
    try:
        if not p.is_file():
            return False
        size = p.stat().st_size
        with open(p, "r+b") as f:
            for _ in range(max(1, passes)):
                f.seek(0)
                remaining = size
                while remaining > 0:
                    chunk = os.urandom(min(1024 * 1024, remaining))
                    f.write(chunk)
                    remaining -= len(chunk)
                f.flush()
                os.fsync(f.fileno())
        p.unlink()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 临时区风险体检（doctor 用）
# ---------------------------------------------------------------------------

def _mount_table() -> List[tuple]:
    """返回 [(mount_point, fs_type, options)]；无法读取时返回空表。"""
    table: List[tuple] = []
    try:
        with open("/proc/mounts", "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 4:
                    table.append((parts[1], parts[2], parts[3]))
    except OSError:
        pass
    return table


def _darwin_mount_point(path: Path) -> Optional[str]:
    """macOS：解析目标路径所在的挂载点（`mount` 输出）。"""
    try:
        target = str(path.resolve())
        out = subprocess.run(["mount"], capture_output=True, timeout=15,
                             check=False).stdout.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 — 平台差异不应中断体检
        return None
    best = None
    for line in out.splitlines():
        if " on " not in line:
            continue
        try:
            left, right = line.split(" on ", 1)
            mp = right.split(" (", 1)[0].strip()
        except ValueError:
            continue
        if target == mp or target.startswith(mp.rstrip("/") + "/"):
            if best is None or len(mp) > len(best):
                best = mp
    return best


def _darwin_filevault(mp: str) -> Optional[bool]:
    """macOS：查 FileVault 是否开启；无法判定返回 None。"""
    try:
        out = subprocess.run(["diskutil", "info", "-plist", mp],
                             capture_output=True, timeout=20, check=False).stdout
        if not out:
            return None
        import plistlib
        info = plistlib.loads(out)
        # 不同 macOS 版本的字段名不一致，逐一兜底
        for key in ("FileVaultOn", "FileVault", "APFSVolumeEncrypted",
                    "Encrypted"):
            if key in info:
                return bool(info[key])
    except Exception:  # noqa: BLE001
        return None
    return None


def _is_encrypted_mount(path: Path) -> tuple:
    """判定路径所在挂载点是否加密卷，返回 (是否加密, 说明)。

    判定依据（best-effort，无法判定时返回 False + 说明，由 doctor 提示人工确认）：
      · Linux：/proc/mounts 中该挂载点 options 含 crypt / luks / aes；
      · macOS：解析挂载点后查 `diskutil info` 的 FileVaultOn 字段。
    """
    if sys.platform == "darwin":
        mp = _darwin_mount_point(path)
        if not mp:
            return False, "无法定位临时区所在挂载点，请人工确认是否加密卷"
        fv = _darwin_filevault(mp)
        if fv is True:
            return True, f"挂载点 {mp} 已启用 FileVault（磁盘加密）"
        if fv is False:
            return False, f"挂载点 {mp} **未**启用 FileVault（磁盘未加密）"
        return False, f"挂载点 {mp} 的 FileVault 状态无法自动判定，请人工确认"

    table = _mount_table()
    if not table:
        return False, "无法自动判定（当前平台无 /proc/mounts），请人工确认是否加密卷"
    target = str(path.resolve())
    best = None
    for mp, fstype, opts in table:
        mp = mp.replace("\\040", " ")
        if target == mp or target.startswith(mp.rstrip("/") + "/"):
            if best is None or len(mp) > len(best[0]):
                best = (mp, fstype, opts)
    if best is None:
        return False, f"未在挂载表中定位到 {target}，请人工确认是否加密卷"
    mp, fstype, opts = best
    low = opts.lower()
    if any(k in low for k in ("crypt", "luks", "aes", "ecryptfs", "fuseblk_enc")):
        return True, f"挂载点 {mp}（{fstype}）为加密卷"
    if fstype in ("tmpfs", "ramfs"):
        return False, f"挂载点 {mp} 为内存文件系统（{fstype}），重启即失，但不受磁盘加密保护"
    return False, f"挂载点 {mp}（{fstype}）未检出加密标记，请人工确认"


def temp_area_report(ttl_hours: float = DEFAULT_TTL_HOURS) -> dict:
    """临时区体检报告（doctor / 部署自检用）。"""
    tmp = Path(tempfile.gettempdir())
    report = {
        "temp_dir": str(tmp),
        "exists": tmp.is_dir(),
        "writable": os.access(tmp, os.W_OK),
        "mode": None,
        "encrypted": False,
        "encrypted_note": "",
        "stale_dirs": [],
        "stale_count": 0,
    }
    try:
        report["mode"] = oct(tmp.stat().st_mode & 0o777)
    except OSError:
        pass
    encrypted, note = _is_encrypted_mount(tmp)
    report["encrypted"] = encrypted
    report["encrypted_note"] = note
    try:
        stale = stale_temp_dirs(ttl_hours=ttl_hours)
        report["stale_dirs"] = stale
        report["stale_count"] = len(stale)
    except Exception:  # noqa: BLE001 — 体检不得因异常中断
        pass
    return report


if __name__ == "__main__":  # 手工自检入口
    import json as _json
    print(_json.dumps(temp_area_report(), ensure_ascii=False, indent=2))
