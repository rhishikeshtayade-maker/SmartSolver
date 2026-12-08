"""Cross-process single-instance locking with strict OS process-identity verification.

Protects each SmartSolver configuration path against concurrent duplicate instances
while safely classifying dead PIDs, PID reuse by unrelated processes (such as Windows
`svchost.exe`), and corrupted metadata as stale locks without touching unrelated processes.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
from typing import Any


APP_LOCK_MARKER = "ccbp_smartsolver"
# Lock a 1-byte virtual range past metadata EOF on Windows so concurrent readers can
# safely inspect diagnostic lock metadata without hitting byte-0 sharing violations.
_WIN_LOCK_OFFSET = 0x40000000


class InstanceAlreadyRunningError(RuntimeError):
    """Raised when an active SmartSolver process already holds the target config lock."""


@dataclass(frozen=True)
class ProcessIdentity:
    """Verified OS-level identity of a running or absent PID."""

    pid: int
    process_name: str = ""
    executable_path: str = ""
    creation_time: int = 0
    running: bool = False
    access_denied: bool = False


def _normalize_exe_path(raw: str) -> str:
    txt = (raw or "").strip()
    if not txt:
        return ""
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(txt)))
    except Exception:
        return txt.lower()


def _lookup_toolhelp_process_name(pid: int) -> str:
    """Best-effort Windows process name lookup via Toolhelp32 (works even when OpenProcess gets Access Denied)."""
    if os.name != "nt" or pid <= 0:
        return ""

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return ""
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return ""
        while True:
            if int(entry.th32ProcessID) == int(pid):
                return str(entry.szExeFile or "").strip().lower()
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
    except Exception:
        return ""
    finally:
        kernel32.CloseHandle(snap)
    return ""


def inspect_process_identity(pid: int) -> ProcessIdentity:
    """Inspect OS-level identity (`pid`, `process_name`, `executable_path`, `creation_time`)."""
    if pid <= 0:
        return ProcessIdentity(pid=int(pid), running=False)

    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            err = int(kernel32.GetLastError())
            if err == ERROR_ACCESS_DENIED:
                name = _lookup_toolhelp_process_name(int(pid))
                return ProcessIdentity(
                    pid=int(pid),
                    process_name=name,
                    executable_path="",
                    creation_time=0,
                    running=True,
                    access_denied=True,
                )
            return ProcessIdentity(pid=int(pid), running=False)

        try:
            exit_code = ctypes.c_ulong(0)
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and int(exit_code.value) != STILL_ACTIVE:
                return ProcessIdentity(pid=int(pid), running=False)

            ft_create = ctypes.c_uint64(0)
            ft_exit = ctypes.c_uint64(0)
            ft_kernel = ctypes.c_uint64(0)
            ft_user = ctypes.c_uint64(0)
            ctime = 0
            if kernel32.GetProcessTimes(
                handle,
                ctypes.byref(ft_create),
                ctypes.byref(ft_exit),
                ctypes.byref(ft_kernel),
                ctypes.byref(ft_user),
            ):
                ctime = int(ft_create.value)

            buf = ctypes.create_unicode_buffer(1024)
            sz = ctypes.c_ulong(len(buf))
            exe_path = ""
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(sz)):
                exe_path = _normalize_exe_path(buf.value)
            proc_name = Path(exe_path).name.lower() if exe_path else _lookup_toolhelp_process_name(int(pid))
            return ProcessIdentity(
                pid=int(pid),
                process_name=proc_name,
                executable_path=exe_path,
                creation_time=ctime,
                running=True,
                access_denied=False,
            )
        finally:
            kernel32.CloseHandle(handle)

    # POSIX inspection
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return ProcessIdentity(pid=int(pid), running=False)
    except PermissionError:
        return ProcessIdentity(pid=int(pid), running=True, access_denied=True)
    except OSError:
        return ProcessIdentity(pid=int(pid), running=False)

    exe_path = ""
    proc_name = ""
    ctime = 0
    try:
        exe_link = Path(f"/proc/{int(pid)}/exe")
        if exe_link.exists():
            exe_path = _normalize_exe_path(os.path.realpath(str(exe_link)))
            proc_name = Path(exe_path).name.lower()
    except OSError:
        pass
    try:
        stat_text = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="ignore")
        rparen = stat_text.rfind(")")
        if rparen != -1:
            fields = stat_text[rparen + 2 :].split()
            if len(fields) > 19:
                ctime = int(fields[19])
    except Exception:
        pass
    return ProcessIdentity(
        pid=int(pid),
        process_name=proc_name,
        executable_path=exe_path,
        creation_time=ctime,
        running=True,
        access_denied=False,
    )


def current_process_identity() -> ProcessIdentity:
    """Return verified identity of the current running process."""
    pid = os.getpid()
    ident = inspect_process_identity(pid)
    exe_path = ident.executable_path or _normalize_exe_path(sys.executable)
    proc_name = ident.process_name or (Path(exe_path).name.lower() if exe_path else "")
    return ProcessIdentity(
        pid=pid,
        process_name=proc_name,
        executable_path=exe_path,
        creation_time=ident.creation_time,
        running=True,
        access_denied=False,
    )


def is_pid_running(pid: int) -> bool:
    """Return True if `pid` corresponds to a live OS process (Windows + POSIX)."""
    return inspect_process_identity(pid).running


def is_matching_smartsolver_owner(meta: dict[str, Any], proc: ProcessIdentity) -> tuple[bool, str]:
    """Verify strictly whether `proc` is the exact SmartSolver instance recorded in `meta`.

    Rejects dead PIDs, protected/unrelated system processes (e.g. `svchost.exe`), reused PIDs
    with a mismatched creation timestamp, mismatched executable/process names, or foreign apps.
    """
    if not isinstance(meta, dict) or meta.get("released"):
        return False, "released_or_empty"

    try:
        meta_pid = int(meta.get("pid") or 0)
    except (TypeError, ValueError):
        return False, "invalid_pid_metadata"

    if meta_pid <= 0 or meta_pid != int(proc.pid):
        return False, "pid_mismatch"

    if not proc.running:
        return False, "process_not_running"

    if proc.access_denied:
        detail = f" ({proc.process_name})" if proc.process_name else ""
        return False, f"unrelated_protected_process{detail}"

    marker = str(meta.get("app_marker") or "").strip()
    if marker != APP_LOCK_MARKER:
        return False, "missing_or_foreign_app_marker"

    try:
        meta_ctime = int(meta.get("creation_time") or 0)
    except (TypeError, ValueError):
        return False, "invalid_creation_time"
    if meta_ctime <= 0:
        return False, "missing_creation_time"
    if proc.creation_time <= 0 or meta_ctime != int(proc.creation_time):
        return False, "pid_reused_creation_time_mismatch"

    meta_name = str(meta.get("process_name") or "").strip().lower()
    if not meta_name or not proc.process_name or meta_name != proc.process_name:
        return False, "process_name_mismatch"

    meta_exe = _normalize_exe_path(str(meta.get("executable_path") or ""))
    proc_exe = _normalize_exe_path(proc.executable_path)
    if meta_exe and proc_exe and meta_exe != proc_exe:
        return False, "executable_path_mismatch"

    return True, "verified_smartsolver_owner"


def lock_path_for_config(config_file: Path) -> Path:
    """Derive a deterministic lock file path bound to the target config file."""
    resolved = config_file.resolve()
    digest = hashlib.sha256(str(resolved).lower().encode("utf-8")).hexdigest()[:10]
    return resolved.parent / f".smartsolver.{digest}.instance.lock"


class SingleInstanceLock:
    """OS-backed exclusive lock protecting a SmartSolver configuration/session directory."""

    def __init__(self, config_file: Path) -> None:
        self.config_file = config_file
        self.lock_path = lock_path_for_config(config_file)
        self._fd: int | None = None
        self._nonce: str = ""
        self.stale_recovered: bool = False
        self.recovered_stale_pid: int | None = None
        self.recovery_reason: str = ""
        self.owner_pid: int = os.getpid()

    def _lock_fd(self, fd: int) -> bool:
        if os.name == "nt":
            import msvcrt

            try:
                os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                return False
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock_fd(self, fd: int) -> None:
        if os.name == "nt":
            import msvcrt

            try:
                os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            return
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass

    @staticmethod
    def _parse_metadata_text(raw_text: str) -> dict[str, Any]:
        cleaned = (raw_text or "").strip()
        if not cleaned:
            return {}
        try:
            data = json.loads(cleaned)
            if isinstance(data, dict):
                return data
            return {"corrupted": True}
        except Exception:
            return {"corrupted": True}

    def _read_metadata_from_path(self) -> dict[str, Any]:
        if not self.lock_path.exists():
            return {}
        try:
            return self._parse_metadata_text(self.lock_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return {"corrupted": True}

    @classmethod
    def _read_metadata_from_fd(cls, fd: int) -> dict[str, Any]:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            chunks: list[bytes] = []
            total = 0
            while total < 65536:
                part = os.read(fd, 8192)
                if not part:
                    break
                chunks.append(part)
                total += len(part)
            return cls._parse_metadata_text(b"".join(chunks).decode("utf-8", errors="replace"))
        except Exception:
            return {"corrupted": True}

    @staticmethod
    def _write_fd_payload(fd: int, payload: dict[str, Any]) -> None:
        data_bytes = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, data_bytes)
        os.fsync(fd)

    def acquire(self) -> None:
        """Acquire exclusive OS lock, replacing only verified stale locks safely."""
        if self._fd is not None:
            return

        self.stale_recovered = False
        self.recovered_stale_pid = None
        self.recovery_reason = ""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)

        flags = os.O_CREAT | os.O_RDWR
        fd = os.open(str(self.lock_path), flags, 0o600)
        try:
            if not self._lock_fd(fd):
                os.close(fd)
                existing_meta = self._read_metadata_from_path()
                existing_pid = 0
                if existing_meta and not existing_meta.get("corrupted") and not existing_meta.get("released"):
                    try:
                        existing_pid = int(existing_meta.get("pid") or 0)
                    except (TypeError, ValueError):
                        existing_pid = 0
                pid_info = f" (PID {existing_pid})" if existing_pid > 0 else ""
                raise InstanceAlreadyRunningError(
                    f"Another CCBP SmartSolver instance{pid_info} is already running using configuration "
                    f"'{self.config_file}'. Close the active window or launch from a separate installation / --config-file."
                )

            # Exclusive OS lock acquired cleanly. Inspect existing bytes on the exact locked fd.
            existing = self._read_metadata_from_fd(fd)
            if existing:
                if existing.get("released"):
                    self.stale_recovered = True
                    self.recovery_reason = "prior_released_file"
                elif existing.get("corrupted"):
                    self.stale_recovered = True
                    self.recovery_reason = "corrupted_metadata"
                else:
                    try:
                        existing_pid = int(existing.get("pid") or 0)
                    except (TypeError, ValueError):
                        existing_pid = 0

                    if existing_pid > 0 and existing_pid != os.getpid():
                        proc = inspect_process_identity(existing_pid)
                        same_owner, reason = is_matching_smartsolver_owner(existing, proc)
                        if same_owner:
                            self._unlock_fd(fd)
                            os.close(fd)
                            raise InstanceAlreadyRunningError(
                                f"Another CCBP SmartSolver instance (PID {existing_pid}) already owns '{self.config_file}'."
                            )
                        self.stale_recovered = True
                        self.recovered_stale_pid = existing_pid
                        self.recovery_reason = reason
                    elif existing_pid <= 0:
                        self.stale_recovered = True
                        self.recovery_reason = "invalid_pid_metadata"

            self_proc = current_process_identity()
            nonce = secrets.token_hex(12)
            payload = {
                "pid": self_proc.pid,
                "creation_time": self_proc.creation_time,
                "process_name": self_proc.process_name,
                "executable_path": self_proc.executable_path,
                "app_marker": APP_LOCK_MARKER,
                "nonce": nonce,
                "config_file": str(self.config_file.resolve()),
                "started_at": datetime.now(timezone.utc).isoformat(),
            }
            self._write_fd_payload(fd, payload)
            self._nonce = nonce
            self._fd = fd
        except Exception:
            if self._fd is None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise

    def release(self) -> None:
        """Release the OS exclusive lock and clean up only our own lock file safely."""
        if self._fd is None:
            return
        fd = self._fd
        nonce = self._nonce
        self._fd = None
        self._nonce = ""
        try:
            if nonce:
                try:
                    self._write_fd_payload(fd, {"released": True, "nonce": nonce})
                except OSError:
                    pass
            self._unlock_fd(fd)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            cur = self._read_metadata_from_path()
            if not cur or (cur.get("released") and cur.get("nonce") == nonce):
                self.lock_path.unlink(missing_ok=True)
        except OSError:
            pass

    def __enter__(self) -> SingleInstanceLock:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
