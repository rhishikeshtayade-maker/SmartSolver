"""Assemble and verify the open-source Windows release package.

Outputs `dist/SmartSolver-OpenSource-Windows` and
`dist/SmartSolver-OpenSource-Windows.zip` without modifying
`dist/SmartSolver-Demo.zip`, `dist/SmartSolver-Student.zip`, or
`dist/SmartSolver-Student-Client.zip`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.build_student_client_package import CLIENT_FORBIDDEN_TOKENS
from scripts.build_student_package import (
    ALLOWED_STUDENT_ROOT_FILES,
    ALLOWED_STUDENT_SUBDIRS,
    FORBIDDEN_EXTENSIONS,
    SECRET_REGEXES,
    STUDENT_REQUIREMENTS_TXT,
)

OPENSOURCE_EXTRA_ROOT_FILES = (
    "LICENSE",
    "NOTICE",
    ".env.example",
    "STUDENT_INSTALLATION_GUIDE.md",
)

INSTALL_OPENSOURCE_BAT = r"""@echo off
setlocal EnableExtensions

set "PKG_DIR=%~dp0"
if "%PKG_DIR:~-1%"=="\" set "PKG_DIR=%PKG_DIR:~0,-1%"
set "LOG_DIR=%LOCALAPPDATA%\SmartSolver\logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"
set "LOG_FILE=%LOG_DIR%\student-client.log"

echo [%DATE% %TIME%] Starting CCBP SmartSolver open-source installation...>> "%LOG_FILE%"
echo ============================================================
echo   CCBP SmartSolver - Windows Installer
echo ============================================================
echo.

set "SYS_PY="
if exist "%PKG_DIR%\.venv\Scripts\python.exe" (
    set "SYS_PY=%PKG_DIR%\.venv\Scripts\python.exe"
    goto :have_venv
)

for /f "delims=" %%P in ('where python 2^>nul') do (
    set "SYS_PY=%%P"
    goto :check_py_ver
)

echo [ERROR] Python 3.12 or 3.13 ^(x64^) was not found on PATH.
echo Download Python from https://www.python.org/downloads/windows/
echo Check "Add python.exe to PATH" during setup, then re-run this installer.
echo [ERROR] Python not found on PATH.>> "%LOG_FILE%"
if not "%SMARTSOLVER_NO_PAUSE%"=="1" pause
exit /b 1

:check_py_ver
"%SYS_PY%" -c "import sys; raise SystemExit(0 if (sys.version_info >= (3, 12) and sys.version_info < (3, 14)) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.12 or 3.13 ^(64-bit^) is required.
    "%SYS_PY%" --version
    echo [ERROR] Unsupported Python version.>> "%LOG_FILE%"
    if not "%SMARTSOLVER_NO_PAUSE%"=="1" pause
    exit /b 1
)

echo [1/4] Creating isolated virtual environment (.venv)...
"%SYS_PY%" -m venv "%PKG_DIR%\.venv"
if errorlevel 1 (
    echo [ERROR] Failed to create .venv.
    echo [ERROR] venv creation failed.>> "%LOG_FILE%"
    if not "%SMARTSOLVER_NO_PAUSE%"=="1" pause
    exit /b 1
)

:have_venv
set "VENV_PY=%PKG_DIR%\.venv\Scripts\python.exe"
set "VENV_PYW=%PKG_DIR%\.venv\Scripts\pythonw.exe"

if "%SMARTSOLVER_SKIP_PIP%"=="1" (
    echo [2/4] Skipping pip install ^(SMARTSOLVER_SKIP_PIP=1^)...
    goto :after_deps
)

echo [2/4] Installing runtime dependencies...
"%VENV_PY%" -m pip install --upgrade pip --quiet >> "%LOG_FILE%" 2>&1
"%VENV_PY%" -m pip install -r "%PKG_DIR%\requirements.txt" >> "%LOG_FILE%" 2>&1
if errorlevel 1 (
    echo [ERROR] Failed to install dependencies. See "%LOG_FILE%".
    if not "%SMARTSOLVER_NO_PAUSE%"=="1" pause
    exit /b 1
)

echo [3/4] Checking Playwright Chromium browser...
"%VENV_PY%" -c "from pathlib import Path; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); exe=p.chromium.executable_path; p.stop(); raise SystemExit(0 if Path(exe).exists() else 1)" >nul 2>&1
if errorlevel 1 (
    echo       Downloading Playwright Chromium browser...
    "%VENV_PY%" -m playwright install chromium >> "%LOG_FILE%" 2>&1
    if errorlevel 1 (
        echo [WARNING] Playwright Chromium install failed. Live browser mode requires Chromium.
        echo [WARNING] playwright install chromium failed.>> "%LOG_FILE%"
    )
)

:after_deps
echo [4/4] Creating Desktop shortcut...
call "%PKG_DIR%\Repair SmartSolver Desktop Shortcut.bat"
if errorlevel 1 (
    echo [WARNING] Desktop shortcut creation failed; you can run "Launch SmartSolver.bat" directly.
)

echo.
echo ============================================================
echo   Installation complete!
echo   Launch from Desktop: "CCBP SmartSolver"
echo   Or double-click:     "Launch SmartSolver.bat"
echo   Crash logs:          "%LOG_FILE%"
echo ============================================================
echo [%DATE% %TIME%] Installation completed successfully.>> "%LOG_FILE%"
if not "%SMARTSOLVER_NO_PAUSE%"=="1" pause
exit /b 0
"""

LAUNCH_OPENSOURCE_BAT = r"""@echo off
setlocal EnableExtensions

set "PKG_DIR=%~dp0"
if "%PKG_DIR:~-1%"=="\" set "PKG_DIR=%PKG_DIR:~0,-1%"
set "LOG_DIR=%LOCALAPPDATA%\SmartSolver\logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"
set "LOG_FILE=%LOG_DIR%\student-client.log"

set "VENV_PY=%PKG_DIR%\.venv\Scripts\python.exe"
set "VENV_PYW=%PKG_DIR%\.venv\Scripts\pythonw.exe"

if not exist "%VENV_PY%" (
    echo [INFO] First-time setup required. Running Install SmartSolver.bat...
    call "%PKG_DIR%\Install SmartSolver.bat"
    if errorlevel 1 exit /b 1
)

if not exist "%VENV_PYW%" set "VENV_PYW=%VENV_PY%"

set "PYTHONPATH=%PKG_DIR%\src"
set "QT_ENABLE_HIGHDPI_SCALING=1"

echo [%DATE% %TIME%] Launching CCBP SmartSolver...>> "%LOG_FILE%"
start "" /D "%PKG_DIR%" "%VENV_PYW%" -m smartsolver.student_app --live --config-file "%PKG_DIR%\user_config.json"
exit /b 0
"""

REPAIR_OPENSOURCE_SHORTCUT_BAT = r"""@echo off
setlocal EnableExtensions

set "PKG_DIR=%~dp0"
if "%PKG_DIR:~-1%"=="\" set "PKG_DIR=%PKG_DIR:~0,-1%"
set "TARGET_BAT=%PKG_DIR%\Launch SmartSolver.bat"
set "ICON_PATH=%PKG_DIR%\assets\smartsolver.ico"

if not exist "%TARGET_BAT%" (
    echo [ERROR] Launcher not found: "%TARGET_BAT%"
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $ws=New-Object -ComObject WScript.Shell; $desk=[Environment]::GetFolderPath('Desktop'); if (-not $desk) { $desk=(Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders').Desktop }; $desk=[Environment]::ExpandEnvironmentVariables($desk); Get-ChildItem -Path $desk -Filter '*SmartSolver*.lnk' -ErrorAction SilentlyContinue | Where-Object { $_.Name -ne 'CCBP SmartSolver.lnk' } | Remove-Item -Force -ErrorAction SilentlyContinue; $lnkPath=Join-Path $desk 'CCBP SmartSolver.lnk'; $s=$ws.CreateShortcut($lnkPath); $s.TargetPath=$env:TARGET_BAT; $s.WorkingDirectory=$env:PKG_DIR; $s.WindowStyle=7; $s.Description='CCBP SmartSolver Desktop Client'; if (Test-Path -LiteralPath $env:ICON_PATH) { $s.IconLocation=$env:ICON_PATH }; $s.Save(); Write-Output ('Desktop shortcut ready: ' + $lnkPath)"

if errorlevel 1 (
    echo [WARNING] Could not create/repair Desktop shortcut automatically.
    echo Manual steps: Right-click "Launch SmartSolver.bat" -^> Send to -^> Desktop
    exit /b 1
)
exit /b 0
"""

REMOVE_OPENSOURCE_SHORTCUT_BAT = r"""@echo off
setlocal EnableExtensions

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $desk=[Environment]::GetFolderPath('Desktop'); if (-not $desk) { $desk=(Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders').Desktop }; $desk=[Environment]::ExpandEnvironmentVariables($desk); $removed=0; Get-ChildItem -Path $desk -Filter '*SmartSolver*.lnk' -ErrorAction SilentlyContinue | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force; Write-Output ('Removed shortcut: ' + $_.FullName); $removed++ }; if ($removed -eq 0) { Write-Output 'No SmartSolver Desktop shortcut found.' }"
exit /b 0
"""

UNINSTALL_OPENSOURCE_BAT = r"""@echo off
setlocal EnableExtensions

set "PKG_DIR=%~dp0"
if "%PKG_DIR:~-1%"=="\" set "PKG_DIR=%PKG_DIR:~0,-1%"
set "LOG_DIR=%LOCALAPPDATA%\SmartSolver"

if not "%SMARTSOLVER_UNINSTALL_YES%"=="1" (
    set /p CONFIRM="Remove SmartSolver Desktop shortcut, .venv, and local logs? [y/N]: "
    if /I not "%CONFIRM%"=="y" (
        echo Uninstall cancelled.
        exit /b 0
    )
)

call "%PKG_DIR%\Remove SmartSolver Desktop Shortcut.bat"

if exist "%PKG_DIR%\.venv" (
    echo Removing "%PKG_DIR%\.venv"...
    rmdir /S /Q "%PKG_DIR%\.venv"
)

if exist "%LOG_DIR%\logs" (
    echo Removing "%LOG_DIR%\logs"...
    rmdir /S /Q "%LOG_DIR%\logs"
)

echo SmartSolver uninstall cleanup complete.
echo Note: Your personal user_config.json ^(if present^) was preserved.
exit /b 0
"""


def _copy_filtered_tree(src_root: Path, dst_root: Path) -> list[str]:
    copied: list[str] = []
    for path in sorted(src_root.rglob("*")):
        rel = path.relative_to(src_root)
        rel_posix = rel.as_posix().lower()
        if path.is_dir():
            if path.name == "__pycache__":
                continue
            continue
        if path.suffix.lower() in FORBIDDEN_EXTENSIONS:
            continue
        if any(token in rel_posix for token in CLIENT_FORBIDDEN_TOKENS):
            continue
        target = dst_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(rel.as_posix())
    return copied


def build_opensource_release(
    *,
    repo_root: Path = REPO_ROOT,
    output_dir: Path | None = None,
    zip_path: Path | None = None,
    backend_url: str = "",
) -> tuple[Path, Path]:
    dist_dir = repo_root / "dist"
    target_dir = output_dir or (dist_dir / "SmartSolver-OpenSource-Windows")
    target_zip = zip_path or (dist_dir / "SmartSolver-OpenSource-Windows.zip")

    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    # Copy allowlisted smartsolver source files (excluding backend, demo, admin)
    src_pkg = repo_root / "src" / "smartsolver"
    dst_pkg = target_dir / "src" / "smartsolver"
    dst_pkg.mkdir(parents=True, exist_ok=True)
    for fname in ALLOWED_STUDENT_ROOT_FILES:
        src_file = src_pkg / fname
        if src_file.exists():
            shutil.copy2(src_file, dst_pkg / fname)
    for subdir in ALLOWED_STUDENT_SUBDIRS:
        sub_src = src_pkg / subdir
        if sub_src.exists():
            _copy_filtered_tree(sub_src, dst_pkg / subdir)

    # Copy application icon asset
    icon_src = repo_root / "assets" / "smartsolver.ico"
    if icon_src.exists():
        icon_dst = target_dir / "assets" / "smartsolver.ico"
        icon_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(icon_src, icon_dst)

    # Copy open-source metadata & installation guide
    for fname in OPENSOURCE_EXTRA_ROOT_FILES:
        fsrc = repo_root / fname
        if fsrc.exists():
            shutil.copy2(fsrc, target_dir / fname)

    (target_dir / "requirements.txt").write_text(STUDENT_REQUIREMENTS_TXT, encoding="utf-8")
    (target_dir / "student_build.json").write_text(
        json.dumps(
            {
                "build_mode": "student_prod",
                "backend_url": backend_url.strip(),
                "channel": "open-source-windows",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    (target_dir / "Install SmartSolver.bat").write_text(INSTALL_OPENSOURCE_BAT, encoding="utf-8")
    (target_dir / "Launch SmartSolver.bat").write_text(LAUNCH_OPENSOURCE_BAT, encoding="utf-8")
    (target_dir / "Repair SmartSolver Desktop Shortcut.bat").write_text(
        REPAIR_OPENSOURCE_SHORTCUT_BAT, encoding="utf-8"
    )
    (target_dir / "Remove SmartSolver Desktop Shortcut.bat").write_text(
        REMOVE_OPENSOURCE_SHORTCUT_BAT, encoding="utf-8"
    )
    (target_dir / "Uninstall SmartSolver.bat").write_text(UNINSTALL_OPENSOURCE_BAT, encoding="utf-8")

    verify_opensource_package(target_dir)

    target_zip.parent.mkdir(parents=True, exist_ok=True)
    if target_zip.exists():
        target_zip.unlink()
    with zipfile.ZipFile(target_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(target_dir.rglob("*")):
            if file_path.is_file():
                arcname = f"{target_dir.name}/{file_path.relative_to(target_dir).as_posix()}"
                zf.write(file_path, arcname)

    return target_dir, target_zip


def verify_opensource_package(package_dir: Path) -> list[str]:
    errors: list[str] = []
    required = [
        "LICENSE",
        "NOTICE",
        ".env.example",
        "STUDENT_INSTALLATION_GUIDE.md",
        "Install SmartSolver.bat",
        "Launch SmartSolver.bat",
        "Repair SmartSolver Desktop Shortcut.bat",
        "Remove SmartSolver Desktop Shortcut.bat",
        "Uninstall SmartSolver.bat",
        "requirements.txt",
        "student_build.json",
        "assets/smartsolver.ico",
        "src/smartsolver/student_app.py",
    ]
    for rel in required:
        if not (package_dir / rel).is_file():
            errors.append(f"Missing required release file: {rel}")

    for file_path in sorted(package_dir.rglob("*")):
        if not file_path.is_file():
            continue
        rel_posix = file_path.relative_to(package_dir).as_posix().lower()
        if rel_posix != ".env.example":
            for token in CLIENT_FORBIDDEN_TOKENS:
                if token in rel_posix:
                    errors.append(f"Forbidden path token {token!r} in {rel_posix}")
        if file_path.suffix.lower() in {".py", ".json", ".txt", ".md", ".bat", ".qss", ".toml"}:
            content = file_path.read_text(encoding="utf-8", errors="ignore")
            for pattern in SECRET_REGEXES:
                if pattern.search(content):
                    errors.append(f"Potential secret pattern {pattern.pattern!r} in {rel_posix}")

    if errors:
        raise RuntimeError("Open-source package verification failed:\n" + "\n".join(errors))
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description="Build SmartSolver open-source Windows release ZIP.")
    parser.add_argument("--backend-url", default="", help="Optional default HTTPS backend URL.")
    args = parser.parse_args()
    out_dir, out_zip = build_opensource_release(backend_url=args.backend_url)
    print(f"Built open-source release directory: {out_dir}")
    print(f"Built open-source release archive:   {out_zip}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
