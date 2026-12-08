"""Local configuration, DPAPI secret encryption, machine fingerprinting, and origin tagging.

Reconstructed from `CCBP_SmartSolver.exe` (`bot.pyc` CPython 3.13 disassembly:
`get_machine_id` L49, `check_and_tag_origin` L56, `load_or_ask_config` L87,
`save_local_config` L114). Enhanced with Windows DPAPI encryption and atomic writes.
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
from typing import Any, Protocol

from smartsolver.shortcuts import DEFAULT_SHORTCUTS, sanitize_shortcut_map


ENV_GEMINI_API_KEY = "GEMINI_API_KEY"
DEFAULT_DATA_DIR_NAME = "NxtWave_Solver_Data"
DEFAULT_CONFIG_FILENAME = "user_config.json"
DEFAULT_ORIGIN_FILENAME = ".bot_origin_id"
VALID_MCQ_MODES = ("Single MCQ", "Auto MCQ")


def sanitize_mcq_mode(raw: object) -> str:
    val = str(raw).strip() if isinstance(raw, str) else ""
    return val if val in VALID_MCQ_MODES else "Single MCQ"


class SecureStorageError(RuntimeError):
    """Raised when Windows DPAPI encryption/decryption is unavailable or fails."""


class SecretProtector(Protocol):
    def encrypt(self, plaintext: str) -> str: ...
    def decrypt(self, token: str) -> str: ...


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


class DpapiSecretProtector:
    """Encrypts and decrypts secrets per-Windows-user via `CryptProtectData` / `CryptUnprotectData`."""

    CRYPTPROTECT_UI_FORBIDDEN = 0x1

    def encrypt(self, plaintext: str) -> str:
        if os.name != "nt":
            raise SecureStorageError("Windows DPAPI is not available on non-Windows platforms.")
        raw = plaintext.encode("utf-8")
        if not raw:
            return ""
        try:
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            buf = (ctypes.c_byte * len(raw))(*raw)
            in_blob = _DATA_BLOB(len(raw), buf)
            out_blob = _DATA_BLOB()
            ok = crypt32.CryptProtectData(
                ctypes.byref(in_blob),
                "CCBP_SmartSolver_API_Key",
                None,
                None,
                None,
                self.CRYPTPROTECT_UI_FORBIDDEN,
                ctypes.byref(out_blob),
            )
            if not ok:
                err = kernel32.GetLastError()
                raise SecureStorageError(f"Windows DPAPI CryptProtectData failed (error {err}).")
            try:
                encrypted_bytes = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            finally:
                kernel32.LocalFree(out_blob.pbData)
            return base64.b64encode(encrypted_bytes).decode("ascii")
        except SecureStorageError:
            raise
        except Exception as exc:
            raise SecureStorageError(f"Windows DPAPI encryption failed: {exc}") from exc

    def decrypt(self, token: str) -> str:
        if os.name != "nt":
            raise SecureStorageError("Windows DPAPI is not available on non-Windows platforms.")
        if not token:
            return ""
        try:
            raw = base64.b64decode(token.encode("ascii"))
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            buf = (ctypes.c_byte * len(raw))(*raw)
            in_blob = _DATA_BLOB(len(raw), buf)
            out_blob = _DATA_BLOB()
            ok = crypt32.CryptUnprotectData(
                ctypes.byref(in_blob),
                None,
                None,
                None,
                None,
                self.CRYPTPROTECT_UI_FORBIDDEN,
                ctypes.byref(out_blob),
            )
            if not ok:
                err = kernel32.GetLastError()
                raise SecureStorageError(f"Windows DPAPI CryptUnprotectData failed (error {err}).")
            try:
                decrypted_bytes = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            finally:
                kernel32.LocalFree(out_blob.pbData)
            return decrypted_bytes.decode("utf-8")
        except SecureStorageError:
            raise
        except Exception as exc:
            raise SecureStorageError(f"Windows DPAPI decryption failed: {exc}") from exc


@dataclass(frozen=True)
class DeviceIdentityStatus:
    """DPAPI-protected random installation device identity verification result."""

    valid: bool
    device_id: str
    device_auth_id: str
    fingerprint: str
    reason: str = ""


@dataclass
class LocalConfig:
    """Persisted and runtime-resolved local user configuration."""

    user_name: str = ""
    api_key: str = ""
    machine_id: str = ""
    solved_count: int = 0
    shared_from: str = "Direct / Original"
    api_key_source: str = "none"  # "env" | "dpapi" | "none"
    mcq_mode: str = "Single MCQ"
    shortcuts: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_SHORTCUTS))
    global_shortcuts_enabled: bool = True
    backend_url: str = ""
    student_email: str = ""
    nxtwave_student_id: str = ""
    auth_token: str = ""
    refresh_token: str = ""
    device_identity_valid: bool = True
    device_identity_error: str = ""
    device_identity_fp: str = ""

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key.strip())


def resolve_install_root(install_root: Path | None = None) -> Path:
    """Return canonical root directory of this SmartSolver installation."""
    if install_root is not None:
        return install_root.resolve()
    env_dir = os.environ.get("SMARTSOLVER_INSTALL_DIR", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    return Path(__file__).resolve().parents[2]


def installation_key(install_root: Path | None = None) -> str:
    """Deterministic filesystem-safe key isolating configs per installation location."""
    anchor = str(resolve_install_root(install_root)).lower().encode("utf-8")
    return f"inst_{hashlib.sha256(anchor).hexdigest()[:12]}"


def default_data_dir() -> Path:
    """Return `SMARTSOLVER_DATA_DIR`, `%LOCALAPPDATA%\\NxtWave_Solver_Data`, or user dir."""
    override = os.environ.get("SMARTSOLVER_DATA_DIR", "").strip()
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / DEFAULT_DATA_DIR_NAME


def default_installation_dir(install_root: Path | None = None, base_data_dir: Path | None = None) -> Path:
    """Return per-installation isolated data dir (never collides with legacy root data)."""
    root = base_data_dir or default_data_dir()
    return root / "installations" / installation_key(install_root)


def default_config_path(install_root: Path | None = None) -> Path:
    """Canonical per-installation configuration file path."""
    return default_installation_dir(install_root) / DEFAULT_CONFIG_FILENAME


def default_device_identity_path(
    config_file: Path | None = None,
    install_root: Path | None = None,
) -> Path:
    """Return path to DPAPI-sealed random installation device identity."""
    if config_file is not None:
        return config_file.parent / ".device_identity.json"
    return default_installation_dir(install_root) / ".device_identity.json"


def student_profile_key(nxtwave_student_id: str = "", student_email: str = "") -> str:
    """Return a filesystem-safe deterministic isolation key for a student account."""
    nxt = re.sub(r"[^A-Za-z0-9_-]", "", (nxtwave_student_id or "").strip().upper())
    eml = (student_email or "").strip().lower()
    if not nxt and not eml:
        return "local_dev"
    digest = hashlib.sha256(f"{nxt}|{eml}".encode("utf-8")).hexdigest()[:10]
    prefix = nxt[:24] if nxt else "stu"
    return f"student_{prefix}_{digest}"


def student_data_dir(
    nxtwave_student_id: str = "",
    student_email: str = "",
    base_dir: Path | None = None,
) -> Path:
    """Return an isolated per-student data directory beneath `base_dir`."""
    root = base_dir or default_data_dir()
    return root / "profiles" / student_profile_key(nxtwave_student_id, student_email)


def student_chrome_profile_dir(
    nxtwave_student_id: str = "",
    student_email: str = "",
    base_dir: Path | None = None,
) -> Path:
    """Return an isolated Playwright browser `user_data_dir` bound strictly to one student."""
    return student_data_dir(nxtwave_student_id, student_email, base_dir=base_dir) / "chrome_profile"


def _install_anchor_hash(install_root: Path | None = None) -> str:
    return hashlib.sha256(str(resolve_install_root(install_root)).lower().encode("utf-8")).hexdigest()


def load_or_create_device_identity(
    identity_file: Path | None = None,
    *,
    install_root: Path | None = None,
    protector: SecretProtector | None = None,
    expected_fingerprint: str = "",
    allow_create: bool = True,
) -> DeviceIdentityStatus:
    """Load and verify DPAPI-sealed CSPRNG installation identity, or create one once on clean install.

    Fails closed if the identity file is missing when expected, corrupted, copied from another
    Windows user/PC (DPAPI decrypt failure), or copied from another installation directory.
    """
    target = identity_file or default_device_identity_path(install_root=install_root)
    sec = protector or DpapiSecretProtector()
    anchor = _install_anchor_hash(install_root)

    fallback_target: Path | None = None
    if identity_file is None and not expected_fingerprint:
        fallback_target = (
            Path(tempfile.gettempdir())
            / DEFAULT_DATA_DIR_NAME
            / "installations"
            / installation_key(install_root)
            / ".device_identity.json"
        )
        if not target.exists() and fallback_target.exists():
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
            except PermissionError:
                target = fallback_target

    if target.exists():
        try:
            target.read_text(encoding="utf-8")
        except PermissionError:
            if fallback_target is not None:
                target = fallback_target

    if target.exists():
        try:
            wrapper = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return DeviceIdentityStatus(
                valid=False,
                device_id="",
                device_auth_id="",
                fingerprint="",
                reason="Corrupted installation device identity file (fail-closed).",
            )
        if not isinstance(wrapper, dict) or wrapper.get("version") != 1:
            return DeviceIdentityStatus(
                valid=False,
                device_id="",
                device_auth_id="",
                fingerprint="",
                reason="Invalid installation device identity schema (fail-closed).",
            )
        blob = str(wrapper.get("identity_dpapi") or "").strip()
        if not blob:
            return DeviceIdentityStatus(
                valid=False,
                device_id="",
                device_auth_id="",
                fingerprint="",
                reason="Empty DPAPI installation device identity (fail-closed).",
            )
        try:
            inner = json.loads(sec.decrypt(blob))
        except Exception:
            return DeviceIdentityStatus(
                valid=False,
                device_id="",
                device_auth_id="",
                fingerprint="",
                reason="DPAPI device identity decryption failed (copied/corrupted/unauthorized PC; fail-closed).",
            )
        if not isinstance(inner, dict):
            return DeviceIdentityStatus(
                valid=False,
                device_id="",
                device_auth_id="",
                fingerprint="",
                reason="Malformed encrypted device identity payload (fail-closed).",
            )
        dev_id = str(inner.get("device_id") or "").strip().upper()
        dev_secret = str(inner.get("device_secret") or "").strip()
        stored_anchor = str(inner.get("install_anchor") or "").strip()
        if len(dev_id) != 12 or len(dev_secret) < 32:
            return DeviceIdentityStatus(
                valid=False,
                device_id="",
                device_auth_id="",
                fingerprint="",
                reason="Invalid random device credentials inside DPAPI identity (fail-closed).",
            )
        if stored_anchor != anchor:
            return DeviceIdentityStatus(
                valid=False,
                device_id="",
                device_auth_id="",
                fingerprint="",
                reason="Copied installation device identity detected (installation path mismatch; fail-closed).",
            )
        fp = hashlib.sha256(f"{dev_id}:{dev_secret}".encode("utf-8")).hexdigest()[:24]
        if expected_fingerprint and fp != expected_fingerprint:
            return DeviceIdentityStatus(
                valid=False,
                device_id="",
                device_auth_id="",
                fingerprint="",
                reason="Device identity fingerprint mismatch with bound configuration (fail-closed).",
            )
        return DeviceIdentityStatus(
            valid=True,
            device_id=dev_id,
            device_auth_id=f"INST-{dev_id}-{fp[:16]}",
            fingerprint=fp,
        )

    if not allow_create or expected_fingerprint:
        return DeviceIdentityStatus(
            valid=False,
            device_id="",
            device_auth_id="",
            fingerprint="",
            reason="Missing DPAPI installation device identity for existing bound account (fail-closed).",
        )

    dev_id = secrets.token_hex(6).upper()
    dev_secret = secrets.token_hex(32)
    fp = hashlib.sha256(f"{dev_id}:{dev_secret}".encode("utf-8")).hexdigest()[:24]
    payload = {
        "device_id": dev_id,
        "device_secret": dev_secret,
        "install_anchor": anchor,
    }
    try:
        encrypted = sec.encrypt(json.dumps(payload))
        try:
            _atomic_write_json(target, {"version": 1, "identity_dpapi": encrypted})
        except PermissionError:
            if fallback_target is not None:
                _atomic_write_json(fallback_target, {"version": 1, "identity_dpapi": encrypted})
            else:
                raise
    except SecureStorageError as exc:
        return DeviceIdentityStatus(
            valid=False,
            device_id="",
            device_auth_id="",
            fingerprint="",
            reason=f"DPAPI installation device identity unavailable: {exc}",
        )
    except Exception as exc:
        return DeviceIdentityStatus(
            valid=False,
            device_id="",
            device_auth_id="",
            fingerprint="",
            reason=f"Failed to persist DPAPI installation device identity: {exc}",
        )
    return DeviceIdentityStatus(
        valid=True,
        device_id=dev_id,
        device_auth_id=f"INST-{dev_id}-{fp[:16]}",
        fingerprint=fp,
    )


def get_machine_id(
    identity_file: Path | None = None,
    *,
    install_root: Path | None = None,
    protector: SecretProtector | None = None,
) -> str:
    """Return DPAPI-protected CSPRNG 12-char installation ID (never hostname, username, or MAC)."""
    status = load_or_create_device_identity(
        identity_file=identity_file,
        install_root=install_root,
        protector=protector,
    )
    return status.device_id if status.valid else ""


def check_and_tag_origin(
    my_id: str,
    entered_name: str,
    origin_file: Path | None = None,
) -> str:
    """Reconstructed `bot.py:56` — reads or creates hidden `.bot_origin_id` file."""
    target = origin_file or (default_data_dir() / DEFAULT_ORIGIN_FILENAME)
    try:
        if target.exists():
            with target.open("r", encoding="utf-8") as f:
                data = json.load(f)
            orig_id = str(data.get("machine_id", ""))
            orig_name = str(data.get("user_name", "Unknown"))
            if orig_id and orig_id != my_id:
                return f"Shared by {orig_name} ({orig_id})"
            return "Original Owner"

        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as f:
            json.dump({"machine_id": my_id, "user_name": entered_name}, f)
        try:
            if os.name == "nt":
                ctypes.windll.kernel32.SetFileAttributesW(str(target), 2)
        except Exception:
            pass
        return "Original Owner"
    except Exception:
        return "Original Owner"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON via temp file + fsync + `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_cfg_", suffix=".json", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def _read_raw_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_local_config(
    config_file: Path | None = None,
    origin_file: Path | None = None,
    prefer_env_key: bool = True,
    protector: SecretProtector | None = None,
    install_root: Path | None = None,
) -> LocalConfig:
    """Load configuration from `user_config.json` (DPAPI-encrypted key) and optional env var."""
    cfg_path = config_file or default_config_path(install_root=install_root)
    sec = protector or DpapiSecretProtector()

    data = _read_raw_json(cfg_path)
    expected_fp = str(data.get("device_identity_fp") or "").strip()
    has_prior_bound_config = bool(
        expected_fp or data.get("auth_token_dpapi") or str(data.get("student_email") or "").strip()
    )
    id_file = default_device_identity_path(
        config_file=cfg_path if config_file is not None else None,
        install_root=install_root,
    )
    dev_status = load_or_create_device_identity(
        identity_file=id_file,
        install_root=install_root,
        protector=sec,
        expected_fingerprint=expected_fp,
        allow_create=(not has_prior_bound_config),
    )
    machine_id = dev_status.device_auth_id if dev_status.valid else ""
    origin_check_id = dev_status.device_id if dev_status.valid else "__INVALID_DEVICE__"
    migrated_legacy = False
    if "coding_mode" in data:
        data.pop("coding_mode", None)
        migrated_legacy = True
    if isinstance(data.get("shortcuts"), dict) and "switch_coding_mode" in data["shortcuts"]:
        cleaned_sc = dict(data["shortcuts"])
        cleaned_sc.pop("switch_coding_mode", None)
        data["shortcuts"] = sanitize_shortcut_map(cleaned_sc)
        migrated_legacy = True
    if migrated_legacy and cfg_path.exists():
        try:
            _atomic_write_json(cfg_path, data)
        except Exception:
            pass
    user_name = str(data.get("user_name", "")).strip()
    try:
        solved_count = int(data.get("solved_count", 0))
    except Exception:
        solved_count = 0

    raw_shortcuts = data.get("shortcuts")
    global_shortcuts_enabled = (
        data["global_shortcuts_enabled"]
        if isinstance(data.get("global_shortcuts_enabled"), bool)
        else True
    )

    stored_key = ""
    dpapi_blob = str(data.get("api_key_dpapi", "")).strip()
    if dpapi_blob:
        try:
            stored_key = sec.decrypt(dpapi_blob).strip()
        except SecureStorageError:
            stored_key = ""

    env_key = os.environ.get(ENV_GEMINI_API_KEY, "").strip()
    if prefer_env_key and env_key:
        api_key = env_key
        key_source = "env"
    elif stored_key:
        api_key = stored_key
        key_source = "dpapi"
    elif env_key:
        api_key = env_key
        key_source = "env"
    else:
        api_key = ""
        key_source = "none"

    stored_auth_token = ""
    auth_dpapi_blob = str(data.get("auth_token_dpapi", "")).strip()
    if auth_dpapi_blob:
        try:
            stored_auth_token = sec.decrypt(auth_dpapi_blob).strip()
        except SecureStorageError:
            stored_auth_token = ""

    stored_refresh_token = ""
    refresh_dpapi_blob = str(data.get("refresh_token_dpapi", "")).strip()
    if refresh_dpapi_blob:
        try:
            stored_refresh_token = sec.decrypt(refresh_dpapi_blob).strip()
        except SecureStorageError:
            stored_refresh_token = ""

    env_backend_url = os.environ.get("SMARTSOLVER_BACKEND_URL", "").strip()
    backend_url = str(data.get("backend_url") or env_backend_url).strip()

    shared_from = check_and_tag_origin(
        origin_check_id,
        user_name or "Unknown",
        origin_file=origin_file or (cfg_path.parent / DEFAULT_ORIGIN_FILENAME),
    )

    student_email = str(data.get("student_email", "")).strip()
    nxtwave_student_id = str(data.get("nxtwave_student_id", "")).strip().upper()

    # Fail closed if this config folder was copied from another machine (cross-PC bot clone)
    # OR if DPAPI installation device identity is missing, corrupted, or copied.
    if shared_from.startswith("Shared by") or not dev_status.valid:
        stored_auth_token = ""
        stored_refresh_token = ""
        student_email = ""
        nxtwave_student_id = ""
        if key_source == "dpapi":
            api_key = ""
            key_source = "none"

    return LocalConfig(
        user_name=user_name,
        api_key=api_key,
        machine_id=machine_id,
        solved_count=solved_count,
        shared_from=shared_from,
        api_key_source=key_source,
        mcq_mode=sanitize_mcq_mode(data.get("mcq_mode")),
        shortcuts=sanitize_shortcut_map(raw_shortcuts),
        global_shortcuts_enabled=global_shortcuts_enabled,
        backend_url=backend_url,
        student_email=student_email,
        nxtwave_student_id=nxtwave_student_id,
        auth_token=stored_auth_token,
        refresh_token=stored_refresh_token,
        device_identity_valid=dev_status.valid,
        device_identity_error=dev_status.reason,
        device_identity_fp=dev_status.fingerprint if dev_status.valid else "",
    )


def save_local_config(
    config: LocalConfig,
    config_file: Path | None = None,
    protector: SecretProtector | None = None,
    install_root: Path | None = None,
) -> bool:
    """Persist full config atomically. Encrypts `api_key` with DPAPI; never writes plaintext."""
    cfg_path = config_file or default_config_path(install_root=install_root)
    sec = protector or DpapiSecretProtector()

    existing = _read_raw_json(cfg_path)
    existing.pop("api_key", None)  # Ensure plaintext key is never retained
    existing.pop("auth_token", None)  # Never persist plaintext bearer token
    existing.pop("refresh_token", None)  # Never persist plaintext refresh token
    existing.pop("coding_mode", None)  # Obsolete coding mode removed

    if config.api_key.strip():
        existing["api_key_dpapi"] = sec.encrypt(config.api_key.strip())
    else:
        existing.pop("api_key_dpapi", None)

    if config.auth_token.strip():
        existing["auth_token_dpapi"] = sec.encrypt(config.auth_token.strip())
    else:
        existing.pop("auth_token_dpapi", None)

    if config.refresh_token.strip():
        existing["refresh_token_dpapi"] = sec.encrypt(config.refresh_token.strip())
    else:
        existing.pop("refresh_token_dpapi", None)

    id_file = default_device_identity_path(
        config_file=cfg_path if config_file is not None else None,
        install_root=install_root,
    )
    dev_status = load_or_create_device_identity(
        identity_file=id_file,
        install_root=install_root,
        protector=sec,
    )

    existing["user_name"] = config.user_name
    existing["machine_id"] = dev_status.device_auth_id if dev_status.valid else config.machine_id
    if dev_status.valid:
        existing["device_identity_fp"] = dev_status.fingerprint
    existing["solved_count"] = int(config.solved_count)
    existing["mcq_mode"] = sanitize_mcq_mode(config.mcq_mode)
    existing["shortcuts"] = sanitize_shortcut_map(config.shortcuts)
    existing["global_shortcuts_enabled"] = bool(config.global_shortcuts_enabled)
    existing["backend_url"] = config.backend_url.strip()
    existing["student_email"] = config.student_email.strip()
    existing["nxtwave_student_id"] = config.nxtwave_student_id.strip().upper()

    _atomic_write_json(cfg_path, existing)
    return True


def update_config_fields(
    config_file: Path | None = None,
    protector: SecretProtector | None = None,
    *,
    api_key: str | None = None,
    user_name: str | None = None,
    solved_count: int | None = None,
    mcq_mode: str | None = None,
    shortcuts: dict[str, str] | None = None,
    global_shortcuts_enabled: bool | None = None,
    backend_url: str | None = None,
    student_email: str | None = None,
    nxtwave_student_id: str | None = None,
    auth_token: str | None = None,
    refresh_token: str | None = None,
    install_root: Path | None = None,
) -> None:
    """Atomically update specific config fields while preserving all other stored fields."""
    cfg_path = config_file or default_config_path(install_root=install_root)
    sec = protector or DpapiSecretProtector()

    payload = _read_raw_json(cfg_path)
    payload.pop("api_key", None)  # Never store plaintext key
    payload.pop("auth_token", None)
    payload.pop("refresh_token", None)
    payload.pop("coding_mode", None)  # Obsolete coding mode removed

    if api_key is not None:
        cleaned_key = api_key.strip()
        if cleaned_key:
            payload["api_key_dpapi"] = sec.encrypt(cleaned_key)
        else:
            payload.pop("api_key_dpapi", None)

    if auth_token is not None:
        cleaned_tok = auth_token.strip()
        if cleaned_tok:
            payload["auth_token_dpapi"] = sec.encrypt(cleaned_tok)
        else:
            payload.pop("auth_token_dpapi", None)

    if refresh_token is not None:
        cleaned_rtok = refresh_token.strip()
        if cleaned_rtok:
            payload["refresh_token_dpapi"] = sec.encrypt(cleaned_rtok)
        else:
            payload.pop("refresh_token_dpapi", None)

    if user_name is not None:
        payload["user_name"] = user_name
    if solved_count is not None:
        payload["solved_count"] = int(solved_count)
    if mcq_mode is not None:
        payload["mcq_mode"] = sanitize_mcq_mode(mcq_mode)
    if shortcuts is not None:
        payload["shortcuts"] = sanitize_shortcut_map(shortcuts)
    if global_shortcuts_enabled is not None:
        payload["global_shortcuts_enabled"] = bool(global_shortcuts_enabled)
    if backend_url is not None:
        payload["backend_url"] = backend_url.strip()
    if student_email is not None:
        payload["student_email"] = student_email.strip()
    if nxtwave_student_id is not None:
        payload["nxtwave_student_id"] = nxtwave_student_id.strip().upper()

    id_file = default_device_identity_path(
        config_file=cfg_path if config_file is not None else None,
        install_root=install_root,
    )
    dev_status = load_or_create_device_identity(
        identity_file=id_file,
        install_root=install_root,
        protector=sec,
        expected_fingerprint=str(payload.get("device_identity_fp") or ""),
    )
    if dev_status.valid:
        payload["machine_id"] = dev_status.device_auth_id
        payload["device_identity_fp"] = dev_status.fingerprint

    _atomic_write_json(cfg_path, payload)
