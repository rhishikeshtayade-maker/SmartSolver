from __future__ import annotations

import json
from pathlib import Path
import zipfile

from scripts.build_opensource_release import build_opensource_release, verify_opensource_package
from smartsolver.access_client import RemoteAccessClient
from smartsolver.worker import BotWorkerThread

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_opensource_governance_and_docs_present() -> None:
    expected = [
        "LICENSE",
        "NOTICE",
        ".env.example",
        "README.md",
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "SECURITY.md",
        "CHANGELOG.md",
        "STUDENT_INSTALLATION_GUIDE.md",
        ".github/ISSUE_TEMPLATE/bug_report.md",
        ".github/ISSUE_TEMPLATE/feature_request.md",
        ".github/PULL_REQUEST_TEMPLATE.md",
        ".github/workflows/ci.yml",
        ".github/workflows/release.yml",
        "docs/OPEN_SOURCE_ARCHITECTURE_AUDIT.md",
        "docs/PERFORMANCE_REPORT.md",
    ]
    for rel in expected:
        assert (REPO_ROOT / rel).is_file(), f"Missing {rel}"

    license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text
    assert "Version 2.0" in license_text

    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "YOUR_PROJECT_REF" in env_example
    assert "AIza" not in env_example
    assert "SUPABASE_SERVICE_ROLE_KEY" not in env_example

    ci_yml = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert ".[solver,dev]" in ci_yml
    assert "backend" not in ci_yml


def test_build_opensource_release_isolated_and_clean(tmp_path: Path) -> None:
    out_dir = tmp_path / "SmartSolver-OpenSource-Windows"
    out_zip = tmp_path / "SmartSolver-OpenSource-Windows.zip"

    built_dir, built_zip = build_opensource_release(output_dir=out_dir, zip_path=out_zip)
    assert built_dir == out_dir
    assert built_zip == out_zip
    assert built_zip.is_file()
    assert verify_opensource_package(built_dir) == []

    build_cfg = json.loads((built_dir / "student_build.json").read_text(encoding="utf-8"))
    assert build_cfg["build_mode"] == "student_prod"
    assert build_cfg["channel"] == "open-source-windows"

    with zipfile.ZipFile(built_zip, "r") as zf:
        names = set(zf.namelist())
        assert "SmartSolver-OpenSource-Windows/Install SmartSolver.bat" in names
        assert "SmartSolver-OpenSource-Windows/Launch SmartSolver.bat" in names
        assert "SmartSolver-OpenSource-Windows/Repair SmartSolver Desktop Shortcut.bat" in names
        assert "SmartSolver-OpenSource-Windows/Remove SmartSolver Desktop Shortcut.bat" in names
        assert "SmartSolver-OpenSource-Windows/Uninstall SmartSolver.bat" in names
        assert "SmartSolver-OpenSource-Windows/LICENSE" in names
        assert "SmartSolver-OpenSource-Windows/NOTICE" in names
        assert not any("backend" in n.lower() for n in names)
        assert not any("demo_app" in n.lower() for n in names)


def test_worker_poll_interval_and_access_client_pooling() -> None:
    worker = BotWorkerThread(use_mock_browser=True)
    assert worker._poll_interval_s == 0.25

    client = RemoteAccessClient("https://example.supabase.co")
    c1 = client._get_pooled_client()
    c2 = client._get_pooled_client()
    assert c1 is c2
    client.close()
    assert client._http_client is None
