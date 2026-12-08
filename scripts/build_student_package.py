"""Assemble and security-verify a clean, self-contained Windows Student Deployment Package.

Strictly excludes:
- `src/smartsolver/backend/` (admin backend, provisioning, audit/DB migrations)
- Databases (`*.db`, `*.sqlite*`, `*.sql`)
- Secrets/configs (`.env`, `user_config.json`, `.bot_origin_id`, `*.pem`, `*.key`)
- Dev tools & tests (`tests/`, `scripts/`, `deploy/`, `Launch SmartSolver.bat`, `docs/`, `screenshots/`)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import zipfile


ALLOWED_STUDENT_SUBDIRS = ("ai", "browser", "solvers", "ui")
ALLOWED_STUDENT_ROOT_FILES = (
    "__init__.py",
    "access_client.py",
    "app.py",
    "build_mode.py",
    "config.py",
    "desktop_shortcut.py",
    "diagnostics.py",
    "dry_run.py",
    "evaluation.py",
    "instance_lock.py",
    "shortcuts.py",
    "state.py",
    "student_app.py",
    "worker.py",
)

FORBIDDEN_PATH_TOKENS = (
    "backend",
    "__pycache__",
    ".pytest_cache",
    ".git",
    "tests",
    "scripts",
    "deploy",
    "migrations",
    "screenshots",
    "admin_ui.py",
    "server.py",
    "provision",
    "supabase",
    "production_smoke_test",
    "user_config.json",
    ".bot_origin_id",
    "live_stderr.log",
    "Launch SmartSolver.bat",
)

FORBIDDEN_EXTENSIONS = (".db", ".sqlite", ".sqlite3", ".sql", ".pem", ".key", ".pyc")
SECRET_REGEXES = (
    re.compile(r"AIza[0-9A-Za-z\-_]{12,}"),
    re.compile(r"SMARTSOLVER_(?:ADMIN|STUDENT|LEASE)_JWT_SECRET\s*=\s*[A-Za-z0-9_\-]{12,}"),
    re.compile(r"SUPABASE_SERVICE_ROLE_KEY\s*=\s*[A-Za-z0-9._\-]{12,}"),
    re.compile(r"(?:SMARTSOLVER_(?:AUTH|STUDENT|ADMIN)_DB_URL|postgresql://[^\s\"']*:[^\s\"']*@)"),
    re.compile(r"(?:STUDENT_JWT_SECRET|ADMIN_JWT_SECRET|LEASE_JWT_SECRET)\s*=\s*[A-Za-z0-9_\-]{12,}"),
)

STUDENT_REQUIREMENTS_TXT = """PySide6>=6.10.0
httpx>=0.28.0
playwright>=1.60.0
keyboard>=0.13.5
"""

PORTABLE_STUDENT_BAT = """@echo off
setlocal EnableExtensions

set "PKG_DIR=%~dp0"
if "%PKG_DIR:~-1%"=="\\" set "PKG_DIR=%PKG_DIR:~0,-1%"
set "SRC_DIR=%PKG_DIR%\\src"

set "PYTHON_EXE=%PKG_DIR%\\.venv\\Scripts\\python.exe"
if not exist "%PYTHON_EXE%" (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        set "PYTHON_EXE=%%P"
        goto :found_python
    )
    echo [ERROR] Python 3.13 not found. Install Python 3.13 or create .venv first.
    pause
    exit /b 1
)

:found_python
cd /d "%PKG_DIR%"
set "PYTHONPATH=%SRC_DIR%"
set "SMARTSOLVER_BUILD_MODE=student_prod"

"%PYTHON_EXE%" -c "import PySide6, playwright, httpx" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Missing dependencies. Run:
    echo   "%PYTHON_EXE%" -m pip install -r "%PKG_DIR%\\requirements-student.txt"
    echo   "%PYTHON_EXE%" -m playwright install chromium
    pause
    exit /b 1
)

"%PYTHON_EXE%" -m smartsolver.student_app %*
"""

STUDENT_README_TEXT = """# CCBP SmartSolver — Student Windows Package

1. Install Python 3.13 (x64) and Google Chrome.
2. Open PowerShell in this folder and install dependencies:
   python -m venv .venv
   .\\.venv\\Scripts\\python.exe -m pip install --upgrade pip
   .\\.venv\\Scripts\\python.exe -m pip install -r requirements-student.txt
   .\\.venv\\Scripts\\python.exe -m playwright install chromium
3. Run `Launch SmartSolver Student.bat`.
4. Open **Configuration**, enter your **Backend HTTPS URL** (if not preconfigured), sign in or register with your email, password, **NxtWave Student ID**, and manual ₹100/month UPI TXN reference, and save your own Gemini API key.
"""


def build_student_package(
    project_root: Path,
    output_dir: Path,
    *,
    backend_url: str = "",
    make_zip: bool = True,
) -> tuple[Path, Path | None]:
    """Build a clean, verified student-only package into `output_dir`."""
    src_pkg = project_root / "src" / "smartsolver"
    if not src_pkg.exists():
        raise FileNotFoundError(f"Source package not found: {src_pkg}")

    if output_dir.exists():
        shutil.rmtree(output_dir)
    dst_pkg = output_dir / "src" / "smartsolver"
    dst_pkg.mkdir(parents=True, exist_ok=True)

    # 1. Copy strictly allow-listed student root modules
    for fname in ALLOWED_STUDENT_ROOT_FILES:
        src_file = src_pkg / fname
        if not src_file.exists():
            raise FileNotFoundError(f"Missing required student module: {src_file}")
        shutil.copy2(src_file, dst_pkg / fname)

    # 2. Copy strictly allow-listed student subpackages (no __pycache__ / no backend)
    for sub in ALLOWED_STUDENT_SUBDIRS:
        src_sub = src_pkg / sub
        dst_sub = dst_pkg / sub
        dst_sub.mkdir(parents=True, exist_ok=True)
        for item in src_sub.iterdir():
            if item.is_file() and item.suffix in (".py", ".qss"):
                shutil.copy2(item, dst_sub / item.name)

    # 3. Write student_build.json enforcing fail-closed `student_prod` mode
    cleaned_url = backend_url.strip().rstrip("/")
    if cleaned_url and not cleaned_url.lower().startswith("https://"):
        raise ValueError("Student production package backend_url MUST use https://")
    (dst_pkg / "student_build.json").write_text(
        json.dumps({"build_mode": "student_prod", "backend_url": cleaned_url}, indent=2) + "\n",
        encoding="utf-8",
    )

    # 4. Copy icon & write launcher/requirements/readme
    ico = project_root / "assets" / "smartsolver.ico"
    if ico.exists():
        (output_dir / "assets").mkdir(parents=True, exist_ok=True)
        shutil.copy2(ico, output_dir / "assets" / "smartsolver.ico")

    (output_dir / "requirements-student.txt").write_text(STUDENT_REQUIREMENTS_TXT, encoding="utf-8")
    (output_dir / "Launch SmartSolver Student.bat").write_text(PORTABLE_STUDENT_BAT, encoding="utf-8")
    (output_dir / "README_STUDENT.md").write_text(STUDENT_README_TEXT, encoding="utf-8")

    # 5. Run automated package hygiene & secret scan
    verify_student_package(output_dir)

    zip_path: Path | None = None
    if make_zip:
        zip_path = output_dir.parent / f"{output_dir.name}.zip"
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for file_path in sorted(output_dir.rglob("*")):
                if file_path.is_file():
                    zf.write(file_path, arcname=file_path.relative_to(output_dir))
    return output_dir, zip_path


def verify_student_package(package_dir: Path) -> list[str]:
    """Fail if any backend code, DB, secret, private config, or dev artifact appears in `package_dir`."""
    if not package_dir.exists():
        raise AssertionError(f"Package directory missing: {package_dir}")

    manifest_path = package_dir / "src" / "smartsolver" / "student_build.json"
    if not manifest_path.exists():
        raise AssertionError("Missing student_build.json in packaged app.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("build_mode") != "student_prod":
        raise AssertionError(f"student_build.json must specify student_prod, got {manifest}")

    files: list[str] = []
    for item in sorted(package_dir.rglob("*")):
        rel = item.relative_to(package_dir).as_posix()
        low = rel.lower()
        for tok in FORBIDDEN_PATH_TOKENS:
            if tok.lower() in low:
                raise AssertionError(f"Forbidden path/artifact in student package: {rel}")
        if item.is_file():
            if item.suffix.lower() in FORBIDDEN_EXTENSIONS or item.name.startswith(".env"):
                raise AssertionError(f"Forbidden file extension/secret file in student package: {rel}")
            txt = item.read_text(encoding="utf-8", errors="ignore")
            for pat in SECRET_REGEXES:
                if pat.search(txt):
                    raise AssertionError(f"Potential secret detected inside student package file: {rel}")
            files.append(rel)
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build clean CCBP SmartSolver Student Windows package")
    parser.add_argument(
        "--project-root",
        default=str(Path(__file__).resolve().parents[1]),
        help="Path to SmartSolver-UI-Redesign root",
    )
    parser.add_argument(
        "--out",
        default=str(Path(__file__).resolve().parents[1] / "dist" / "SmartSolver-Student"),
        help="Destination directory for clean student package",
    )
    parser.add_argument(
        "--backend-url",
        default="",
        help="Optional preconfigured production https:// backend URL for student_build.json",
    )
    parser.add_argument("--no-zip", action="store_true", help="Skip creating .zip archive")
    args = parser.parse_args(argv)

    pkg_dir, zip_path = build_student_package(
        Path(args.project_root),
        Path(args.out),
        backend_url=args.backend_url,
        make_zip=(not args.no_zip),
    )
    verified = verify_student_package(pkg_dir)
    print(f"Built clean student package: {pkg_dir} ({len(verified)} files verified)")
    if zip_path is not None:
        print(f"Archive created: {zip_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
