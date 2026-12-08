"""Windows-specific regression tests for SingleInstanceLock PID reuse,
live process identity verification, simultaneous startup races, crash recovery,
corrupted metadata recovery, and normal exit release.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from smartsolver.instance_lock import (
    APP_LOCK_MARKER,
    InstanceAlreadyRunningError,
    ProcessIdentity,
    SingleInstanceLock,
    current_process_identity,
    inspect_process_identity,
    is_matching_smartsolver_owner,
    lock_path_for_config,
)


def _src_env() -> dict[str, str]:
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    return dict(os.environ, PYTHONPATH=src_dir)


def test_windows_process_identity_fields_and_svchost_pid_reuse_treated_as_stale(tmp_path, monkeypatch):
    ident = current_process_identity()
    assert ident.pid == os.getpid()
    assert ident.running is True
    assert ident.process_name
    assert ident.executable_path
    if os.name == "nt":
        assert ident.creation_time > 0
        assert ident.process_name.endswith(".exe")

    cfg = tmp_path / "install_a" / "user_config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    lk_path = lock_path_for_config(cfg)

    # Simulate stale lock from previous SmartSolver PID 24888 that Windows later reused for svchost.exe
    lk_path.write_text(
        json.dumps(
            {
                "pid": 24888,
                "creation_time": 134400000000000000,
                "process_name": "python.exe",
                "executable_path": ident.executable_path,
                "app_marker": APP_LOCK_MARKER,
                "nonce": "old-nonce-24888",
            }
        ),
        encoding="utf-8",
    )

    # Exact Windows symptom: OpenProcess gets ERROR_ACCESS_DENIED (5), Toolhelp reports svchost.exe for PID 24888
    orig_inspect = inspect_process_identity

    def _inspect_with_svchost(pid: int) -> ProcessIdentity:
        if pid == 24888:
            return ProcessIdentity(
                pid=pid,
                process_name="svchost.exe",
                executable_path="",
                creation_time=0,
                running=True,
                access_denied=True,
            )
        return orig_inspect(pid)

    monkeypatch.setattr("smartsolver.instance_lock.inspect_process_identity", _inspect_with_svchost)

    lock = SingleInstanceLock(cfg)
    lock.acquire()
    try:
        assert lock.stale_recovered is True
        assert lock.recovered_stale_pid == 24888
        assert "unrelated_protected_process" in lock.recovery_reason

        written = json.loads(lk_path.read_text(encoding="utf-8"))
        assert written["pid"] == os.getpid()
        assert written["creation_time"] == ident.creation_time
        assert written["process_name"] == ident.process_name
        assert written["executable_path"] == ident.executable_path
        assert written["app_marker"] == APP_LOCK_MARKER
    finally:
        lock.release()
    assert not lk_path.exists()


def test_real_unrelated_live_child_process_on_pid_reuse_classified_stale_and_never_killed(tmp_path):
    """Spawn a real unrelated child process; reuse its PID in stale lock with old creation_time.
    Lock must recover cleanly without touching or terminating the unrelated child process.
    """
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(15)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        real_proc = inspect_process_identity(unrelated.pid)
        assert real_proc.running is True

        cfg = tmp_path / "pid_reuse_cfg.json"
        lk_path = lock_path_for_config(cfg)
        lk_path.write_text(
            json.dumps(
                {
                    "pid": unrelated.pid,
                    # Different creation_time (and different process_name) proves PID was reused!
                    "creation_time": max(1, (real_proc.creation_time or 1000) - 999999),
                    "process_name": "svchost.exe",
                    "executable_path": r"c:\windows\system32\svchost.exe",
                    "app_marker": APP_LOCK_MARKER,
                    "nonce": "stale-nonce",
                }
            ),
            encoding="utf-8",
        )

        # Direct helper check
        matched, reason = is_matching_smartsolver_owner(json.loads(lk_path.read_text(encoding="utf-8")), real_proc)
        assert matched is False
        assert "mismatch" in reason

        # Acquire MUST classify as stale, recover, and leave unrelated child process alive
        lock = SingleInstanceLock(cfg)
        lock.acquire()
        try:
            assert lock.stale_recovered is True
            assert lock.recovered_stale_pid == unrelated.pid
            assert unrelated.poll() is None  # Unrelated process was NEVER terminated
        finally:
            lock.release()
        assert unrelated.poll() is None
    finally:
        unrelated.terminate()
        unrelated.wait(timeout=5)


def test_crashed_smartsolver_dead_pid_and_corrupted_lock_recover_cleanly(tmp_path):
    cfg = tmp_path / "crash_cfg.json"
    crash_script = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "from smartsolver.instance_lock import SingleInstanceLock\n"
        "lk = SingleInstanceLock(Path(sys.argv[1]))\n"
        "lk.acquire()\n"
        "os._exit(1)\n"  # Abrupt crash without calling release()
    )
    res = subprocess.run([sys.executable, "-c", crash_script, str(cfg)], env=_src_env(), capture_output=True, text=True)
    assert res.returncode == 1
    lk_path = lock_path_for_config(cfg)
    assert lk_path.exists()
    crashed_pid = json.loads(lk_path.read_text(encoding="utf-8"))["pid"]

    # Subsequent start recovers crashed process's stale lock cleanly
    lock = SingleInstanceLock(cfg)
    lock.acquire()
    try:
        assert lock.stale_recovered is True
        assert lock.recovered_stale_pid == crashed_pid
    finally:
        lock.release()
    assert not lk_path.exists()

    # Corrupted lock payloads (invalid JSON / non-dict JSON) recover cleanly
    for bad_payload in ("{truncated-json", "[]", json.dumps({"pid": "not-an-int"})):
        lk_path.write_text(bad_payload, encoding="utf-8")
        c_lock = SingleInstanceLock(cfg)
        c_lock.acquire()
        assert c_lock.stale_recovered is True
        c_lock.release()
        assert not lk_path.exists()


def test_live_smartsolver_lock_cannot_be_stolen_and_simultaneous_startup_race_allows_only_one(tmp_path):
    cfg_same = tmp_path / "inst_one" / "user_config.json"
    cfg_other = tmp_path / "inst_two" / "user_config.json"

    racer_code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from smartsolver.instance_lock import SingleInstanceLock, InstanceAlreadyRunningError\n"
        "lk = SingleInstanceLock(Path(sys.argv[1]))\n"
        "try:\n"
        "    lk.acquire()\n"
        "    print('WON', flush=True)\n"
        "    time.sleep(float(sys.argv[2]))\n"
        "    lk.release()\n"
        "    sys.exit(0)\n"
        "except InstanceAlreadyRunningError as exc:\n"
        "    print('BLOCKED:' + str(exc), flush=True)\n"
        "    sys.exit(2)\n"
    )

    # Launch 3 simultaneous startups targeting the EXACT same config file
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", racer_code, str(cfg_same), "1.2"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_src_env(),
        )
        for _ in range(3)
    ]

    # Wait a moment for contention, then also confirm an unrelated installation succeeds concurrently
    time.sleep(0.25)
    other_lock = SingleInstanceLock(cfg_other)
    other_lock.acquire()
    try:
        assert other_lock.lock_path.exists()
    finally:
        other_lock.release()

    outcomes = []
    for p in procs:
        out, _ = p.communicate(timeout=10)
        outcomes.append((p.returncode, out.strip()))

    winners = [o for o in outcomes if o[0] == 0 and o[1] == "WON"]
    blocked = [o for o in outcomes if o[0] == 2 and o[1].startswith("BLOCKED:")]
    assert len(winners) == 1
    assert len(blocked) == 2
    assert not lock_path_for_config(cfg_same).exists()
