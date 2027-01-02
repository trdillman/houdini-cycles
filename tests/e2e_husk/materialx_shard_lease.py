# SPDX-License-Identifier: Apache-2.0
"""Supervise one native shard under a fresh, scoped Blender Gate GPU lease."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/harness"))
from materialx_shard_containment import ContainedProcess


def broker(*args: str) -> dict:
    result = subprocess.run(["bgate", *args], capture_output=True, text=True,
                            timeout=30, check=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    return json.loads(result.stdout)


def active_lease(status: dict, session: str, pid: int) -> dict:
    if status.get("gate_enabled") is not True:
        raise RuntimeError("GPU lease gate is disabled")
    matches = [lease for lease in status.get("active", []) if lease.get("session") == session and
               lease.get("scope_pid") == pid and lease.get("owner_pid") == pid and
               lease.get("state") == "active" and lease.get("cls") == "shared"]
    if len(matches) != 1:
        raise RuntimeError("A unique active scoped shared GPU lease is required")
    lease = matches[0]
    now = time.time()
    if (not isinstance(lease.get("granted"), (int, float)) or
            not isinstance(lease.get("max_seconds"), (int, float)) or
            lease["granted"] + lease["max_seconds"] <= now + 90 or
            (lease.get("expires") is not None and lease["expires"] <= now + 90)):
        raise RuntimeError("GPU lease is too close to its expiry")
    return lease


def run_leased_shard(argv: list[str], log: Path, budget: int, session_prefix: str) -> dict:
    """Acquire a unique lease; abort our owned process tree if supervision fails.

    The caller must serialize its own GPU workloads. A fresh output directory and
    immutable input verification remain responsibilities of the shard worker.
    """
    if not argv or not 1 <= budget < 7200 or not session_prefix:
        raise ValueError("Invalid bounded shard or session")
    session = session_prefix + ":" + uuid.uuid4().hex
    pid = os.getpid()
    lease_id = None
    observations = []
    cleanup = {"attempted": False, "errors": []}
    result = None
    child = None
    contained = None
    started = time.monotonic()
    log = log.resolve()
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        # No-wait avoids leaving an unattended queued lease if this invocation
        # cannot run immediately. Broker output is recorded via subsequent status.
        subprocess.run(["bgate", "acquire", "--class", "shared", "--no-wait", "--session", session,
                        "--holder-pid", str(pid), "--scope-pid", str(pid), "--ttl", str(budget),
                        "--max-seconds", str(budget)], capture_output=True, text=True, timeout=30,
                       check=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        lease = active_lease(broker("status", "--json"), session, pid)
        lease_id = lease["id"]
        observations.append({"observed_at": time.time(), "lease": lease})
        with log.open("xb", buffering=0) as output:
            environment = os.environ.copy()
            environment.update(MATERIALX_SHARD_LEASE_ID=lease_id, MATERIALX_SHARD_LEASE_SESSION=session,
                               MATERIALX_SHARD_LEASE_OWNER_PID=str(pid))
            contained = ContainedProcess(argv, output, environment)
            child = contained.process
            worker_started = time.time()
            broker_deadline = lease["granted"] + lease["max_seconds"]
            if lease.get("expires") is not None:
                broker_deadline = min(broker_deadline, lease["expires"])
            deadline = time.monotonic() + min(budget, broker_deadline - time.time()) - 90
            try:
                while child.poll() is None:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Shard exceeded its lease-safe deadline")
                    lease = active_lease(broker("status", "--json"), session, pid)
                    if lease["id"] != lease_id:
                        raise RuntimeError("Shard GPU lease changed")
                    observations.append({"observed_at": time.time(), "lease": lease})
                    time.sleep(5)
                lease = active_lease(broker("status", "--json"), session, pid)
                worker_finished = time.time()
                observations.append({"observed_at": worker_finished, "lease": lease})
                if child.returncode != 0:
                    raise RuntimeError("Shard worker failed")
            except Exception as error:
                cleanup = contained.finish()
                contained = None
                raise RuntimeError(f"Shard supervision failed: {error}; cleanup={cleanup}") from error
            except BaseException:
                contained.finish()
                contained = None
                raise
            cleanup = contained.finish()
            contained = None
        result = {"lease_id": lease_id, "session": session, "observations": observations,
                  "returncode": child.returncode, "cleanup": cleanup, "timed_out": False,
                  "worker_started": worker_started, "worker_finished": worker_finished,
                  "elapsed_seconds": time.monotonic() - started, "log_path": str(log)}
        return result
    finally:
        if contained is not None:
            contained.finish()
        if not lease_id:
            # A no-wait request may have queued instead of becoming active.
            # Match only this invocation's unpredictable session and owned PID.
            try:
                status = broker("status", "--json")
                owned = [item for group in ("active", "queued", "suspended") for item in status.get(group, [])
                         if item.get("session") == session and item.get("owner_pid") == pid]
                if len(owned) == 1:
                    lease_id = owned[0]["id"]
            except (OSError, subprocess.SubprocessError, ValueError, KeyError):
                pass
        if lease_id:
            released = subprocess.run(["bgate", "release", lease_id], capture_output=True, text=True, timeout=30,
                                      check=False, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if result is not None:
                if released.returncode != 0:
                    raise RuntimeError("Failed to release owned GPU lease")
                status = broker("status", "--json")
                remaining = [item for group in ("active", "queued", "suspended") for item in status.get(group, [])
                             if item.get("id") == lease_id]
                if remaining:
                    raise RuntimeError("Released GPU lease is still present")
                result["release"] = {"returncode": released.returncode, "observed_at": time.time(),
                                     "absent_from_active_queued_suspended": True}
