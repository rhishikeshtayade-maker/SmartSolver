"""Non-blocking test/diagnostic dry-run mode indicator for SmartSolver.

Marks process/worker/browser execution with `--dry-run` telemetry and UI badges
while preserving Auto Submit and manual submission behavior unchanged.
"""

from __future__ import annotations

from contextlib import contextmanager
import threading
from typing import Any, Iterator


DRY_RUN_BANNER_TEXT = "DRY RUN — DIAGNOSTIC MODE"

_PROCESS_DRY_RUN_LOCKED = False
_WORKER_DRY_RUN_TLS = threading.local()


def lock_process_dry_run() -> None:
    """Enable test/diagnostic dry-run indicator for this OS process (`--dry-run`)."""
    global _PROCESS_DRY_RUN_LOCKED
    _PROCESS_DRY_RUN_LOCKED = True


def is_process_dry_run() -> bool:
    return bool(_PROCESS_DRY_RUN_LOCKED)


def set_worker_dry_run(enabled: bool) -> None:
    _WORKER_DRY_RUN_TLS.enabled = bool(enabled)


def is_worker_dry_run() -> bool:
    return bool(getattr(_WORKER_DRY_RUN_TLS, "enabled", False))


@contextmanager
def dry_run_scope(enabled: bool) -> Iterator[None]:
    """Bind thread-local dry-run diagnostic indicator for the lifetime of a worker turn."""
    prev = is_worker_dry_run()
    set_worker_dry_run(bool(enabled or prev))
    try:
        yield
    finally:
        set_worker_dry_run(prev)


def tag_dry_run_target(target: Any, enabled: bool = True) -> None:
    """Attach a diagnostic dry-run marker onto a browser context or page object."""
    if target is None or not enabled:
        return
    try:
        setattr(target, "_smartsolver_dry_run", True)
    except Exception:
        pass
    try:
        pages = getattr(target, "pages", None)
        if pages:
            for p in pages:
                try:
                    setattr(p, "_smartsolver_dry_run", True)
                except Exception:
                    pass
    except Exception:
        pass


def is_dry_run_active(tab: Any = None, *, dry_run_flag: bool = False) -> bool:
    """Return True if test/diagnostic dry-run mode is active via CLI latch, worker TLS, flag, or tab tag."""
    if dry_run_flag or is_process_dry_run() or is_worker_dry_run():
        return True
    if tab is not None:
        try:
            if getattr(tab, "_smartsolver_dry_run", False):
                return True
        except Exception:
            pass
    return False
