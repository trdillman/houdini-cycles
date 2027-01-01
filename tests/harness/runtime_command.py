# SPDX-License-Identifier: Apache-2.0
"""Run native gates with durable logs and bounded, owned-tree timeout cleanup."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import os
from pathlib import Path
import signal
import subprocess
import time
from typing import BinaryIO, Mapping, Sequence


@dataclass(frozen=True)
class RuntimeCommandResult:
    command: list[str]
    pid: int
    returncode: int | None
    log_path: str
    timeout_seconds: float
    timed_out: bool
    elapsed_seconds: float
    cleanup: dict

    def receipt(self) -> dict:
        return asdict(self)


def _taskkill_executable() -> str:
    """Get the OS-owned SystemRoot, never a PATH or child-environment executable."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetWindowsDirectoryW.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    kernel.GetWindowsDirectoryW.restype = wintypes.UINT
    buffer = ctypes.create_unicode_buffer(32768)
    length = kernel.GetWindowsDirectoryW(buffer, len(buffer))
    if not length or length >= len(buffer):
        raise OSError(ctypes.get_last_error(), "Cannot locate the trusted Windows directory")
    executable = Path(buffer.value) / "System32" / "taskkill.exe"
    if not executable.is_absolute() or not executable.is_file():
        raise OSError("Trusted SystemRoot/System32/taskkill.exe is missing")
    return str(executable)


def _terminate_owned_tree(process: subprocess.Popen, output: BinaryIO, budget: float) -> dict:
    result = {"attempted": False, "method": None, "returncode": None, "errors": []}
    # Popen owns this process handle. Never issue a tree kill for an exited PID,
    # which may have been reused for an unrelated process.
    if process.poll() is not None:
        return result
    result["attempted"] = True
    deadline = time.monotonic() + budget

    def remaining() -> float:
        return max(0.001, deadline - time.monotonic())

    try:
        if os.name == "nt":
            executable = _taskkill_executable()
            # Recheck after resolving the executable and immediately before /PID.
            if process.poll() is None:
                result["method"] = "SystemRoot/System32/taskkill.exe /PID owned_pid /T /F"
                killer = subprocess.Popen([executable, "/PID", str(process.pid), "/T", "/F"],
                                          stdin=subprocess.DEVNULL, stdout=output,
                                          stderr=subprocess.STDOUT, close_fds=True,
                                          creationflags=subprocess.CREATE_NO_WINDOW)
                try:
                    result["returncode"] = killer.wait(timeout=remaining())
                except subprocess.TimeoutExpired:
                    killer.kill()  # Only our own cleanup subprocess.
                    try:
                        killer.wait(timeout=.25)
                    except subprocess.TimeoutExpired:
                        result["errors"].append("taskkill did not exit after termination")
                    result["errors"].append("taskkill exceeded cleanup deadline")
                if result["returncode"] not in (None, 0):
                    result["errors"].append(f"taskkill exited {result['returncode']}")
        else:
            result["method"] = "SIGKILL own new-session process group"
            os.killpg(process.pid, signal.SIGKILL)
            result["returncode"] = 0
    except OSError as error:
        result["errors"].append(str(error))
    try:
        process.wait(timeout=remaining())
    except subprocess.TimeoutExpired:
        # A failed tree cleanup must be visible; root-only termination cannot
        # establish that its descendants stopped.
        result["errors"].append("owned root did not exit within tree-cleanup deadline")
        if process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=.25)
            except subprocess.TimeoutExpired:
                result["errors"].append("owned root did not exit after termination")
    return result


def run_logged_command(command: Sequence[str | os.PathLike], log_path: Path, *,
                       timeout: float, env: Mapping[str, str] | None = None,
                       cwd: Path | None = None, cleanup_timeout: float = 5) -> RuntimeCommandResult:
    """Stream merged stdout/stderr to disk; return timeout failures, never drain pipes.

    Cleanup has a finite budget, with at most two additional 250ms reap attempts.
    POSIX launches get a private session/process group. Windows tree cleanup uses
    the trusted system taskkill executable on the still-live Popen-owned root.
    """
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Command timeout must be finite and positive")
    if not math.isfinite(cleanup_timeout) or not 0 < cleanup_timeout <= 10:
        raise ValueError("Cleanup timeout must be finite and between zero and ten seconds")
    argv = [os.fspath(part) for part in command]
    if not argv:
        raise ValueError("Command must not be empty")
    log_path = Path(log_path).resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    cleanup = {"attempted": False, "method": None, "returncode": None, "errors": []}
    with log_path.open("wb", buffering=0) as output:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output,
                                   stderr=subprocess.STDOUT, env=env, cwd=cwd,
                                   close_fds=True, start_new_session=os.name != "nt",
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            log_error = None
            try:
                output.write(f"\nRUNTIME_COMMAND_TIMEOUT pid={process.pid} seconds={timeout}\n".encode())
            except OSError as error:
                log_error = str(error)
            finally:
                cleanup = _terminate_owned_tree(process, output, cleanup_timeout)
            if log_error:
                cleanup["errors"].append("Could not append timeout diagnostic: " + log_error)
        except BaseException:
            _terminate_owned_tree(process, output, cleanup_timeout)
            raise
        # No communicate(): descendants can inherit stdout indefinitely without
        # keeping this runner blocked on an anonymous pipe.
    return RuntimeCommandResult(argv, process.pid, process.poll(), str(log_path),
                                timeout, timed_out, time.monotonic() - started, cleanup)
