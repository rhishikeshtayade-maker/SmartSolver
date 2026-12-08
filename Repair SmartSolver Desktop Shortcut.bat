@echo off
setlocal EnableExtensions

set "PKG_DIR=%~dp0"
if "%PKG_DIR:~-1%"=="\" set "PKG_DIR=%PKG_DIR:~0,-1%"
set "TARGET_BAT=%PKG_DIR%\Launch SmartSolver.bat"

if not exist "%TARGET_BAT%" (
    echo [ERROR] Launcher not found: "%TARGET_BAT%"
    exit /b 1
)

set "PY_CMD="
if exist "%PKG_DIR%\.venv\Scripts\python.exe" (
    set "PY_CMD=%PKG_DIR%\.venv\Scripts\python.exe"
) else (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        set "PY_CMD=%%P"
        goto :run_repair
    )
)

:run_repair
if not defined PY_CMD (
    echo [ERROR] Python 3.12+ was not found on PATH.
    exit /b 1
)

set "PYTHONPATH=%PKG_DIR%\src"
"%PY_CMD%" -m smartsolver.desktop_shortcut repair --install-dir "%PKG_DIR%"
if errorlevel 1 exit /b 1
exit /b 0
