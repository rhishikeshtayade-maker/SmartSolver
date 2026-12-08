@echo off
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
