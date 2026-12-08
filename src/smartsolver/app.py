"""Application entrypoint for CCBP SmartSolver PySide6 UI."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from smartsolver.access_client import RemoteAccessClient
from smartsolver.ai.gemini import GeminiClient, GeminiConfig
from smartsolver.build_mode import resolve_build_policy
from smartsolver.config import default_config_path, load_local_config
from smartsolver.dry_run import is_process_dry_run, lock_process_dry_run
from smartsolver.instance_lock import InstanceAlreadyRunningError, SingleInstanceLock
from smartsolver.state import AppState, CommandType, ConnectionState, McqMode
from smartsolver.ui.main_window import MainWindow
from smartsolver.worker import BotWorkerThread


def load_stylesheet() -> str:
    qss_path = Path(__file__).resolve().parent / "ui" / "theme.qss"
    return qss_path.read_text(encoding="utf-8")


def create_application(argv: list[str] | None = None) -> QApplication:
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("CCBP SmartSolver")
    app.setFont(QFont("Segoe UI", 10))
    app.setStyleSheet(load_stylesheet())
    return app


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="CCBP SmartSolver Desktop UI")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Enable real Playwright browser mode (default is mock UI shell mode).",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Force mock browser mode.",
    )
    parser.add_argument(
        "--student-prod",
        action="store_true",
        help="Run in fail-closed distributed student build mode (mandatory HTTPS backend enforcement).",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Run in local development build mode.",
    )
    parser.add_argument(
        "--backend-url",
        default="",
        help="Override HTTPS control-plane URL.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Run in test/diagnostic dry-run mode while preserving Auto Submit and manual submission behavior.",
    )
    parser.add_argument(
        "--config-file",
        default="",
        help="Optional explicit user_config.json path for isolated installation/process config.",
    )
    return parser.parse_args(argv)


def build_main_window(
    live: bool = False,
    config_file: Path | None = None,
    *,
    student_prod: bool | None = None,
    backend_url_override: str = "",
    dry_run: bool = False,
    enforce_instance_lock: bool = False,
) -> MainWindow:
    """Create MainWindow with unified configuration loading for dev and fail-closed student builds."""
    cfg_path = config_file or default_config_path()
    instance_lock: SingleInstanceLock | None = None
    if enforce_instance_lock:
        instance_lock = SingleInstanceLock(cfg_path)
        instance_lock.acquire()

    try:
        cfg = load_local_config(config_file=cfg_path)
        policy = resolve_build_policy(student_prod=student_prod)
        effective_dry_run = bool(dry_run or is_process_dry_run())

        effective_backend_url = (
            backend_url_override.strip()
            or cfg.backend_url.strip()
            or policy.default_backend_url
        )

        restored_mcq_mode = McqMode.AUTO if cfg.mcq_mode == McqMode.AUTO.value else McqMode.SINGLE
        access_client = None
        backend_url_error = ""
        if effective_backend_url:
            try:
                access_client = RemoteAccessClient(
                    effective_backend_url,
                    auth_token=cfg.auth_token if cfg.device_identity_valid else "",
                    refresh_token=cfg.refresh_token if cfg.device_identity_valid else "",
                    allow_local_http=(not policy.enforce_remote_access),
                )
            except ValueError as exc:
                backend_url_error = str(exc)

        initial_block_reason = cfg.device_identity_error or backend_url_error
        if not initial_block_reason and policy.enforce_remote_access and not effective_backend_url:
            initial_block_reason = "BACKEND NOT CONFIGURED (Fail-Closed — configure HTTPS backend & sign in)"
        initial_state = AppState(
            user_name=cfg.user_name or "Demo User",
            machine_id=cfg.machine_id,
            has_api_key=cfg.has_api_key,
            gemini_state=ConnectionState.CONNECTED if cfg.has_api_key else ConnectionState.DISCONNECTED,
            cloud_state=(
                ConnectionState.BLOCKED
                if (
                    not cfg.device_identity_valid
                    or (policy.enforce_remote_access and (backend_url_error or not effective_backend_url or not cfg.auth_token))
                )
                else (ConnectionState.CONNECTED if (effective_backend_url and cfg.auth_token) else ConnectionState.DISABLED)
            ),
            build_mode=policy.build_mode,
            enforce_remote_access=policy.enforce_remote_access,
            dry_run=effective_dry_run,
            device_identity_valid=cfg.device_identity_valid,
            device_identity_error=cfg.device_identity_error,
            backend_url="" if backend_url_error else effective_backend_url,
            student_authenticated=bool(cfg.auth_token) and cfg.device_identity_valid and not backend_url_error,
            student_email=cfg.student_email,
            nxtwave_student_id=cfg.nxtwave_student_id,
            access_block_reason=initial_block_reason,
            mcq_mode=restored_mcq_mode,
            solved_count=0,
            lifetime_solved_count=cfg.solved_count,
        )
        gemini = GeminiClient(GeminiConfig(api_key=cfg.api_key))
        worker = BotWorkerThread(
            initial_state=initial_state,
            use_mock_browser=not live,
            gemini_client=gemini,
            config_file=cfg_path,
            access_client=access_client,
            enforce_remote_access=policy.enforce_remote_access,
            allow_local_http_backend=(not policy.enforce_remote_access),
            dry_run=effective_dry_run,
        )
        if access_client is not None and access_client.has_token and cfg.device_identity_valid:
            worker.enqueue(CommandType.REFRESH_ACCESS_STATUS)
        return MainWindow(worker=worker, config_file=cfg_path, instance_lock=instance_lock)
    except Exception:
        if instance_lock is not None:
            instance_lock.release()
        raise


def main(argv: list[str] | None = None) -> int:
    _, remaining = argparse.ArgumentParser(add_help=False).parse_known_args(
        argv if argv is not None else sys.argv[1:]
    )
    parsed = parse_args(argv if argv is not None else sys.argv[1:])

    if parsed.dry_run:
        lock_process_dry_run()

    student_prod_flag: bool | None = True if parsed.student_prod else (False if parsed.dev else None)
    live_mode = bool(parsed.live and not parsed.mock)
    cfg_override = Path(parsed.config_file).expanduser().resolve() if parsed.config_file.strip() else None

    app = create_application([sys.argv[0], *remaining])
    try:
        window = build_main_window(
            live=live_mode,
            config_file=cfg_override,
            student_prod=student_prod_flag,
            backend_url_override=parsed.backend_url,
            dry_run=bool(parsed.dry_run),
            enforce_instance_lock=True,
        )
    except InstanceAlreadyRunningError as exc:
        from PySide6.QtWidgets import QMessageBox

        print(f"[ERROR] {exc}", file=sys.stderr)
        QMessageBox.warning(None, "SmartSolver Already Running", str(exc))
        return 2
    window.show()
    rc = app.exec()
    if hasattr(window, "_worker") and getattr(window._worker, "_access_client", None) is not None:
        try:
            window._worker._access_client.close()
        except Exception:
            pass
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
