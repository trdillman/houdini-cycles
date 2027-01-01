# SPDX-License-Identifier: Apache-2.0
import copy
import tempfile
import time
import os
import subprocess
import sys
import unittest
from pathlib import Path

import materialx_shard_protocol as protocol
import materialx_shard_lease as lease
from materialx_shard_aggregate import verify_execution
from materialx_shard_resume import coordinator_lock, remaining
from materialx_shard_worker import verify_executable_roles, verify_source_commit
from materialx_shard_containment import ContainedProcess


class ShardProtocolTests(unittest.TestCase):
    def setUp(self):
        self.inventory = {"renderables": [{"id": str(i)} for i in range(752)], "inventory_sha256": "inventory"}
        self.identity = {key: key for key in ("source_commit", "source_sha256", "authoring_sha256", "corpus_sha256",
                                              "renderer_sha256", "kernel_sha256", "sdk_sha256", "package_manifest_sha256")}
        self.plan = protocol.make_plan(self.inventory, "OPTIX", self.identity)
        self.shards = [{"index": item["index"], "plan_sha256": self.plan["plan_sha256"],
                        "identity": self.identity, "renderables": item["renderables"],
                        "lease_id": "lease-" + str(item["index"]), "status": "pass",
                        "runs": [{"id": identifier + "@" + entry["backend"] + "/" + entry["shading"],
                                  "renderable_id": identifier, "backend": entry["backend"],
                                  "shading": entry["shading"], "status": "pass"}
                                 for identifier in item["renderables"] for entry in self.plan["backends"]]}
                       for item in self.plan["shards"]]

    def test_complete_exact_matrix(self):
        self.assertEqual(len(self.plan["shards"]), 376)
        self.assertEqual(len(protocol.validate_shards(self.plan, list(reversed(self.shards)))), 752 * 4)
        self.assertLess(self.plan["child_budget_seconds"], self.plan["max_lease_seconds"])
        protocol.verify_original_inventory(self.inventory, self.inventory)

    def test_resume_requires_valid_plan_and_serial_coordinator(self):
        self.assertEqual(remaining(self.plan, []), list(range(376)))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with coordinator_lock(Path(directory)):
                with self.assertRaises(RuntimeError):
                    with coordinator_lock(Path(directory)):
                        pass
            self.assertFalse((Path(directory) / ".shard-coordinator.lock").exists())

    def test_campaign_refuses_to_resume_incomplete_preparation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            packet = root / "packet"
            packet.mkdir()
            program = Path(__file__).with_name("materialx_shard_campaign.py")
            argv = [sys.executable, str(program)]
            for name in ("package-dir", "corpus-dir", "hython", "husk", "oiiotool"):
                argv.extend(["--" + name, str(root)])
            argv.extend(["--out-dir", str(packet), "--device", "CPU", "--session", "test:campaign", "--resume"])
            result = subprocess.run(argv, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Incomplete preparation", result.stderr)

    def test_source_inventory_must_match_lock(self):
        changed = copy.deepcopy(self.inventory)
        changed["renderables"][0]["id"] = "substitution"
        with self.assertRaises(ValueError):
            protocol.verify_original_inventory(changed, self.inventory)

    def test_native_binary_roles_cannot_be_substituted(self):
        with tempfile.TemporaryDirectory() as directory:
            roles = {name: (Path(directory) / name).resolve() for name in ("hython", "husk", "oiiotool")}
            author = {"native_binary_roles": {name: str(path) for name, path in roles.items()},
                      "native_binary_sha256": {str(path): "hash" for path in roles.values()}}
            verify_executable_roles(author, roles)
            substituted = dict(roles, husk=Path(directory) / "other_husk")
            with self.assertRaises(RuntimeError):
                verify_executable_roles(author, substituted)

    def test_frozen_source_commit_must_match_staged_build(self):
        author = {"source_commit": "commit-a"}
        identity = {"source_commit": "commit-a"}
        verify_source_commit(author, identity, {"build": {"source": {"git_head": "commit-a"}}})
        with self.assertRaises(RuntimeError):
            verify_source_commit(author, identity, {"build": {"source": {"git_head": "commit-b"}}})

    def test_missing_duplicate_lease_and_missing_run_fail(self):
        for shards in (self.shards[:-1], self.shards + [self.shards[0]]):
            with self.assertRaises(ValueError):
                protocol.validate_shards(self.plan, shards)
        shards = copy.deepcopy(self.shards)
        shards[1]["lease_id"] = shards[0]["lease_id"]
        with self.assertRaises(ValueError):
            protocol.validate_shards(self.plan, shards)
        shards = copy.deepcopy(self.shards)
        shards[0]["runs"][1]["backend"] = shards[0]["runs"][0]["backend"]
        shards[0]["runs"][1]["shading"] = shards[0]["runs"][0]["shading"]
        with self.assertRaises(ValueError):
            protocol.validate_shards(self.plan, shards)
        shards = copy.deepcopy(self.shards)
        shards[0]["runs"].pop()
        with self.assertRaises(ValueError):
            protocol.validate_shards(self.plan, shards)

    def test_mutated_plan_and_identity_fail(self):
        plan = copy.deepcopy(self.plan)
        plan["shards"][0]["renderables"][0] = "wrong"
        with self.assertRaises(ValueError):
            protocol.validate_shards(plan, self.shards)
        shards = copy.deepcopy(self.shards)
        shards[0]["identity"]["kernel_sha256"] = "different"
        with self.assertRaises(ValueError):
            protocol.validate_shards(self.plan, shards)

    def test_inventory_and_backend_are_required(self):
        with self.assertRaises(ValueError):
            protocol.make_plan({"renderables": ["same"] * 752, "inventory_sha256": "x"}, "CPU", self.identity)
        with self.assertRaises(ValueError):
            protocol.make_plan(self.inventory, "UNKNOWN", self.identity)

    def test_native_artifact_bytes_are_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            image, log = Path(directory) / "image.exr", Path(directory) / "render.log"
            image.write_bytes(b"native image")
            log.write_bytes(b"native render trace")
            render = {"pass": True, "image": str(image), "image_sha256": protocol.file_sha(image),
                      "log_sha256": protocol.file_sha(log), "command": {"log_path": str(log),
                          "returncode": 0, "timed_out": False, "cleanup": {"errors": []}}}
            protocol.verify_render_artifacts(render)
            render["stats"] = {"command": {"log_path": str(log)}}
            run = {"karma": render, "actual": render, "difference": {"command": {"log_path": str(log)}}}
            seal = protocol.seal_run_artifacts([run])
            protocol.verify_artifact_seal([run], seal)
            image.write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                protocol.verify_render_artifacts(render)
            with self.assertRaises(ValueError):
                protocol.verify_artifact_seal([run], seal)

    def test_lease_requires_active_owned_scoped_and_unexpired(self):
        record = {"session": "agent:abc", "scope_pid": 42, "owner_pid": 42, "state": "active",
                  "cls": "shared", "granted": time.time(), "max_seconds": 300, "expires": time.time() + 300}
        status = {"gate_enabled": True, "active": [record]}
        self.assertEqual(lease.active_lease(status, "agent:abc", 42), record)
        near_expiry = copy.deepcopy(status)
        near_expiry["active"][0]["expires"] = time.time() + 80
        with self.assertRaises(RuntimeError):
            lease.active_lease(near_expiry, "agent:abc", 42)
        for key, value in (("state", "suspended"), ("owner_pid", 99), ("scope_pid", 99),
                           ("expires", time.time() + 5), ("cls", "cpu")):
            broken = copy.deepcopy(status)
            broken["active"][0][key] = value
            with self.assertRaises(RuntimeError):
                lease.active_lease(broken, "agent:abc", 42)

    def test_aggregate_rejects_lease_coverage_gaps_and_missing_release(self):
        record = {"id": "id", "session": "agent:a", "scope_pid": 42, "owner_pid": 42,
                  "state": "active", "cls": "shared", "granted": 100, "max_seconds": 300, "expires": 400}
        execution = {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}, "lease_id": "id",
                     "session": "agent:a", "worker_started": 110, "worker_finished": 120,
                     "observations": [{"observed_at": 109, "lease": record}, {"observed_at": 120, "lease": record}],
                     "release": {"returncode": 0, "observed_at": 121, "absent_from_active_queued_suspended": True}}
        shard, plan = {"lease_id": "id"}, {"device": "OPTIX", "child_budget_seconds": 200}
        verify_execution(execution, shard, plan)
        broken = copy.deepcopy(execution)
        broken["release"]["returncode"] = 1
        with self.assertRaises(ValueError):
            verify_execution(broken, shard, plan)
        broken = copy.deepcopy(execution)
        broken["observations"][0]["lease"]["expires"] = 108
        with self.assertRaises(ValueError):
            verify_execution(broken, shard, plan)

    @unittest.skipUnless(os.name == "nt", "Windows job-object containment regression")
    def test_abnormal_worker_exit_cannot_leave_child_running(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            pid_path = Path(directory) / "child.pid"
            code = ("import subprocess,sys; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
                    "open(sys.argv[1],'w').write(str(p.pid)); sys.exit(1)")
            with (Path(directory) / "worker.log").open("wb") as output:
                contained = ContainedProcess([sys.executable, "-c", code, str(pid_path)], output, os.environ.copy())
                self.assertEqual(contained.process.wait(timeout=10), 1)
                self.assertTrue(pid_path.is_file())
                result = contained.finish()
                self.assertEqual(result["active_processes"], 0)
                self.assertEqual(result["method"], "windows_job")


if __name__ == "__main__":
    unittest.main()
