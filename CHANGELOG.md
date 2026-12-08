# Changelog

All notable changes to **CCBP SmartSolver** are documented in this file.

## [0.2.0] - Open-Source Windows Release Preparation

### Added
- Rotating crash diagnostics in `%LOCALAPPDATA%\SmartSolver\logs\student-client.log` with `sys.excepthook`, `threading.excepthook`, Qt message handler, and secret redaction (`src/smartsolver/diagnostics.py`).
- Persistent thread-safe `httpx.Client` connection pooling in `src/smartsolver/access_client.py` with clean shutdown cleanup.
- Open-source Windows release packager (`scripts/build_opensource_release.py`) producing `dist/SmartSolver-OpenSource-Windows.zip` with `Install SmartSolver.bat`, `Launch SmartSolver.bat`, `Repair SmartSolver Desktop Shortcut.bat`, `Remove SmartSolver Desktop Shortcut.bat`, and `Uninstall SmartSolver.bat`.
- Apache License 2.0 (`LICENSE`), third-party `NOTICE`, `.env.example`, `STUDENT_INSTALLATION_GUIDE.md`, governance docs (`CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`), and GitHub Actions CI/Release workflows.
- Architecture audit (`docs/OPEN_SOURCE_ARCHITECTURE_AUDIT.md`) and performance benchmarks (`docs/PERFORMANCE_REPORT.md`).

### Fixed
- Fixed silent student client startup exit in `src/smartsolver/app.py` where `window.show()` and `app.exec()` had been nested inside `except InstanceAlreadyRunningError:`.
- Reduced `BotWorkerThread` idle queue polling wakeups from 20/sec (`0.05s`) to 4/sec (`0.25s`) in `src/smartsolver/worker.py`.
