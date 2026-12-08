from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile

from PySide6.QtWidgets import QApplication

from smartsolver.desktop_shortcut import (
    SHORTCUT_FILENAME,
    remove_desktop_shortcut,
    repair_desktop_shortcut,
    resolve_install_dir,
    resolve_windows_desktop_dir,
)
from smartsolver.ui.settings_view import SettingsView


def _make_fake_install(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Launch SmartSolver.bat").write_text("@echo off\nexit /b 0\n", encoding="utf-8")
    assets = root / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "smartsolver.ico").write_bytes(b"ICO")
    return root


def _read_lnk_props(lnk: Path) -> tuple[str, str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        copy_lnk = Path(tmp) / "inspect.lnk"
        shutil.copy2(lnk, copy_lnk)
        ps = (
            "$ws=New-Object -ComObject WScript.Shell; "
            f"$s=$ws.CreateShortcut('{copy_lnk}'); "
            "Write-Output ($s.TargetPath + '|' + $s.WorkingDirectory + '|' + $s.IconLocation)"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=True,
        )
    parts = res.stdout.strip().split("|")
    return parts[0], parts[1], parts[2]


def test_resolve_windows_desktop_dir_returns_existing_folder() -> None:
    desk = resolve_windows_desktop_dir()
    assert desk.name.lower() == "desktop"
    assert resolve_install_dir().is_dir()


def test_repair_and_remove_shortcut_spaces_onedrive_and_unicode(tmp_path: Path) -> None:
    install_dir = _make_fake_install(tmp_path / "Program Files Test" / "CCBP SmartSolver")

    for sub in (
        "Users/Normal User/Desktop",
        "Users/Student Name/OneDrive/Desktop",
        "Users/सूरज_José/Desktop",
    ):
        desk = tmp_path / sub
        desk.mkdir(parents=True, exist_ok=True)
        # Seed duplicate stale shortcut
        (desk / "Old SmartSolver Client.lnk").write_bytes(b"stale")

        ok, msg = repair_desktop_shortcut(install_dir=install_dir, desktop_dir=desk)
        assert ok is True, msg
        lnk = desk / SHORTCUT_FILENAME
        assert lnk.is_file()
        assert not (desk / "Old SmartSolver Client.lnk").exists()
        assert len(list(desk.glob("*SmartSolver*.lnk"))) == 1

        target, workdir, icon = _read_lnk_props(lnk)
        assert Path(target) == install_dir / "Launch SmartSolver.bat"
        assert Path(workdir) == install_dir
        assert str(install_dir / "assets" / "smartsolver.ico") in icon

        rm_ok, removed_count, _rm_msg = remove_desktop_shortcut(desktop_dir=desk)
        assert rm_ok is True
        assert removed_count == 1
        assert not lnk.exists()


def test_repair_desktop_shortcut_handles_permission_error_gracefully(monkeypatch, tmp_path: Path) -> None:
    install_dir = _make_fake_install(tmp_path / "SmartSolver")
    desk = tmp_path / "ProtectedDesktop"
    desk.mkdir()

    def _deny(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args,
            returncode=1,
            stdout="",
            stderr="UnauthorizedAccessException: Access to the path is denied.",
        )

    monkeypatch.setattr(subprocess, "run", _deny)
    ok, msg = repair_desktop_shortcut(install_dir=install_dir, desktop_dir=desk)
    assert ok is False
    assert "Windows blocked writing to Desktop" in msg
    assert "Send to -> Desktop" in msg


def test_settings_view_has_repair_desktop_shortcut_button(monkeypatch) -> None:
    app = QApplication.instance() or QApplication(["test"])
    assert app is not None

    monkeypatch.setattr(
        "smartsolver.ui.settings_view.repair_desktop_shortcut",
        lambda: (True, "Desktop shortcut ready: C:\\Users\\Student\\Desktop\\CCBP SmartSolver.lnk"),
    )

    view = SettingsView()
    emitted: list[tuple[bool, str]] = []
    view.desktop_shortcut_repaired.connect(lambda ok, msg: emitted.append((ok, msg)))
    assert view._btn_repair_desktop_shortcut.text() == "Repair Desktop Shortcut"
    view._btn_repair_desktop_shortcut.click()

    assert len(emitted) == 1
    assert emitted[0][0] is True
    assert "Desktop shortcut ready" in view._lbl_desktop_shortcut_status.text()
