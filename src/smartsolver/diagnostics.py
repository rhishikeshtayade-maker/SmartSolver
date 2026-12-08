"""Crash diagnostics, exception hooks, and secret-redacted logging for SmartSolver Desktop."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import traceback
from typing import Any

_REDACT_PATTERNS = (
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.I), "Bearer [REDACTED]"),
    (re.compile(r"AIza[0-9A-Za-z\-_]{10,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)(password|refresh_token|access_token|secret)\s*[:=]\s*['\"]?[^\s,'\"]+"), r"\1=[REDACTED]"),
)

_INSTALLED = False


def redact_secrets(text: str) -> str:
    out = text or ""
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def default_client_log_path() -> Path:
    local_app = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local_app:
        log_dir = Path(local_app) / "SmartSolver" / "logs"
    else:
        log_dir = Path(tempfile.gettempdir()) / "SmartSolver" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / "student-client.log"


def get_client_logger() -> logging.Logger:
    logger = logging.getLogger("smartsolver.client")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        log_path = default_client_log_path()
        handler = RotatingFileHandler(log_path, maxBytes=1_048_576, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    return logger


def install_crash_diagnostics() -> logging.Logger:
    """Install global Python, threading, and Qt message/exception logging once."""
    global _INSTALLED
    logger = get_client_logger()
    if _INSTALLED:
        return logger
    _INSTALLED = True

    def _sys_excepthook(exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        tb_str = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
        logger.critical("Unhandled Python exception:\n%s", redact_secrets(tb_str))

    def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
        tb_str = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        tname = args.thread.name if args.thread else "unknown"
        logger.critical("Unhandled thread exception (%s):\n%s", tname, redact_secrets(tb_str))

    sys.excepthook = _sys_excepthook
    threading.excepthook = _thread_excepthook

    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        def _qt_handler(mode: QtMsgType, _ctx: Any, message: str) -> None:
            if mode in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                logger.error("Qt error: %s", redact_secrets(message))
            elif mode == QtMsgType.QtWarningMsg:
                logger.warning("Qt warning: %s", redact_secrets(message))

        qInstallMessageHandler(_qt_handler)
    except Exception:
        pass

    return logger
