@echo off
setlocal EnableExtensions

set "PROJECT_DIR=%~dp0"
if "%PROJECT_DIR:~-1%"=="\" set "PROJECT_DIR=%PROJECT_DIR:~0,-1%"

set "PYTHON_EXE="
if exist "%PROJECT_DIR%\.venv\Scripts\pythonw.exe" (
    set "PYTHON_EXE=%PROJECT_DIR%\.venv\Scripts\pythonw.exe"
) else if exist "%PROJECT_DIR%\.venv\Scripts\python.exe" (
    set "PYTHON_EXE=%PROJECT_DIR%\.venv\Scripts\python.exe"
) else (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        set "PYTHON_EXE=%%P"
        goto :have_python
    )
)

:have_python
if not defined PYTHON_EXE (
    echo [ERROR] Python 3.12+ was not found on PATH and no .venv exists.
    echo Run "Install SmartSolver.bat" or activate your virtual environment.
    exit /b 1
)

set "PYTHONPATH=%PROJECT_DIR%\src"
set "QT_ENABLE_HIGHDPI_SCALING=1"
start "" /D "%PROJECT_DIR%" "%PYTHON_EXE%" -m smartsolver.app --live
exit /b 0
