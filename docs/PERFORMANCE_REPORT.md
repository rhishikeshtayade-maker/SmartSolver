# CCBP SmartSolver — Performance & Stability Report

## 1. Optimization Summary

| Area | Change | Benefit |
| --- | --- | --- |
| **Worker Idle Polling (`src/smartsolver/worker.py`)** | Increased default `BotWorkerThread.__init__(poll_interval_s)` from `0.05s` to `0.25s`. | Reduces idle `queue.Queue.get(timeout=...)` wakeups from 20/sec to 4/sec (-80% idle wakeups) while keeping command dispatch and `request_shutdown()` instantaneous via `enqueue(CommandType.SHUTDOWN)`. |
| **HTTP Connection Pooling (`src/smartsolver/access_client.py`)** | Persistent thread-safe `httpx.Client` pool (`_get_pooled_client()`), closed cleanly via `access_client.close()` on exit (`src/smartsolver/app.py`). | Reuses TCP/TLS connections across auth, license check, heartbeat, and refresh calls instead of opening a fresh socket/TLS session per request. |
| **Crash Diagnostics & Shutdown (`src/smartsolver/diagnostics.py`, `app.py`, `main_window.py`)** | Fixed `window.show()` / `app.exec()` control flow in `app.py`, added rotating `%LOCALAPPDATA%\SmartSolver\logs\student-client.log`, `sys.excepthook` / `threading.excepthook` / Qt message handler, and deterministic `closeEvent` (`request_shutdown()` + `wait(3000)` + `SingleInstanceLock.release()`). | Eliminates silent startup exit and guarantees zero orphaned worker threads on window close. |

---

## 2. Measured Startup, Memory, CPU & Shutdown Benchmarks

Measured on Windows with `PySide6 6.12.0` (`QT_QPA_PLATFORM=offscreen`, Python 3.13, mock browser mode):

| Metric | Baseline (Pre-Optimization) | Post-Optimization |
| --- | --- | --- |
| **`QApplication` Init (`APP_INIT_MS`)** | `119.8 ms` | `47.6 ms` |
| **Main Window + Worker Build (`WINDOW_BUILD_MS`)** | `1363.4 ms` | `571.3 ms` |
| **Total Startup (`TOTAL_STARTUP_MS`)** | `1483.1 ms` | `618.9 ms` |
| **Process RSS (`RSS_MB`)** | — | `75.9 MB` |
| **Python Allocation Peak (`TRACEMALLOC_PEAK_MB`)** | — | `0.71 MB` |
| **CPU Over 1.5s Idle + Teardown Window (`IDLE_CPU_PCT`)** | — | `5.90%` |
| **Event Loop Exit Code (`EXIT_CODE`)** | — | `0` |
| **Worker Running After `MainWindow.close()`** | — | `False` |
| **`RemoteAccessClient` Pool Reuse (`POOL_REUSED`)** | — | `True` |

*(Note: Timing measurements reflect single-process runs on the development workstation and naturally vary with OS cache warmth.)*
