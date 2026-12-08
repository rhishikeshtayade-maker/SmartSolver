"""Distributed Student Production entrypoint enforcing fail-closed HTTPS licensing."""

from __future__ import annotations

import sys
import traceback

from smartsolver.app import main as _app_main
from smartsolver.diagnostics import default_client_log_path, install_crash_diagnostics, redact_secrets


def main(argv: list[str] | None = None) -> int:
    logger = install_crash_diagnostics()
    args = list(argv) if argv is not None else sys.argv[1:]
    if "--student-prod" not in args:
        args = ["--student-prod", *args]
    if "--live" not in args and "--mock" not in args:
        args = ["--live", *args]
    logger.info("Launching SmartSolver Student Client (student_prod mode)")
    try:
        rc = _app_main(args)
        logger.info("SmartSolver Student Client exited cleanly with code %s", rc)
        return rc
    except Exception as exc:
        logger.critical("Fatal startup/runtime error:\n%s", redact_secrets(traceback.format_exc()))
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            _app = QApplication.instance() or QApplication(sys.argv[:1])
            QMessageBox.critical(
                None,
                "SmartSolver Startup Error",
                f"SmartSolver encountered an unexpected error:\n{exc}\n\nDiagnostics saved to:\n{default_client_log_path()}",
            )
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
