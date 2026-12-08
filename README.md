# CCBP SmartSolver

An open-source Windows desktop coding assistant built with **PySide6**, **Playwright**, **ACE editor integration**, and **DPAPI-encrypted local secret storage**.

---

## Overview

CCBP SmartSolver separates a responsive PySide6 desktop interface from an isolated `QThread` Playwright browser worker and a configurable HTTPS control-plane client. Local secrets (such as your Gemini API key and session tokens) are encrypted on Windows using the Windows Data Protection API (DPAPI).

## Features

- **MCQ & Auto MCQ:** Single-question solving and continuous Auto MCQ loop with portal state detection.
- **Coding Automation:** Single Coding solve, **native ACE editor insertion** via Playwright keyboard typing (without modifying the Windows clipboard), Auto Submit, and Auto Fix.
- **System-Wide Shortcuts:** Customizable global Win32 hotkeys (`shortcuts.py`), including an emergency stop shortcut.
- **Windows DPAPI Storage:** Local encryption (`DpapiSecretProtector`) for Gemini API keys (`AIza...`), session tokens, and device identity binding.
- **Rotating Crash Diagnostics:** Automatic logging to `%LOCALAPPDATA%\SmartSolver\logs\student-client.log` with `sys.excepthook`, `threading.excepthook`, Qt message handler, and secret redaction (`sanitize_log_message`).
- **Fail-Closed Student Build Mode:** Enforces HTTPS backend URL validation and device binding when packaged for end users.

## Architecture

- **GUI Layer (`PySide6`):** `src/smartsolver/ui/main_window.py`, `dashboard_view.py`, `settings_view.py`, `logs_view.py`, `shortcuts_view.py`.
- **Worker Thread (`BotWorkerThread`):** `src/smartsolver/worker.py` — consumes `WorkerCommand` items from a `queue.Queue` and emits Qt signals back to the UI.
- **Browser & Solvers:** `src/smartsolver/browser/{portal,mcq_dom,coding_nav,editor_dom}.py` and `src/smartsolver/solvers/{classifier,mcq,coding}.py`.
- **AI & Config:** `src/smartsolver/ai/{gemini,parsers}.py` and `src/smartsolver/config.py`.
- **HTTPS Control-Plane Client:** `src/smartsolver/access_client.py` — pooled `httpx.Client` for configurable `/student-auth/*` and `/student-license/*` HTTPS endpoints.

## Screenshots

| Dashboard | Configuration | Shortcuts |
| --- | --- | --- |
| ![Dashboard](screenshots/dashboard.png) | ![Configuration](screenshots/configuration.png) | ![Shortcuts](screenshots/shortcuts.png) |

## Installation (Windows Release ZIP)

1. Download and extract `SmartSolver-OpenSource-Windows.zip` to a permanent folder (for example `C:\SmartSolver`).
2. Double-click **`Install SmartSolver.bat`** (creates `.venv`, installs dependencies, installs Playwright Chromium, and creates the `CCBP SmartSolver` Desktop shortcut).
3. Launch via the **`CCBP SmartSolver`** Desktop shortcut or **`Launch SmartSolver.bat`**.

See [STUDENT_INSTALLATION_GUIDE.md](STUDENT_INSTALLATION_GUIDE.md) for full end-user instructions.

## Development Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[solver,dev]"
python -m playwright install chromium
$env:PYTHONPATH = "src"
python -m smartsolver.app
```

## Configuration

- Copy `.env.example` to `.env` only for local development overrides; never commit `.env` or `user_config.json`.
- Inside the app **Settings** tab, configure your **Backend HTTPS URL** (if using a remote control plane) and your **Gemini API Key** (`AIza...`).

## Testing

```powershell
$env:PYTHONPATH = "src"
python -m compileall -q src scripts tests
python -m pytest -q
```

Build the clean Windows distribution archive:

```powershell
python scripts/build_opensource_release.py
```

## Troubleshooting

- Inspect rotating crash logs at `%LOCALAPPDATA%\SmartSolver\logs\student-client.log`.
- If the Desktop shortcut breaks after moving the installation folder, run **`Repair SmartSolver Desktop Shortcut.bat`**.

## Contributing

Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), and review [SECURITY.md](SECURITY.md) before reporting vulnerabilities.

## License

Licensed under the **Apache License 2.0** ([LICENSE](LICENSE)). Third-party attributions are listed in [NOTICE](NOTICE).
