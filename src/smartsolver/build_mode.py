"""Build mode resolution separating distributed fail-closed student builds from dev/test builds."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path

BUILD_MODE_DEV = "dev"
BUILD_MODE_STUDENT_PROD = "student_prod"
ENV_BUILD_MODE = "SMARTSOLVER_BUILD_MODE"
ENV_PRODUCTION_BACKEND_URL = "SMARTSOLVER_PRODUCTION_BACKEND_URL"


@dataclass(frozen=True)
class BuildPolicy:
    build_mode: str
    enforce_remote_access: bool
    default_backend_url: str


def _packaged_manifest_path() -> Path:
    return Path(__file__).resolve().parent / "student_build.json"


def resolve_build_policy(
    *,
    student_prod: bool | None = None,
    manifest_path: Path | None = None,
) -> BuildPolicy:
    """Determine build mode and mandatory remote enforcement policy.

    Precedence:
      1. Explicit `student_prod=True/False` argument (`--student-prod` / `--dev`).
      2. Packaged `student_build.json` alongside `smartsolver` package.
      3. `SMARTSOLVER_BUILD_MODE` (`student_prod` vs `dev`), defaulting to `dev` in repo source.
    """
    mpath = manifest_path or _packaged_manifest_path()
    manifest_data: dict[str, object] = {}
    if mpath.exists():
        try:
            loaded = json.loads(mpath.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                manifest_data = loaded
        except Exception:
            manifest_data = {}

    if student_prod is True:
        mode = BUILD_MODE_STUDENT_PROD
    elif student_prod is False:
        mode = BUILD_MODE_DEV
    elif str(manifest_data.get("build_mode", "")).strip().lower() == BUILD_MODE_STUDENT_PROD:
        mode = BUILD_MODE_STUDENT_PROD
    elif os.environ.get(ENV_BUILD_MODE, "").strip().lower() == BUILD_MODE_STUDENT_PROD:
        mode = BUILD_MODE_STUDENT_PROD
    else:
        mode = BUILD_MODE_DEV

    env_prod_url = os.environ.get(ENV_PRODUCTION_BACKEND_URL, "").strip()
    manifest_url = str(manifest_data.get("backend_url") or "").strip()
    default_url = env_prod_url or manifest_url
    return BuildPolicy(
        build_mode=mode,
        enforce_remote_access=(mode == BUILD_MODE_STUDENT_PROD),
        default_backend_url=default_url,
    )
