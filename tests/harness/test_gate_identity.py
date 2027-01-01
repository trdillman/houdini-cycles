# SPDX-License-Identifier: Apache-2.0
"""Host tests for identity binding; these do not execute or qualify a renderer."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_identity


@pytest.mark.parametrize("changed,exit_code", [(False, 0), (True, 0), (False, 1)])
def test_producer_records_observed_identity_and_rejects_changes(tmp_path, monkeypatch, changed, exit_code):
    receipt = tmp_path / "receipt.json"
    before = {"git_head": "a" * 40, "git_dirty": False, "package_manifest_sha256": "b" * 64,
              "plugins_sha256": {"plugin": "c" * 64}}
    after = {**before, "package_manifest_sha256": "d" * 64} if changed else before
    observations = iter([before, after])
    monkeypatch.setattr(gate_identity, "observe", lambda _: next(observations))
    monkeypatch.setattr(sys, "argv", ["gate", "--package-dir", str(tmp_path), "--receipt", str(receipt)])

    def native_gate():
        receipt.write_text(json.dumps({"status": "pass", "checks": [{"name": "actual", "status": "pass"}]}))
        return exit_code

    result = gate_identity.run_identified_gate(native_gate, "unused.json")
    payload = json.loads(receipt.read_bytes())
    assert payload["git_head"] == before["git_head"]
    assert payload["package_manifest_sha256"] == before["package_manifest_sha256"]
    assert payload["source_and_artifacts_unchanged"] is (not changed)
    assert (result == 0) is (not changed and exit_code == 0)
    assert (payload["status"] == "pass") is (result == 0)


def test_unverified_package_cannot_run_or_reuse_an_old_receipt(tmp_path, monkeypatch):
    receipt = tmp_path / "receipt.json"
    receipt.write_text('{"status":"pass","git_head":"old"}')
    monkeypatch.setattr(sys, "argv", ["gate", "--receipt", str(receipt)])
    monkeypatch.setattr(gate_identity, "observe", lambda _: (_ for _ in ()).throw(ValueError("changed plugin")))
    assert gate_identity.run_identified_gate(lambda: pytest.fail("native gate must not start"), "unused.json") == 1
    payload = json.loads(receipt.read_bytes())
    assert payload["status"] == "fail" and payload["source_and_artifacts_unchanged"] is False
    assert "git_head" not in payload
