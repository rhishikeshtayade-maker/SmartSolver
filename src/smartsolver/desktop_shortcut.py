"""Reliable Windows Desktop shortcut resolution, creation, repair, and removal.

Uses Windows Known Folder API (`SHGetKnownFolderPath` for `FOLDERID_Desktop`)
with Registry and `Path.home()` fallbacks so normal Desktop, OneDrive-redirected
Desktop, Unicode usernames, and paths with spaces all resolve cleanly.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SHORTCUT_FILENAME = "CCBP SmartSolver.lnk"
_FOLDERID_DESKTOP_BYTES = (
    # {B4BFCC3A-DB2C-424C-B029-7FE99A87C641} in little-endian UUID byte order
    b"\x3a\xcc\xbf\xb4\x2c\xdb\x4c\x42\xb0\x29\x7f\xe9\x9a\x87\xc6\x41"
)


def _sh_get_known_folder_desktop() -> Path | None:
    """Resolve `FOLDERID_Desktop` via `shell32.SHGetKnownFolderPath`."""
    if sys.platform != "win32":
        return None
    try:
        guid_buf = (ctypes.c_ubyte * 16).from_buffer_copy(_FOLDERID_DESKTOP_BYTES)
        p_path = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid_buf), 0, None, ctypes.byref(p_path))
        try:
            if hr == 0 and p_path.value:
                return Path(p_path.value)
        finally:
            if p_path:
                ole32.CoTaskMemFree(p_path)
    except Exception:
        return None
    return None


def _registry_user_desktop() -> Path | None:
    """Fallback to `HKCU\\...\\User Shell Folders\\Desktop` if Known Folder API fails."""
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            raw_val, _ = winreg.QueryValueEx(key, "Desktop")
        if raw_val:
            expanded = os.path.expandvars(str(raw_val))
            return Path(expanded)
    except Exception:
        return None
    return None


def resolve_windows_desktop_dir(desktop_dir: Path | None = None) -> Path:
    """Return the actual user Desktop directory (supporting OneDrive and Unicode)."""
    if desktop_dir is not None:
        return Path(desktop_dir)
    env_override = (os.environ.get("SMARTSOLVER_SHORTCUT_DIR") or "").strip()
    if env_override:
        return Path(env_override)

    known = _sh_get_known_folder_desktop()
    if known is not None:
        return known

    reg = _registry_user_desktop()
    if reg is not None:
        return reg

    onedrive_desk = Path.home() / "OneDrive" / "Desktop"
    if onedrive_desk.is_dir():
        return onedrive_desk
    return Path.home() / "Desktop"


def resolve_install_dir(install_dir: Path | None = None) -> Path:
    """Dynamically resolve the SmartSolver installation directory (never hardcoded)."""
    if install_dir is not None:
        return Path(install_dir).resolve()
    return Path(__file__).resolve().parents[2]


def _remove_duplicate_shortcuts(desk: Path) -> None:
    if not desk.is_dir():
        return
    for item in desk.glob("*SmartSolver*.lnk"):
        if item.name != SHORTCUT_FILENAME:
            try:
                item.unlink()
            except OSError:
                pass


def repair_desktop_shortcut(
    *,
    install_dir: Path | None = None,
    desktop_dir: Path | None = None,
) -> tuple[bool, str]:
    """Create or repair `CCBP SmartSolver.lnk` without raising on permission errors."""
    root = resolve_install_dir(install_dir)
    launcher = root / "Launch SmartSolver.bat"
    if not launcher.is_file():
        alt = root / "Launch SmartSolver Student.bat"
        if alt.is_file():
            launcher = alt
        else:
            return False, f"Launcher not found in {root}: expected Launch SmartSolver.bat."

    desk = resolve_windows_desktop_dir(desktop_dir)
    if not desk.exists():
        try:
            desk.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return (
                False,
                f"Cannot access Desktop folder ({desk}): {exc}. "
                f"Manual steps: Right-click \"{launcher}\" -> Send to -> Desktop (create shortcut).",
            )

    _remove_duplicate_shortcuts(desk)

    lnk_path = desk / SHORTCUT_FILENAME
    icon_path = root / "assets" / "smartsolver.ico"

    if sys.platform != "win32":
        return False, "Windows .lnk shortcuts are only supported on Windows."

    env = os.environ.copy()
    env["SMARTSOLVER_LNK_PATH"] = str(lnk_path)
    env["SMARTSOLVER_TARGET_BAT"] = str(launcher)
    env["SMARTSOLVER_PKG_DIR"] = str(root)
    env["SMARTSOLVER_ICON_PATH"] = str(icon_path) if icon_path.is_file() else ""

    ps_script = (
        "$ErrorActionPreference='Stop'; "
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "$ws=New-Object -ComObject WScript.Shell; "
        "$s=$ws.CreateShortcut($env:SMARTSOLVER_LNK_PATH); "
        "$s.TargetPath=$env:SMARTSOLVER_TARGET_BAT; "
        "$s.WorkingDirectory=$env:SMARTSOLVER_PKG_DIR; "
        "$s.WindowStyle=7; "
        "$s.Description='CCBP SmartSolver Desktop Assistant'; "
        "if ($env:SMARTSOLVER_ICON_PATH -and (Test-Path -LiteralPath $env:SMARTSOLVER_ICON_PATH)) { "
        "$s.IconLocation=$env:SMARTSOLVER_ICON_PATH }; "
        "$s.Save(); "
        "if (-not (Test-Path -LiteralPath $env:SMARTSOLVER_LNK_PATH)) { throw 'Shortcut file was not created.' }"
    )

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_lnk = Path(tmp_dir) / SHORTCUT_FILENAME
            env["SMARTSOLVER_LNK_PATH"] = str(tmp_lnk)
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                creationflags=creationflags,
            )
            if proc.returncode == 0 and tmp_lnk.is_file():
                if lnk_path.exists():
                    lnk_path.unlink()
                shutil.move(str(tmp_lnk), str(lnk_path))
    except PermissionError as exc:
        return (
            False,
            f"Windows blocked writing to Desktop ({desk}): {exc}. Check Controlled Folder Access / OneDrive permissions, "
            f"or right-click \"{launcher}\" -> Send to -> Desktop (create shortcut).",
        )
    except Exception as exc:
        return (
            False,
            f"Shortcut repair failed ({exc}). Manual steps: Right-click \"{launcher}\" -> Send to -> Desktop.",
        )

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        if "unauthorized" in detail.lower() or "access is denied" in detail.lower():
            return (
                False,
                f"Windows blocked writing to Desktop ({desk}). Check Controlled Folder Access / OneDrive permissions, "
                f"or right-click \"{launcher}\" -> Send to -> Desktop (create shortcut).",
            )
        return (
            False,
            f"Could not create Desktop shortcut ({detail or 'PowerShell error'}). "
            f"Manual steps: Right-click \"{launcher}\" -> Send to -> Desktop (create shortcut).",
        )

    return True, f"Desktop shortcut ready: {lnk_path}"


def remove_desktop_shortcut(*, desktop_dir: Path | None = None) -> tuple[bool, int, str]:
    """Remove all `*SmartSolver*.lnk` shortcuts from the resolved Desktop folder."""
    desk = resolve_windows_desktop_dir(desktop_dir)
    if not desk.is_dir():
        return True, 0, "No SmartSolver Desktop shortcut found."

    removed = 0
    errors: list[str] = []
    for item in sorted(desk.glob("*SmartSolver*.lnk")):
        try:
            item.unlink()
            removed += 1
        except OSError as exc:
            errors.append(f"{item}: {exc}")

    if errors:
        return False, removed, "Could not remove shortcut: " + "; ".join(errors)
    if removed == 0:
        return True, 0, "No SmartSolver Desktop shortcut found."
    return True, removed, f"Removed {removed} SmartSolver Desktop shortcut(s) from {desk}."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage CCBP SmartSolver Desktop shortcut.")
    parser.add_argument("action", choices=["repair", "remove", "print-desktop"])
    parser.add_argument("--install-dir", default="")
    parser.add_argument("--desktop-dir", default="")
    args = parser.parse_args(argv)

    inst = Path(args.install_dir) if args.install_dir else None
    desk = Path(args.desktop_dir) if args.desktop_dir else None

    if args.action == "print-desktop":
        print(str(resolve_windows_desktop_dir(desk)))
        return 0
    if args.action == "repair":
        ok, msg = repair_desktop_shortcut(install_dir=inst, desktop_dir=desk)
        print(msg)
        return 0 if ok else 1
    ok, _cnt, msg = remove_desktop_shortcut(desktop_dir=desk)
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
