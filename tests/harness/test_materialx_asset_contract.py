# SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
# SPDX-License-Identifier: Apache-2.0
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e_husk"))
from materialx_asset_contract import AssetContractError, load_asset_lock, pin_file, verify_asset_binding


class MaterialXAssetContractTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.path = self.root / "textures" / "image.png"
        self.path.parent.mkdir()
        payload = b"pinned source image fixture"
        self.path.write_bytes(payload)
        blob = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()
        lock = self.root / "lock.json"
        lock.write_text(json.dumps({"assets": [{"path": "textures/image.png", "bytes": len(payload),
                                               "git_blob_sha1": blob}]}), encoding="utf-8")
        self.assets = load_asset_lock(lock)
        self.source = {"logical_path": "image/file", "value": "image.png",
                       "canonical_value": str(self.path), "source_uri": "original/document.mtlx",
                       "original_missing": False, "identity": pin_file(str(self.path), self.root, self.assets)}

    def test_actual_resolver_path_binds_original_bytes(self):
        record = verify_asset_binding([self.source], str(self.path), str(self.path), self.root, self.assets)
        self.assertEqual(record["identity"]["asset"], "textures/image.png")
        self.assertFalse(record["original_missing"])

    def test_relocated_relative_filename_cannot_become_missing(self):
        with self.assertRaisesRegex(AssetContractError, "without original missing provenance"):
            verify_asset_binding([self.source], "image.png", "", self.root, self.assets)

    def test_changed_source_bytes_reject(self):
        self.path.write_bytes(b"changed image bytes")
        with self.assertRaisesRegex(AssetContractError, "pinned Git blob"):
            verify_asset_binding([self.source], str(self.path), str(self.path), self.root, self.assets)

    def test_same_basename_outside_corpus_reject(self):
        outside = self.root.parent / (self.root.name + "-image.png")
        outside.write_bytes(self.path.read_bytes())
        self.addCleanup(outside.unlink)
        with self.assertRaisesRegex(AssetContractError, "outside the pinned corpus"):
            verify_asset_binding([self.source], str(outside), str(outside), self.root, self.assets)

    def test_only_exact_explicit_original_missing_reference_accepts(self):
        missing = dict(self.source, canonical_value="resources/Images/invalid.png",
                       original_missing=True, identity=None)
        record = verify_asset_binding([missing], "resources/Images/invalid.png", "", self.root, self.assets)
        self.assertTrue(record["original_missing"])
        with self.assertRaises(AssetContractError):
            verify_asset_binding([missing], "other/invalid.png", "", self.root, self.assets)
        with self.assertRaises(AssetContractError):
            verify_asset_binding([dict(missing, source_uri="")], missing["canonical_value"], "", self.root, self.assets)


if __name__ == "__main__":
    unittest.main()
