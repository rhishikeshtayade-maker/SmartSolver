# CCBP SmartSolver — Open-Source Architecture & Security Audit

**Project:** `CCBP SmartSolver` (Open-Source Desktop Repository)  
**License Target:** Apache License 2.0 (`LICENSE`, `NOTICE`)  
**Audit Scope:** Full codebase architecture, PySide6 desktop runtime, worker threading, browser automation, AI integration, licensing/authentication control plane, packaging, Git history, and dependency licenses.

---

## 1. Repository & Module Architecture

| Layer | Key Modules | Responsibility |
| --- | --- | --- |
| **Desktop Entrypoints** | `src/smartsolver/app.py`, `src/smartsolver/student_app.py`, `src/smartsolver/demo_app.py` | Application bootstrap, build-mode resolution (`student_prod` vs `dev` vs `demo`), single-instance lock, rotating crash diagnostics. |
| **Diagnostics & Safety** | `src/smartsolver/diagnostics.py`, `src/smartsolver/instance_lock.py`, `src/smartsolver/dry_run.py`, `src/smartsolver/state.py` | Rotating `%LOCALAPPDATA%\SmartSolver\logs\student-client.log`, `sys.excepthook` / `threading.excepthook` / Qt message handler, secret redaction (`sanitize_log_message`), single-instance lock, fail-closed state machine. |
| **Desktop UI (`PySide6`)** | `src/smartsolver/ui/main_window.py`, `dashboard_view.py`, `settings_view.py`, `logs_view.py`, `shortcuts_view.py`, `shortcut_dialog.py`, `widgets.py`, `theme.qss` | Charcoal & muted-green desktop interface, system-wide Win32 hotkeys (`shortcuts.py`), non-blocking signal/slot updates. |
| **Worker Isolation (`QThread`)** | `src/smartsolver/worker.py` | Dedicated `BotWorkerThread` with `queue.Queue` inbox isolating synchronous Playwright & HTTP operations from the Qt GUI thread. |
| **Browser & Solvers** | `src/smartsolver/browser/{portal,mcq_dom,coding_nav,editor_dom}.py`, `src/smartsolver/solvers/{classifier,mcq,coding}.py` | Portal status detection, MCQ option resolution, Auto MCQ, Single Coding, ACE native keyboard insertion (without clipboard overwrite), Auto Submit / Auto Fix. |
| **AI & Config** | `src/smartsolver/ai/{gemini,parsers}.py`, `src/smartsolver/config.py` | Gemini API client (`AIza...` user-supplied key), Windows DPAPI `DpapiSecretProtector` for `api_key_dpapi`, `auth_token_dpapi`, `refresh_token_dpapi`, plus device origin binding. |
| **Remote Access Client** | `src/smartsolver/access_client.py` | Thread-safe persistent `httpx.Client` connection pool, HTTPS validation, Supabase Edge Function route mapping (`student-auth`, `student-license`), token refresh, heartbeat, logout. |
| **Self-Hosted / Supabase Backend** | `src/smartsolver/backend/*`, `supabase/functions/*`, `supabase/migrations/*`, `scripts/provision_supabase.py` | FastAPI reference backend + SQLite/PostgreSQL migrations + Supabase Edge Functions (`student-auth`, `student-license`, `admin-auth`, `admin-api`). **Excluded from student/public binary packages.** |
| **Packaging & Release** | `scripts/build_student_package.py`, `scripts/build_student_client_package.py`, `scripts/build_demo_package.py` | Student-only & demo ZIP packagers with allowlist + forbidden-token + secret-regex verification. |

---

## 2. Stability & Performance Findings

1. **Silent Startup Crash (Resolved in `app.py`):** Previously `window.show()` and `app.exec()` sat inside `except InstanceAlreadyRunningError:` after `return 2`, causing silent immediate exit on clean launch. Fixed so main window displays and enters `app.exec()`.
2. **Crash Diagnostics (Implemented in `diagnostics.py`):** Installed rotating file logger (`%LOCALAPPDATA%\SmartSolver\logs\student-client.log`), `sys.excepthook`, `threading.excepthook`, and Qt `qInstallMessageHandler` with secret redaction.
3. **Worker Idle Wakeups (`worker.py`):** `BotWorkerThread.__init__` defaults `poll_interval_s` to `0.05` (20 wakeups/sec while idle in `self._commands.get(timeout=self._poll_interval_s)`). Because commands and `request_shutdown()` push immediately onto `self._commands`, increasing the default idle poll interval (e.g., `0.25s`) reduces idle wakeups by ~5x without adding command latency.
4. **HTTP Connection Reuse (`access_client.py`):** Persistent `httpx.Client` pool (`_get_pooled_client()`) and cleanup (`access_client.close()` on exit) avoid repeated TLS handshakes for auth/license/heartbeat calls.
5. **Clean Shutdown (`main_window.py`):** `closeEvent` unregisters global shortcuts, removes the native event filter, calls `self._worker.request_shutdown()` + `self._worker.wait(3000)`, and releases `SingleInstanceLock`.

---

## 3. Security & Git History Audit

- **Git History Scan (`git rev-list --all` across commits `7c2d88a`, `d712684`, `44cf329`):**
  - All `AIza...` matches reside exclusively in `tests/` as synthetic test fixtures (e.g., `AIzaSyDummyTestKey1234567890`, `AIzaSyTestSecretKey12345`, `AIzaSyLEGACY_SECRET_12345`).
  - Zero private keys, zero JWTs, zero PostgreSQL connection strings with embedded passwords, and zero `SUPABASE_SERVICE_ROLE_KEY` or `STUDENT_JWT_SECRET` values were found in Git history or the working tree (`src/`, `scripts/`, `deploy/`, `supabase/`, `docs/`).
- **Sensitive Runtime Artifacts (`.gitignore` Verified):**
  - `data/smartsolver_control.db*`, `live_stderr.log`, and `dist/*.zip` are present locally for development/testing and are confirmed ignored by `.gitignore` (`git check-ignore -v`).
- **Public vs. Private Service Boundary:**
  - **Public / Open Source:** Desktop PySide6 client, solvers, browser DOM automation, DPAPI config, `.env.example`, Supabase schema/functions as self-hostable reference templates, packaging scripts, and automated tests.
  - **Private / Operator-Only (Never Distributed in Student Releases or Repo):** Production `.env` files, `SUPABASE_SERVICE_ROLE_KEY`, `STUDENT_JWT_SECRET`, `ADMIN_JWT_SECRET`, PostgreSQL login passwords, Super Admin password hashes, `data/*.db`, and `scripts/provision_supabase.py` execution outputs.
  - **Important Trust-Boundary Note:** In a single Supabase project, Edge Functions share project-level environment secrets (`SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`); operator deployments must enforce strict least-privilege database roles and separate admin workflows.
  - **Live Backend Status:** Live Supabase deployment has **not** yet been executed or verified against a hosted project (`supabase` and `deno` CLIs are not installed in this environment); live cloud verification remains a documented pre-production step.

---

## 4. Dependency & Licensing Audit (Verified via `importlib.metadata`)

| Package | Version | Upstream License | Open-Source Compatibility Notes |
| --- | --- | --- | --- |
| `PySide6` / `shiboken6` | `6.12.0` | `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only` | Dynamic linking in source/venv installs is compatible with Apache 2.0; any bundled binary distribution must preserve LGPL-3.0 notices and dynamic Qt libraries. |
| `httpx` / `httpcore` / `idna` | `0.28.1` / `1.0.9` / `3.20` | `BSD-3-Clause` | Permissive; compatible with Apache 2.0. |
| `anyio` / `h11` / `pyee` / `pydantic` / `PyJWT` / `fastapi` / `pytest` | Various | `MIT` | Permissive; compatible with Apache 2.0. |
| `playwright` | `1.63.0` | `Apache-2.0` | Same license family; compatible. |
| `certifi` | `2026.7.22` | `MPL-2.0` | Weak copyleft (file-level); compatible with Apache 2.0. |
| `greenlet` | `3.5.6` | `MIT AND PSF-2.0` | Permissive; compatible with Apache 2.0. |
| `starlette` / `uvicorn` | `1.10.0` / `0.54.0` | `BSD-3-Clause` | Permissive; compatible with Apache 2.0. |
| `pyinstaller` *(build tool only)* | `6.22.3` | `GPLv2-or-later with special exception` | Build/packaging tool; runtime source distribution does not require bundling GPL-only components. |

---

## 5. Remediation & Execution Plan (Phases 2–10)

1. **Worker Idle Optimization (Phase 2–3):** Tune `BotWorkerThread` idle `poll_interval_s` default (`0.05s -> 0.25s`), verify clean shutdown and startup/memory/idle-CPU benchmarks in `docs/PERFORMANCE_REPORT.md`.
2. **Windows Open-Source Installer & Packaging (Phase 4 & 9):** Create `scripts/build_opensource_release.py` to output `dist/SmartSolver-OpenSource-Windows.zip` with `Install SmartSolver.bat`, `Launch SmartSolver.bat`, `Repair SmartSolver Desktop Shortcut.bat`, `Remove SmartSolver Desktop Shortcut.bat`, `Uninstall SmartSolver.bat`, `STUDENT_INSTALLATION_GUIDE.md`, `LICENSE`, and `NOTICE` — leaving `SmartSolver-Demo.zip`, `SmartSolver-Student.zip`, and `SmartSolver-Student-Client.zip` untouched.
3. **Repository Hygiene, Licensing & Community Files (Phase 5–8):** Add `LICENSE`, `NOTICE`, root `.env.example`, full 13-section `README.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `CHANGELOG.md`, GitHub issue/PR templates, CI/release workflows, and automated hygiene/release tests.
4. **Full Verification & Release Report (Phase 10):** Run `compileall`, full `pytest -q`, clean-directory extraction/install/shortcut/launch/uninstall tests, archive secret scan, and write `docs/OPEN_SOURCE_RELEASE_REPORT.md`.
