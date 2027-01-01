# SPDX-License-Identifier: Apache-2.0
import copy
import unittest

import materialx_shard_protocol as protocol


class ShardProtocolTests(unittest.TestCase):
    def setUp(self):
        self.inventory = {"renderables": [{"id": str(i)} for i in range(752)], "inventory_sha256": "inventory"}
        self.identity = {key: key for key in ("source_commit", "source_sha256", "authoring_sha256", "corpus_sha256",
                                              "renderer_sha256", "kernel_sha256", "sdk_sha256")}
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


if __name__ == "__main__":
    unittest.main()
