"""Assemble and verify the distributable Windows Student Client package.

Outputs `dist/SmartSolver-Student-Client` and `dist/SmartSolver-Student-Client.zip`
without modifying `dist/SmartSolver-Demo.zip` or `dist/SmartSolver-Student.zip`.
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

from scripts.build_student_package import (
    ALLOWED_STUDENT_ROOT_FILES,
    ALLOWED_STUDENT_SUBDIRS,
    FORBIDDEN_EXTENSIONS,
    FORBIDDEN_PATH_TOKENS,
    SECRET_REGEXES,
    STUDENT_REQUIREMENTS_TXT,
)

CLIENT_FORBIDDEN_TOKENS = (*FORBIDDEN_PATH_TOKENS, "demo_app", "demo.student@smartsolver.local", "DemoUser!2026")

REPAIR_SHORTCUT_BAT = r"""@echo off
setlocal EnableExtensions

set "PKG_DIR=%~dp0"
if "%PKG_DIR:~-1%"=="\" set "PKG_DIR=%PKG_DIR:~0,-1%"
set "TARGET_BAT=%PKG_DIR%\Launch SmartSolver Student.bat"
set "ICON_PATH=%PKG_DIR%\assets\smartsolver.ico"

if not exist "%TARGET_BAT%" (
    echo [ERROR] Launcher not found: "%TARGET_BAT%"
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $ws=New-Object -ComObject WScript.Shell; $desk=[Environment]::GetFolderPath('Desktop'); if (-not $desk) { $desk=(Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders').Desktop }; $desk=[Environment]::ExpandEnvironmentVariables($desk); Get-ChildItem -Path $desk -Filter '*SmartSolver*.lnk' -ErrorAction SilentlyContinue | Where-Object { $_.Name -ne 'CCBP SmartSolver.lnk' } | Remove-Item -Force -ErrorAction SilentlyContinue; $lnkPath=Join-Path $desk 'CCBP SmartSolver.lnk'; $s=$ws.CreateShortcut($lnkPath); $s.TargetPath=$env:TARGET_BAT; $s.WorkingDirectory=$env:PKG_DIR; $s.WindowStyle=7; $s.Description='CCBP SmartSolver Student Client'; if (Test-Path -LiteralPath $env:ICON_PATH) { $s.IconLocation=$env:ICON_PATH }; $s.Save(); Write-Output ('Desktop shortcut ready: ' + $lnkPath)"

if errorlevel 1 (
    echo.
    echo [WARNING] Could not create/repair Desktop shortcut automatically.
    echo Windows Controlled Folder Access or permissions may have blocked Desktop writes.
    echo Manual steps:
    echo   1. Right-click "Launch SmartSolver Student.bat"
    echo   2. Click "Send to" -^> "Desktop (create shortcut)"
    exit /b 1
)
exit /b 0
"""

REMOVE_SHORTCUT_BAT = r"""@echo off
setlocal EnableExtensions

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $desk=[Environment]::GetFolderPath('Desktop'); if (-not $desk) { $desk=(Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders').Desktop }; $desk=[Environment]::ExpandEnvironmentVariables($desk); $removed=0; Get-ChildItem -Path $desk -Filter '*SmartSolver*.lnk' -ErrorAction SilentlyContinue | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force; Write-Output ('Removed shortcut: ' + $_.FullName); $removed++ }; if ($removed -eq 0) { Write-Output 'No SmartSolver Desktop shortcut found.' }"
exit /b 0
"""

INSTALL_CLIENT_BAT = r"""@echo off
setlocal EnableExtensions

set "PKG_DIR=%~dp0"
if "%PKG_DIR:~-1%"=="\" set "PKG_DIR=%PKG_DIR:~0,-1%"
set "LOG_DIR=%LOCALAPPDATA%\SmartSolver\logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"
set "LOG_FILE=%LOG_DIR%\student-client.log"

echo [%DATE% %TIME%] Starting SmartSolver Student installation...>> "%LOG_FILE%"
echo ============================================================
echo   CCBP SmartSolver Student Client - Installer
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

echo [ERROR] Python 3.13 (x64) was not found on PATH.
echo Download Python 3.13 from https://www.python.org/downloads/windows/
echo Check "Add python.exe to PATH" during Python setup, then re-run this installer.
echo [ERROR] Python 3.13 not found on PATH.>> "%LOG_FILE%"
pause
exit /b 1

:check_py_ver
"%SYS_PY%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 13) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.13 or newer is required. Found older Python at: %SYS_PY%
    echo [ERROR] Python version below 3.13 at %SYS_PY%>> "%LOG_FILE%"
    pause
    exit /b 1
)

echo [1/4] Creating local virtual environment (.venv)...
"%SYS_PY%" -m venv "%PKG_DIR%\.venv"
if errorlevel 1 (
    echo [ERROR] Failed to create .venv. Check folder write permissions in %PKG_DIR%.
    echo [ERROR] venv creation failed in %PKG_DIR%>> "%LOG_FILE%"
    pause
    exit /b 1
)
set "SYS_PY=%PKG_DIR%\.venv\Scripts\python.exe"

:have_venv
echo [2/4] Verifying / installing required Python packages...
"%SYS_PY%" -c "import PySide6.QtWidgets, httpx, playwright" >nul 2>&1
if errorlevel 1 (
    "%SYS_PY%" -m pip install --upgrade pip
    "%SYS_PY%" -m pip install -r "%PKG_DIR%\requirements-student.txt"
    if errorlevel 1 (
        echo [ERROR] Failed to install packages from requirements-student.txt.
        echo [ERROR] pip install failed.>> "%LOG_FILE%"
        pause
        exit /b 1
    )
    "%SYS_PY%" -m playwright install chromium
)

echo [3/4] Validating PySide6 GUI & runtime imports...
"%SYS_PY%" -c "import PySide6.QtWidgets, httpx, playwright" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Runtime dependency check failed after installation.
    echo [ERROR] Runtime import validation failed.>> "%LOG_FILE%"
    pause
    exit /b 1
)

echo [4/4] Creating Desktop shortcut (CCBP SmartSolver)...
call "%PKG_DIR%\Repair SmartSolver Desktop Shortcut.bat"

echo.
echo Installation complete! Double-click "CCBP SmartSolver" on your Desktop to launch.
echo [%DATE% %TIME%] Installation completed successfully.>> "%LOG_FILE%"
exit /b 0
"""

LAUNCH_CLIENT_BAT = r"""@echo off
setlocal EnableExtensions

set "PKG_DIR=%~dp0"
if "%PKG_DIR:~-1%"=="\" set "PKG_DIR=%PKG_DIR:~0,-1%"
set "SRC_DIR=%PKG_DIR%\src"
set "LOG_DIR=%LOCALAPPDATA%\SmartSolver\logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"
set "LOG_FILE=%LOG_DIR%\student-client.log"

set "PYTHON_EXE=%PKG_DIR%\.venv\Scripts\python.exe"
if exist "%PYTHON_EXE%" goto :found_python

for /f "delims=" %%P in ('where python 2^>nul') do (
    set "PYTHON_EXE=%%P"
    goto :found_python
)

echo [%DATE% %TIME%] [ERROR] Python 3.13 not found. Run Install SmartSolver Student.bat.>> "%LOG_FILE%"
powershell -NoProfile -Command "Add-Type -AssemblyName PresentationFramework; [System.Windows.MessageBox]::Show('Python 3.13 was not found. Please run Install SmartSolver Student.bat first.', 'CCBP SmartSolver', 'OK', 'Error')" >nul 2>&1
exit /b 1

:found_python
for %%I in ("%PYTHON_EXE%") do set "PYTHON_DIR=%%~dpI"
set "PYTHONW_EXE=%PYTHON_DIR%pythonw.exe"
if not exist "%PYTHONW_EXE%" set "PYTHONW_EXE=%PYTHON_EXE%"

cd /d "%PKG_DIR%"
set "PYTHONPATH=%SRC_DIR%"
set "SMARTSOLVER_BUILD_MODE=student_prod"

"%PYTHON_EXE%" -c "import PySide6.QtWidgets, playwright, httpx" >nul 2>&1
if not errorlevel 1 goto :verify_shortcut

echo [%DATE% %TIME%] [ERROR] Missing runtime dependencies. Run Install SmartSolver Student.bat.>> "%LOG_FILE%"
powershell -NoProfile -Command "Add-Type -AssemblyName PresentationFramework; [System.Windows.MessageBox]::Show('Missing SmartSolver dependencies. Please run Install SmartSolver Student.bat first.', 'CCBP SmartSolver', 'OK', 'Error')" >nul 2>&1
exit /b 1

:verify_shortcut
set "EXPECTED_BAT=%PKG_DIR%\Launch SmartSolver Student.bat"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$desk=[Environment]::GetFolderPath('Desktop'); if (-not $desk) { $desk=(Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders').Desktop }; $desk=[Environment]::ExpandEnvironmentVariables($desk); $lnk=Join-Path $desk 'CCBP SmartSolver.lnk'; if (-not (Test-Path -LiteralPath $lnk)) { exit 1 }; $ws=New-Object -ComObject WScript.Shell; $sc=$ws.CreateShortcut($lnk); if ($sc.TargetPath -ne $env:EXPECTED_BAT) { exit 1 }" >nul 2>&1
if not errorlevel 1 goto :launch_gui
if exist "%PKG_DIR%\Repair SmartSolver Desktop Shortcut.bat" call "%PKG_DIR%\Repair SmartSolver Desktop Shortcut.bat" >nul 2>&1

:launch_gui
start "CCBP SmartSolver" /D "%PKG_DIR%" "%PYTHONW_EXE%" -m smartsolver.student_app %*
exit /b 0
"""

INSTALLATION_GUIDE_MD = r"""# CCBP SmartSolver — Student Client Installation Guide

## 1. Prerequisites (Windows 10 / 11)
- **Python 3.13 (x64)** from `https://www.python.org/downloads/windows/` (check **"Add python.exe to PATH"**)
- **Google Chrome**

## 2. First-Time Setup
1. Extract `SmartSolver-Student-Client.zip` to a permanent folder (for example, `C:\SmartSolver`).
2. Double-click **`Install SmartSolver Student.bat`**.
   - Creates `.venv`, installs `requirements-student.txt` (`PySide6`, `httpx`, `playwright`, `keyboard`) + Chromium, verifies GUI imports, and creates the **`CCBP SmartSolver`** shortcut on your Desktop (including OneDrive-redirected Desktops).

## 3. Daily Launch & Shortcut Repair
- Double-click **`CCBP SmartSolver`** on your Desktop (starts silently with no terminal window).
- If you move the SmartSolver folder or accidentally delete the shortcut, double-click **`Repair SmartSolver Desktop Shortcut.bat`** (or launch `Launch SmartSolver Student.bat` once, which repairs it automatically).
- To remove the Desktop shortcut, run **`Remove SmartSolver Desktop Shortcut.bat`**.
- If Windows Controlled Folder Access blocks automatic shortcut creation:
  1. Right-click **`Launch SmartSolver Student.bat`**
  2. Click **Send to → Desktop (create shortcut)**

## 4. Account & Subscription Setup
1. Open **Configuration → SmartSolver Account & ₹100/month Subscription**.
2. Enter your **Backend HTTPS URL** (`https://YOUR_PROJECT_REF.supabase.co`) if not preconfigured.
3. Register or Sign In with your Student Email, Password, and NxtWave Student ID, then submit your manual ₹100/month UPI TXN reference.
4. Save your own **Gemini API Key** (stored locally using Windows DPAPI).

## 5. Crash & Startup Diagnostics
- Logs are saved safely per Windows user at:
  `%LOCALAPPDATA%\SmartSolver\logs\student-client.log`
"""


def verify_student_client_package(package_dir: Path) -> list[str]:
    manifest_path = package_dir / "src" / "smartsolver" / "student_build.json"
    if not manifest_path.exists():
        raise AssertionError("Missing student_build.json in packaged client.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("build_mode") != "student_prod" or manifest.get("demo_mode"):
        raise AssertionError(f"Invalid student_build.json: {manifest}")

    files: list[str] = []
    for item in sorted(package_dir.rglob("*")):
        rel = item.relative_to(package_dir).as_posix()
        low = rel.lower()
        for tok in CLIENT_FORBIDDEN_TOKENS:
            if tok.lower() in low:
                raise AssertionError(f"Forbidden path/artifact in student client package: {rel}")
        if item.is_file():
            if item.suffix.lower() in FORBIDDEN_EXTENSIONS or item.name.startswith(".env"):
                raise AssertionError(f"Forbidden file extension/secret in student client package: {rel}")
            txt = item.read_text(encoding="utf-8", errors="ignore")
            for tok in ("demo.student@smartsolver.local", "DemoUser!2026", "SIMULATED PAYMENTS"):
                if tok in txt:
                    raise AssertionError(f"Demo artifact '{tok}' detected in {rel}")
            for pat in SECRET_REGEXES:
                if pat.search(txt):
                    raise AssertionError(f"Potential secret detected inside {rel}")
            files.append(rel)
    return files


def build_student_client_package(
    project_root: Path,
    output_dir: Path,
    *,
    backend_url: str = "",
    make_zip: bool = True,
) -> tuple[Path, Path | None]:
    src_pkg = project_root / "src" / "smartsolver"
    if output_dir.exists():
        shutil.rmtree(output_dir)
    dst_pkg = output_dir / "src" / "smartsolver"
    dst_pkg.mkdir(parents=True, exist_ok=True)

    for fname in ALLOWED_STUDENT_ROOT_FILES:
        shutil.copy2(src_pkg / fname, dst_pkg / fname)

    for sub in ALLOWED_STUDENT_SUBDIRS:
        src_sub = src_pkg / sub
        dst_sub = dst_pkg / sub
        dst_sub.mkdir(parents=True, exist_ok=True)
        for item in src_sub.iterdir():
            if item.is_file() and item.suffix in (".py", ".qss"):
                shutil.copy2(item, dst_sub / item.name)

    cleaned_url = backend_url.strip().rstrip("/")
    if cleaned_url and not cleaned_url.lower().startswith("https://"):
        raise ValueError("Student client backend_url MUST use https://")
    (dst_pkg / "student_build.json").write_text(
        json.dumps({"build_mode": "student_prod", "backend_url": cleaned_url}, indent=2) + "\n",
        encoding="utf-8",
    )

    ico = project_root / "assets" / "smartsolver.ico"
    if ico.exists():
        (output_dir / "assets").mkdir(parents=True, exist_ok=True)
        shutil.copy2(ico, output_dir / "assets" / "smartsolver.ico")

    (output_dir / "requirements-student.txt").write_text(STUDENT_REQUIREMENTS_TXT, encoding="utf-8")
    (output_dir / "Install SmartSolver Student.bat").write_text(INSTALL_CLIENT_BAT, encoding="utf-8")
    (output_dir / "Launch SmartSolver Student.bat").write_text(LAUNCH_CLIENT_BAT, encoding="utf-8")
    (output_dir / "Repair SmartSolver Desktop Shortcut.bat").write_text(REPAIR_SHORTCUT_BAT, encoding="utf-8")
    (output_dir / "Remove SmartSolver Desktop Shortcut.bat").write_text(REMOVE_SHORTCUT_BAT, encoding="utf-8")
    (output_dir / "STUDENT_INSTALLATION_GUIDE.md").write_text(INSTALLATION_GUIDE_MD, encoding="utf-8")

    verify_student_client_package(output_dir)

    zip_path: Path | None = None
    if make_zip:
        zip_path = output_dir.parent / f"{output_dir.name}.zip"
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fp in sorted(output_dir.rglob("*")):
                if fp.is_file():
                    zf.write(fp, arcname=fp.relative_to(output_dir))
    return output_dir, zip_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build distributable SmartSolver Student Client package")
    parser.add_argument("--project-root", default=str(REPO_ROOT))
    parser.add_argument("--out", default=str(REPO_ROOT / "dist" / "SmartSolver-Student-Client"))
    parser.add_argument("--backend-url", default="")
    args = parser.parse_args(argv)

    pkg_dir, zip_path = build_student_client_package(
        Path(args.project_root), Path(args.out), backend_url=args.backend_url
    )
    files = verify_student_client_package(pkg_dir)
    print(f"Built clean student client package: {pkg_dir} ({len(files)} files verified)")
    if zip_path is not None:
        print(f"Archive created: {zip_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
