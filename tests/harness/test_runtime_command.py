# SPDX-License-Identifier: Apache-2.0
"""CPU-only native subprocess regressions; no Houdini, GPU or GUI is launched."""
from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from runtime_command import RuntimeCommandResult, run_logged_command


def test_success_preserves_merged_raw_output(tmp_path):
    log = tmp_path / "success.log"
    result = run_logged_command(
        [sys.executable, "-c", "import os; os.write(1,b'stdout\\n'); os.write(2,b'stderr\\n')"],
        log, timeout=10)
    assert result.returncode == 0 and not result.timed_out
    assert not result.cleanup["attempted"]
    assert log.read_bytes() == b"stdout\nstderr\n"


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_rejects_unbounded_or_invalid_timeout(tmp_path, timeout):
    with pytest.raises(ValueError):
        run_logged_command([sys.executable], tmp_path / "invalid.log", timeout=timeout)


TREE = r'''import json, os, pathlib, subprocess, sys, threading, time
role, directory = sys.argv[1:]
directory = pathlib.Path(directory)
flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
def record(**values):
    values.update(pid=os.getpid(), parent=os.getppid(), role=role)
    (directory / (role + '.json')).write_text(json.dumps(values))
def speak():
    print(role + ' stdout before timeout', flush=True)
    print(role + ' stderr before timeout', file=sys.stderr, flush=True)
if role == 'root':
    child = subprocess.Popen([sys.executable, '-u', __file__, 'middle', str(directory)],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
    record(child=child.pid, inherited_pipe=True)
    def forward():
        for line in child.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
    threading.Thread(target=forward, daemon=True).start()
elif role == 'middle':
    child = subprocess.Popen([sys.executable, '-u', __file__, 'leaf', str(directory)],
                             stdout=sys.stdout, stderr=sys.stderr, creationflags=flags)
    record(child=child.pid, inherits_stdout_pipe=True)
else:
    record(inherits_stdout_pipe=True)
speak()
time.sleep(120)
'''


@pytest.mark.skipif(os.name != "nt", reason="Native Windows owned-tree/inherited-pipe regression")
def test_windows_timeout_kills_nested_tree_preserves_log_and_leaves_unrelated_process(tmp_path):
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    fixture = tmp_path / "owned_tree.py"
    fixture.write_text(TREE, encoding="utf-8")
    handles, records = {}, {}
    stop = threading.Event()

    def observe_owned_children():
        while not stop.is_set():
            for role in ("root", "middle", "leaf"):
                if role in handles:
                    continue
                try:
                    data = json.loads((tmp_path / (role + ".json")).read_text())
                except (OSError, ValueError):
                    continue
                # Retained handles prevent PID reuse and allow exact-owned-handle
                # cleanup even if a regression leaves an orphan after root exit.
                handle = kernel.OpenProcess(0x00100000 | 0x0001, False, data["pid"])
                if handle:
                    handles[role], records[role] = handle, data
            stop.wait(.01)

    observer = threading.Thread(target=observe_owned_children, daemon=True)
    observer.start()
    witness = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        result = run_logged_command([sys.executable, "-u", str(fixture), "root", str(tmp_path)],
                                    tmp_path / "nested.log", timeout=4, cleanup_timeout=5)
        stop.set()
        observer.join(timeout=1)
        assert set(handles) == {"root", "middle", "leaf"}, records
        assert result.pid == records["root"]["pid"]
        assert records["root"]["child"] == records["middle"]["pid"]
        assert records["middle"]["parent"] == result.pid
        assert records["middle"]["child"] == records["leaf"]["pid"]
        assert records["leaf"]["parent"] == records["middle"]["pid"]
        assert records["root"]["inherited_pipe"] and records["leaf"]["inherits_stdout_pipe"]
        assert result.timed_out and result.returncode != 0
        assert result.elapsed_seconds < 10
        assert result.cleanup["attempted"] and result.cleanup["returncode"] == 0
        assert not result.cleanup["errors"], result.cleanup
        exited = {role: kernel.WaitForSingleObject(handle, 1000) == 0 for role, handle in handles.items()}
        assert all(exited.values()), exited
        assert witness.poll() is None, "An unrelated process was terminated"
        log = Path(result.log_path).read_text(encoding="utf-8", errors="replace")
        for role in ("root", "middle", "leaf"):
            assert role + " stdout before timeout" in log
            assert role + " stderr before timeout" in log
        assert "RUNTIME_COMMAND_TIMEOUT" in log
        evidence = os.environ.get("HDCYCLES_RUNTIME_COMMAND_EVIDENCE_DIR")
        if evidence:
            output = Path(evidence)
            output.mkdir(parents=True, exist_ok=True)
            (output / "nested.log").write_bytes(Path(result.log_path).read_bytes())
            receipt = {"platform": sys.platform, "python": sys.version, **result.receipt(),
                       "fixture_records": records, "all_owned_handles_signaled": exited,
                       "unrelated_pid": witness.pid, "unrelated_process_survived": True,
                       "helper_sha256": hashlib.sha256(Path(__file__).with_name("runtime_command.py").read_bytes()).hexdigest(),
                       "gpu_launched": False, "gui_launched": False, "verdict": "pass"}
            (output / "windows-nested-timeout.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    finally:
        stop.set()
        observer.join(timeout=1)
        for handle in handles.values():
            if kernel.WaitForSingleObject(handle, 0) == 0x102:
                kernel.TerminateProcess(handle, 1)  # Exact handles opened for this fixture only.
                kernel.WaitForSingleObject(handle, 1000)
            kernel.CloseHandle(handle)
        if witness.poll() is None:
            witness.kill()
        witness.wait(timeout=3)


@pytest.mark.parametrize(("gate_name", "expected_device"),
                         [("gate_checkpoint", "CPU"), ("gate_gpu_osl", "OPTIX")])
def test_gate_timeout_keeps_failed_run_receipt_and_diagnostics(tmp_path, monkeypatch, gate_name,
                                                            expected_device):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "tests/e2e_husk"))
    spec = importlib.util.spec_from_file_location(gate_name, root / "tests/e2e_husk" / (gate_name + ".py"))
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    monkeypatch.setattr(gate, "verify_staged_package", lambda *args: ({"build": {}}, None, b"{}"))
    requested_devices = []

    def make_env(*args, device):
        requested_devices.append(device)
        return {"CYCLES_DEVICE": device}

    if gate_name == "gate_checkpoint":
        monkeypatch.setattr(gate.metrics, "make_env", make_env)
    else:
        monkeypatch.setattr(gate, "make_env", make_env)

    def timeout(command, log_path, **kwargs):
        assert kwargs["env"]["CYCLES_DEVICE"] == expected_device
        Path(log_path).write_text("diagnostics emitted before the host negative-control timeout\n", encoding="utf-8")
        return RuntimeCommandResult(command, 123, 1, str(log_path), kwargs["timeout"], True, .1,
                                    {"attempted": True, "method": "host-test", "returncode": 0, "errors": []})

    monkeypatch.setattr(gate, "run_logged_command", timeout)
    output = tmp_path / gate_name
    argv = [gate_name, "--package-dir", str(tmp_path), "--out-dir", str(output),
            "--husk", sys.executable, "--oiiotool", sys.executable]
    if gate_name == "gate_checkpoint":
        argv.extend(["--hython", sys.executable])
    monkeypatch.setattr(sys, "argv", argv)
    assert gate.main() == 1
    assert requested_devices == [expected_device]
    receipt = json.loads((output / (gate_name + ".json")).read_text())
    assert receipt["status"] == "fail" and receipt["runs"][0]["timed_out"]
    assert "diagnostics emitted before" in Path(receipt["runs"][0]["log_path"]).read_text()
