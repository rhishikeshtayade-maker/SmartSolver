"""Desktop HTTPS Remote Access Client for backend-enforced permissions and live revalidation."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import threading
import time
from typing import Any
from urllib.parse import urlparse

import httpx


ENV_SMARTSOLVER_BACKEND_URL = "SMARTSOLVER_BACKEND_URL"
ENV_SUPABASE_ANON_KEY = "SMARTSOLVER_SUPABASE_ANON_KEY"
MAX_CLIENT_OFFLINE_LEASE_S = 60.0

SUPABASE_EDGE_ROUTE_MAP = {
    "/api/v1/student/auth/register": "/functions/v1/student-auth/register",
    "/api/v1/student/auth/login": "/functions/v1/student-auth/login",
    "/api/v1/student/auth/refresh": "/functions/v1/student-auth/refresh",
    "/api/v1/student/subscription/renew-upi": "/functions/v1/student-auth/renew-upi",
    "/api/v1/student/auth/logout": "/functions/v1/student-license/logout",
    "/api/v1/student/status": "/functions/v1/student-license/status",
    "/api/v1/student/subscription/submit-upi": "/functions/v1/student-license/submit-upi",
    "/api/v1/student/request-id-change": "/functions/v1/student-license/request-id-change",
    "/api/v1/student/authorize-operation": "/functions/v1/student-license/authorize-operation",
    "/api/v1/student/heartbeat": "/functions/v1/student-license/heartbeat",
}


def is_supabase_url(url: str) -> bool:
    host = (urlparse((url or "").strip()).hostname or "").lower()
    return host.endswith(".supabase.co") or host.endswith(".supabase.in")


def validate_backend_url(url: str, *, allow_local_http: bool = False) -> tuple[bool, str]:
    """Enforce HTTPS for remote SmartSolver access-control backends."""
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        return True, ""
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return False, "Backend URL must not include credentials, query parameters, or fragments."
    if scheme == "https" and host:
        return True, cleaned
    if allow_local_http and scheme == "http" and host in ("127.0.0.1", "localhost", "testserver"):
        return True, cleaned
    return False, "Backend URL must use HTTPS (e.g. https://YOUR_PROJECT_REF.supabase.co)."


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    reason_code: str = "ok"
    detail: str = ""
    effective_status: str = ""
    permissions: dict[str, bool] = field(
        default_factory=lambda: {"single_mcq": False, "auto_mcq": False, "single_coding": False}
    )
    from_offline_lease: bool = False
    student: dict[str, Any] = field(default_factory=dict)


class RemoteAccessClient:
    """Backend-authoritative access control & telemetry client for SmartSolver Desktop."""

    def __init__(
        self,
        backend_url: str = "",
        *,
        auth_token: str = "",
        refresh_token: str = "",
        supabase_anon_key: str = "",
        use_supabase_edge: bool | None = None,
        http_client: Any = None,
        timeout_s: float = 6.0,
        allow_local_http: bool = False,
        max_lease_ttl_s: float = MAX_CLIENT_OFFLINE_LEASE_S,
    ) -> None:
        ok, norm_or_err = validate_backend_url(backend_url, allow_local_http=allow_local_http)
        if not ok:
            raise ValueError(norm_or_err)
        self._base_url = norm_or_err
        self._auth_token = (auth_token or "").strip()
        self._refresh_token = (refresh_token or "").strip()
        self._last_device_id: str = ""
        self._supabase_anon_key = (supabase_anon_key or os.environ.get(ENV_SUPABASE_ANON_KEY, "")).strip()
        self._use_supabase_edge = bool(use_supabase_edge) if use_supabase_edge is not None else (
            is_supabase_url(norm_or_err) or bool(self._supabase_anon_key)
        )
        self._http_client = http_client
        self._pooled_client: httpx.Client | None = None
        self._pool_lock = threading.Lock()
        self._timeout_s = timeout_s
        self._allow_local_http = allow_local_http
        self._max_lease_ttl_s = max(1.0, min(float(max_lease_ttl_s), MAX_CLIENT_OFFLINE_LEASE_S))
        self._lease_expires_mono: float = 0.0
        self._lease_token: str = ""
        self._lease_device_id: str = ""
        self._lease_nxtwave_id: str = ""
        self._cached_permissions: dict[str, bool] = {}
        self._last_effective_status: str = ""
        self._revoked_or_suspended: bool = False
        self._last_student_profile: dict[str, Any] = {}

    @property
    def is_configured(self) -> bool:
        return bool(self._base_url)

    @property
    def has_token(self) -> bool:
        return bool(self._auth_token)

    @property
    def backend_url(self) -> str:
        return self._base_url

    @property
    def auth_token(self) -> str:
        return self._auth_token

    @property
    def refresh_token(self) -> str:
        return self._refresh_token

    @property
    def last_student_profile(self) -> dict[str, Any]:
        return dict(self._last_student_profile)

    def configure(self, backend_url: str, *, auth_token: str | None = None) -> None:
        ok, norm_or_err = validate_backend_url(backend_url, allow_local_http=self._allow_local_http)
        if not ok:
            raise ValueError(norm_or_err)
        if norm_or_err != self._base_url:
            self.invalidate_lease(mark_denied=True)
            self._last_student_profile = {}
            self._last_effective_status = ""
        self._base_url = norm_or_err
        if auth_token is not None:
            cleaned_tok = auth_token.strip()
            if cleaned_tok != self._auth_token:
                self.invalidate_lease(mark_denied=True)
                self._last_student_profile = {}
                self._last_effective_status = ""
            self._auth_token = cleaned_tok

    def set_token(self, token: str) -> None:
        cleaned_tok = (token or "").strip()
        if cleaned_tok != self._auth_token:
            self.invalidate_lease(mark_denied=True)
            self._last_student_profile = {}
            self._last_effective_status = ""
        self._auth_token = cleaned_tok

    def invalidate_lease(self, *, mark_denied: bool = False) -> None:
        """Immediately erase any cached offline authorization lease."""
        self._lease_expires_mono = 0.0
        self._lease_token = ""
        self._lease_device_id = ""
        self._lease_nxtwave_id = ""
        self._cached_permissions = {}
        if mark_denied:
            self._revoked_or_suspended = True

    def logout(self) -> tuple[bool, str]:
        """Revoke active backend session if reachable and wipe all client tokens/leases."""
        ok = True
        msg = "Signed out locally."
        if self.is_configured and self._auth_token:
            try:
                code, _ = self._request("POST", "/api/v1/student/auth/logout", {})
                if code == 200:
                    msg = "Signed out and revoked backend session token."
            except Exception as exc:
                ok = False
                msg = f"Signed out locally (backend unreachable: {exc})."
        self._auth_token = ""
        self._refresh_token = ""
        self._last_device_id = ""
        self._last_student_profile = {}
        self._last_effective_status = ""
        self.invalidate_lease(mark_denied=True)
        return ok, msg

    def _resolve_path(self, path: str) -> str:
        if self._use_supabase_edge or is_supabase_url(self._base_url):
            return SUPABASE_EDGE_ROUTE_MAP.get(path, path)
        return path

    def close(self) -> None:
        """Close the persistent HTTPS connection pool cleanly on shutdown."""
        with self._pool_lock:
            if self._pooled_client is not None:
                try:
                    self._pooled_client.close()
                except Exception:
                    pass
                self._pooled_client = None

    def _get_pooled_client(self) -> httpx.Client:
        with self._pool_lock:
            if self._pooled_client is None or self._pooled_client.is_closed:
                self._pooled_client = httpx.Client(
                    timeout=httpx.Timeout(self._timeout_s, connect=min(4.0, self._timeout_s)),
                    verify=True,
                    limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
                )
            return self._pooled_client

    def _request(
        self,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
        *,
        _retry_on_401: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self._supabase_anon_key:
            headers["apikey"] = self._supabase_anon_key
        if self._auth_token:
            headers["Authorization"] = f"Bearer {self._auth_token}"

        resolved_path = self._resolve_path(path)
        if self._http_client is not None:
            url = resolved_path if self._base_url in ("", "http://testserver", "https://testserver") else f"{self._base_url}{resolved_path}"
            resp = self._http_client.request(method, url, json=json_body, headers=headers)
        else:
            url = f"{self._base_url}{resolved_path}"
            resp = self._get_pooled_client().request(method, url, json=json_body, headers=headers)

        if (
            int(resp.status_code) == 401
            and _retry_on_401
            and self._refresh_token
            and self._last_device_id
            and path
            not in (
                "/api/v1/student/auth/login",
                "/api/v1/student/auth/register",
                "/api/v1/student/auth/refresh",
                "/api/v1/student/auth/logout",
                "/api/v1/student/subscription/renew-upi",
            )
        ):
            ref_ok, _ = self.refresh_session(self._last_device_id)
            if ref_ok:
                return self._request(method, path, json_body, _retry_on_401=False)

        try:
            data = resp.json()
            if not isinstance(data, dict):
                data = {"detail": str(data)}
        except Exception:
            data = {"detail": getattr(resp, "text", f"HTTP {resp.status_code}")}
        return int(resp.status_code), data

    def register_student(
        self,
        *,
        student_name: str,
        email: str,
        password: str,
        nxtwave_student_id: str,
        device_id: str,
        device_label: str = "Windows Desktop",
        upi_txn_ref: str = "",
    ) -> tuple[bool, str, dict[str, Any]]:
        if not self.is_configured:
            return False, "Backend URL is not configured.", {}
        try:
            code, data = self._request(
                "POST",
                "/api/v1/student/auth/register",
                {
                    "student_name": student_name.strip(),
                    "email": email.strip(),
                    "password": password,
                    "nxtwave_student_id": nxtwave_student_id.strip(),
                    "device_id": device_id.strip(),
                    "device_label": device_label,
                    "upi_txn_ref": upi_txn_ref.strip(),
                },
            )
        except Exception as exc:
            return False, f"Network error during registration: {exc}", {}

        if code in (200, 201) and data.get("access_token"):
            self.invalidate_lease(mark_denied=False)
            self._auth_token = str(data["access_token"])
            self._refresh_token = str(data.get("refresh_token") or "")
            self._last_device_id = device_id.strip()
            self._revoked_or_suspended = False
            self._last_student_profile = dict(data.get("student") or {})
            self._cached_permissions = dict(data.get("permissions") or {})
            return True, "Registered successfully (pending ₹100/month UPI approval).", data
        return False, str(data.get("detail") or f"Registration failed (HTTP {code})."), data

    def login_student(
        self,
        *,
        email: str,
        password: str,
        device_id: str,
        nxtwave_student_id: str = "",
        device_label: str = "Windows Desktop",
    ) -> tuple[bool, str, dict[str, Any]]:
        if not self.is_configured:
            return False, "Backend URL is not configured.", {}
        try:
            code, data = self._request(
                "POST",
                "/api/v1/student/auth/login",
                {
                    "email": email.strip(),
                    "password": password,
                    "device_id": device_id.strip(),
                    "device_label": device_label,
                    "nxtwave_student_id": nxtwave_student_id.strip(),
                },
            )
        except Exception as exc:
            return False, f"Network error during login: {exc}", {}

        if code == 200 and data.get("access_token"):
            self.invalidate_lease(mark_denied=False)
            self._auth_token = str(data["access_token"])
            self._refresh_token = str(data.get("refresh_token") or "")
            self._last_device_id = device_id.strip()
            self._revoked_or_suspended = False
            self._last_student_profile = dict(data.get("student") or {})
            self._cached_permissions = dict(data.get("permissions") or {})
            return True, "Signed in successfully.", data
        self.invalidate_lease(mark_denied=(code == 403))
        if isinstance(data.get("student"), dict):
            self._last_student_profile = dict(data["student"])
            self._last_effective_status = str(data.get("effective_status") or self._last_student_profile.get("effective_status") or "")
        return False, str(data.get("detail") or f"Login rejected (HTTP {code})."), data

    def refresh_session(self, device_id: str) -> tuple[bool, str]:
        """Exchange an active refresh_token for a new short-lived student access JWT."""
        if not self.is_configured or not self._refresh_token:
            return False, "No refresh token available."
        try:
            code, data = self._request(
                "POST",
                "/api/v1/student/auth/refresh",
                {"refresh_token": self._refresh_token, "device_id": device_id.strip()},
            )
        except Exception as exc:
            return False, f"Session refresh failed: {exc}"
        if code == 200 and data.get("access_token"):
            self._auth_token = str(data["access_token"])
            if data.get("refresh_token"):
                self._refresh_token = str(data["refresh_token"])
            return True, "Session refreshed."
        self.invalidate_lease(mark_denied=(code in (401, 403)))
        return False, str(data.get("detail") or f"Session refresh rejected (HTTP {code}).")

    def submit_upi_payment(self, upi_txn_ref: str, months: int = 1) -> tuple[bool, str]:
        if not self.is_configured or not self._auth_token:
            return False, "Sign in to your student account first."
        try:
            code, data = self._request(
                "POST",
                "/api/v1/student/subscription/submit-upi",
                {"upi_txn_ref": upi_txn_ref.strip(), "months": int(months)},
            )
        except Exception as exc:
            return False, f"Failed to submit UPI reference: {exc}"
        if code == 200:
            return True, f"Submitted ₹{data.get('amount_inr', 100)} UPI reference (pending admin approval)."
        return False, str(data.get("detail") or f"UPI submission rejected (HTTP {code}).")

    def submit_renewal_upi(
        self,
        *,
        email: str,
        password: str,
        device_id: str,
        upi_txn_ref: str,
        months: int = 1,
    ) -> tuple[bool, str]:
        if not self.is_configured:
            return False, "Backend URL is not configured."
        try:
            code, data = self._request(
                "POST",
                "/api/v1/student/subscription/renew-upi",
                {
                    "email": email.strip(),
                    "password": password,
                    "device_id": device_id.strip(),
                    "upi_txn_ref": upi_txn_ref.strip(),
                    "months": int(months),
                },
            )
        except Exception as exc:
            return False, f"Failed to submit renewal UPI reference: {exc}"
        if code == 200:
            return True, str(data.get("detail") or f"Submitted ₹{data.get('amount_inr', 100)} renewal UPI reference.")
        return False, str(data.get("detail") or f"Renewal submission rejected (HTTP {code}).")

    def request_id_change(self, new_nxtwave_student_id: str, reason: str) -> tuple[bool, str]:
        if not self.is_configured or not self._auth_token:
            return False, "Sign in to your student account first."
        try:
            code, data = self._request(
                "POST",
                "/api/v1/student/request-id-change",
                {"new_nxtwave_student_id": new_nxtwave_student_id.strip(), "reason": reason.strip()},
            )
        except Exception as exc:
            return False, f"Failed to submit ID change request: {exc}"
        if code == 200:
            return True, f"ID change request to '{data.get('pending_nxtwave_student_id')}' sent for admin approval."
        return False, str(data.get("detail") or f"Request rejected (HTTP {code}).")

    def fetch_status(self) -> AccessDecision:
        if not self.is_configured:
            return AccessDecision(allowed=False, reason_code="unconfigured", detail="BACKEND NOT CONFIGURED.")
        if not self._auth_token:
            return AccessDecision(allowed=False, reason_code="unauthenticated", detail="Student login required.")
        try:
            code, data = self._request("GET", "/api/v1/student/status")
        except Exception as exc:
            return AccessDecision(allowed=False, reason_code="network_error", detail=f"Status check failed: {exc}")
        if code != 200:
            self.invalidate_lease(mark_denied=(code in (401, 403)))
            student_err = dict(data.get("student") or {})
            eff_err = str(data.get("effective_status") or student_err.get("effective_status") or "")
            if eff_err:
                self._last_student_profile = student_err
                self._last_effective_status = eff_err
                self._revoked_or_suspended = eff_err in ("suspended", "revoked", "expired")
            return AccessDecision(
                allowed=False,
                reason_code=str(data.get("reason_code") or f"http_{code}"),
                detail=str(data.get("detail") or f"Status rejected (HTTP {code})."),
                effective_status=eff_err,
                permissions=dict(data.get("permissions") or {}),
                student=student_err,
            )
        student = dict(data.get("student") or {})
        perms = dict(data.get("permissions") or {})
        eff = str(student.get("effective_status") or "")
        self._last_student_profile = student
        self._last_effective_status = eff
        self._cached_permissions = perms
        self._revoked_or_suspended = eff in ("suspended", "revoked", "expired")
        return AccessDecision(
            allowed=(eff == "active"),
            reason_code="ok" if eff == "active" else eff,
            detail="Active" if eff == "active" else f"Subscription status: {eff}",
            effective_status=eff,
            permissions=perms,
            student=student,
        )

    def authorize_operation(
        self,
        feature_key: str,
        *,
        device_id: str,
        nxtwave_student_id: str = "",
        detail: str = "",
    ) -> AccessDecision:
        """Authoritative pre-operation backend permission & license check."""
        if not self.is_configured:
            return AccessDecision(allowed=False, reason_code="unconfigured", detail="BACKEND NOT CONFIGURED.")
        if not self._auth_token:
            if self._last_effective_status == "expired":
                return AccessDecision(
                    allowed=False,
                    reason_code="subscription_expired",
                    effective_status="expired",
                    detail="Subscription expired; manual ₹100 UPI renewal required.",
                )
            return AccessDecision(allowed=False, reason_code="unauthenticated", detail="Student authentication required.")
        norm_nxt = nxtwave_student_id.strip().upper()
        norm_dev = device_id.strip()
        if norm_dev:
            self._last_device_id = norm_dev
        if not norm_nxt:
            self.invalidate_lease(mark_denied=True)
            return AccessDecision(
                allowed=False,
                reason_code="nxtwave_id_required",
                detail="Verified NxtWave Student ID is required before automation (fail-closed).",
            )

        try:
            code, data = self._request(
                "POST",
                "/api/v1/student/authorize-operation",
                {
                    "feature_key": feature_key,
                    "device_id": norm_dev,
                    "nxtwave_student_id": norm_nxt,
                    "detail": detail[:200],
                },
            )
        except Exception as exc:
            # Strict bounded offline fallback ONLY if a non-revoked short lease matches active student, device, and signed lease token
            if (
                not self._revoked_or_suspended
                and bool(self._lease_token)
                and time.monotonic() < self._lease_expires_mono
                and self._lease_device_id == norm_dev
                and self._lease_nxtwave_id == norm_nxt
                and bool(self._cached_permissions.get(feature_key))
            ):
                return AccessDecision(
                    allowed=True,
                    reason_code="offline_short_lease",
                    detail="Authorized under short-lived offline lease.",
                    effective_status=self._last_effective_status,
                    permissions=dict(self._cached_permissions),
                    from_offline_lease=True,
                )
            self.invalidate_lease()
            return AccessDecision(
                allowed=False,
                reason_code="backend_unreachable",
                detail=f"Unable to verify authorization with backend: {exc}",
            )

        if code == 200 and data.get("allowed"):
            server_ttl = float(data.get("lease_ttl_seconds") or self._max_lease_ttl_s)
            effective_ttl = max(1.0, min(server_ttl, self._max_lease_ttl_s))
            self._lease_token = str(data.get("lease_token") or "")
            self._lease_device_id = norm_dev
            self._lease_nxtwave_id = norm_nxt
            self._lease_expires_mono = time.monotonic() + effective_ttl if self._lease_token else 0.0
            self._cached_permissions = dict(data.get("permissions") or {})
            self._last_effective_status = str(data.get("effective_status") or "active")
            self._revoked_or_suspended = False
            return AccessDecision(
                allowed=True,
                reason_code="ok",
                detail="Authorized",
                effective_status=self._last_effective_status,
                permissions=dict(self._cached_permissions),
            )

        # Any denial (401/403/429/etc.) MUST wipe cached leases immediately!
        self.invalidate_lease(mark_denied=(code in (401, 403)))
        return AccessDecision(
            allowed=False,
            reason_code=f"http_{code}",
            detail=str(data.get("detail") or f"Authorization denied by backend (HTTP {code})."),
        )

    def heartbeat(
        self,
        *,
        active_feature: str,
        device_id: str,
        nxtwave_student_id: str = "",
        detail: str = "",
    ) -> AccessDecision:
        """Periodic active-automation revalidation; returns allowed=False if suspended/disabled mid-run."""
        if not self.is_configured or not self._auth_token:
            self.invalidate_lease(mark_denied=True)
            return AccessDecision(allowed=False, reason_code="unauthenticated", detail="Backend session missing.")
        norm_dev = device_id.strip()
        norm_nxt = nxtwave_student_id.strip().upper()
        if active_feature != "idle" and not norm_nxt:
            self.invalidate_lease(mark_denied=True)
            return AccessDecision(
                allowed=False,
                reason_code="nxtwave_id_required",
                detail="Verified NxtWave Student ID is required during active automation (fail-closed).",
            )
        try:
            code, data = self._request(
                "POST",
                "/api/v1/student/heartbeat",
                {
                    "active_feature": active_feature,
                    "device_id": norm_dev,
                    "nxtwave_student_id": norm_nxt,
                    "detail": detail[:200],
                },
            )
        except Exception as exc:
            if (
                not self._revoked_or_suspended
                and bool(self._lease_token)
                and time.monotonic() < self._lease_expires_mono
                and self._lease_device_id == norm_dev
                and (not norm_nxt or self._lease_nxtwave_id == norm_nxt)
                and (active_feature == "idle" or bool(self._cached_permissions.get(active_feature)))
            ):
                return AccessDecision(
                    allowed=True,
                    reason_code="offline_short_lease",
                    detail="Heartbeat delayed; short-lived lease still valid.",
                    effective_status=self._last_effective_status,
                    permissions=dict(self._cached_permissions),
                    from_offline_lease=True,
                )
            self.invalidate_lease()
            return AccessDecision(
                allowed=False,
                reason_code="lease_expired",
                detail=f"Authorization lease expired and backend unreachable: {exc}",
            )

        if code == 200 and data.get("authorized") and not data.get("stop_immediately"):
            server_ttl = float(data.get("lease_ttl_seconds") or self._max_lease_ttl_s)
            effective_ttl = max(1.0, min(server_ttl, self._max_lease_ttl_s))
            self._lease_token = str(data.get("lease_token") or "")
            self._lease_device_id = norm_dev
            if norm_nxt:
                self._lease_nxtwave_id = norm_nxt
            self._lease_expires_mono = time.monotonic() + effective_ttl if self._lease_token else 0.0
            self._cached_permissions = dict(data.get("permissions") or {})
            self._last_effective_status = str(data.get("effective_status") or "active")
            self._revoked_or_suspended = False
            return AccessDecision(
                allowed=True,
                reason_code="ok",
                detail="Authorized",
                effective_status=self._last_effective_status,
                permissions=dict(self._cached_permissions),
            )

        self.invalidate_lease(mark_denied=True)
        reason_code = str(data.get("reason_code") or f"http_{code}")
        detail_msg = str(data.get("detail") or "Access revoked or suspended by administrator.")
        return AccessDecision(
            allowed=False,
            reason_code=reason_code,
            detail=detail_msg,
            effective_status=str(data.get("effective_status") or "suspended"),
            permissions=dict(data.get("permissions") or {}),
        )
