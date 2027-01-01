# SPDX-License-Identifier: Apache-2.0
import copy
import tempfile
import time
import unittest
from pathlib import Path

import materialx_shard_protocol as protocol
import materialx_shard_lease as lease
from materialx_shard_aggregate import verify_execution
from materialx_shard_resume import coordinator_lock, remaining


class ShardProtocolTests(unittest.TestCase):
    def setUp(self):
        self.inventory = {"renderables": [{"id": str(i)} for i in range(752)], "inventory_sha256": "inventory"}
        self.identity = {key: key for key in ("source_commit", "source_sha256", "authoring_sha256", "corpus_sha256",
                                              "renderer_sha256", "kernel_sha256", "sdk_sha256", "package_manifest_sha256")}
        self.plan = protocol.make_plan(self.inventory, "OPTIX", self.identity)
        self.shards = [{"index": item["index"], "plan_sha256": self.plan["plan_sha256"],
                        "identity": self.identity, "renderables": item["renderables"],
                        "lease_id": "lease-" + str(item["index"]), "status": "pass",
                        "runs": [{"id": run, "status": "pass"} for run in item["run_ids"]]}
                       for item in self.plan["shards"]]

    def test_complete_exact_matrix(self):
        self.assertEqual(len(self.plan["shards"]), 376)
        self.assertEqual(len(protocol.validate_shards(self.plan, list(reversed(self.shards)))), 752 * 4)
        self.assertLess(self.plan["child_budget_seconds"], self.plan["max_lease_seconds"])
        protocol.verify_original_inventory(self.inventory, self.inventory)

    def test_resume_requires_valid_plan_and_serial_coordinator(self):
        self.assertEqual(remaining(self.plan, []), list(range(376)))
        with tempfile.TemporaryDirectory() as directory:
            with coordinator_lock(Path(directory)):
                with self.assertRaises(FileExistsError):
                    with coordinator_lock(Path(directory)):
                        pass
            self.assertFalse((Path(directory) / ".shard-coordinator.lock").exists())

    def test_source_inventory_must_match_lock(self):
        changed = copy.deepcopy(self.inventory)
        changed["renderables"][0]["id"] = "substitution"
        with self.assertRaises(ValueError):
            protocol.verify_original_inventory(changed, self.inventory)

    def test_missing_duplicate_lease_and_missing_run_fail(self):
        for shards in (self.shards[:-1], self.shards + [self.shards[0]]):
            with self.assertRaises(ValueError):
                protocol.validate_shards(self.plan, shards)
        shards = copy.deepcopy(self.shards)
        shards[1]["lease_id"] = shards[0]["lease_id"]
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


if __name__ == "__main__":
    unittest.main()
