# SPDX-License-Identifier: Apache-2.0
"""Host rejection controls for generated assets; no Houdini runtime claims."""
import json
from pathlib import Path
import tempfile
import unittest

import hda_provenance as hda
from hda_catalog_binding import validate_shader_definitions


def fixture(root: Path, catalog: dict | None = None) -> dict:
    catalog = catalog or {"catalog_sha256": "a" * 64, "cycles_commit": "b" * 40,
                          "nodes": [{"id": "synthetic", "authorability": "exposed"}]}
    for name in hda.INPUT_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# synthetic authoring input\n")
    (root / "src/hdCycles/resources/cycles_node_catalog.json").write_text(json.dumps(catalog))
    (root / "src/hdCycles/resources/cycles_node_ui_annotations.json").write_text(json.dumps({"sockets": {}}))
    path = root / "houdini/python3.11libs/cycles_houdini/synthetic.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# synthetic source\n")
    otls = root / "houdini/otls"
    otls.mkdir(parents=True, exist_ok=True)
    assets = []
    for name in hda.HDA_FILES:
        content = ("synthetic host-only HDA " + name).encode()
        (otls / name).write_bytes(content)
        assets.append({"path": name, "sha256": hda.digest(content), "definitions": ["synthetic::" + name]})
        if name == "cycles_shader_nodes.hda":
            aliases = {"principled_bsdf": "principled_surface", "mix_closure": "mix_shader"}
            assets[-1]["definitions"] = ["cycles::" + aliases.get(node["id"], node["id"]) + "::1.0"
                for node in catalog["nodes"] if node["authorability"] == "exposed"] + [
                    "cycles::material_output::1.0", "cycles::material_builder::1.0"]
    manifest = {"schema": "cycles_houdini.shader_nodes_hda.v1", "catalog_sha256": catalog["catalog_sha256"],
                "cycles_commit": catalog["cycles_commit"],
                "operator_count": 1 + sum(node["authorability"] == "exposed" for node in catalog["nodes"]),
                "hda_sha256": hda.digest((otls / "cycles_shader_nodes.hda").read_bytes())}
    manifest_path = root / "houdini" / hda.SHADER_MANIFEST
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest))
    lock = hda.make_lock(root, "21.0.440", assets, manifest, hda.source_inputs(root))
    (root / "houdini" / hda.LOCK).write_text(json.dumps(lock))
    return lock


class HdaProvenanceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.lock = fixture(self.root)

    def test_valid_generation_is_not_qualification(self):
        result = hda.verify_houdini_assets(self.root, self.root / "houdini", "21.0.440")
        self.assertEqual(result["status"], "generated_not_qualified")
        self.assertEqual(len(result["assets"]), 26)

    def test_stale_library_rejected(self):
        for name in ("cycles_shader_nodes.hda", "cycles_render_setup.hda"):
            with self.subTest(name=name):
                path = self.root / "houdini/otls" / name
                original = path.read_bytes()
                path.write_bytes(b"stale HDA")
                with self.assertRaisesRegex(ValueError, "Generated HDA library differs"):
                    hda.verify_houdini_assets(self.root, self.root / "houdini", "21.0.440")
                path.write_bytes(original)

    def test_changed_generator_or_added_module_rejected(self):
        path = self.root / "houdini/python3.11libs/cycles_houdini/new_generator.py"
        path.write_text("# new controls\n")
        with self.assertRaisesRegex(ValueError, "generation inputs differ"):
            hda.verify_houdini_assets(self.root, self.root / "houdini", "21.0.440")

    def test_wrong_sdk_and_missing_library_rejected(self):
        with self.assertRaisesRegex(ValueError, "SDK differs"):
            hda.verify_houdini_assets(self.root, self.root / "houdini", "22.0.1")
        (self.root / "houdini/otls" / hda.HDA_FILES[0]).unlink()
        with self.assertRaisesRegex(ValueError, "inventory differs"):
            hda.verify_houdini_assets(self.root, self.root / "houdini", "21.0.440")

    def test_catalog_and_shader_manifest_cannot_self_consistently_hide_stale_hda(self):
        self.lock["shader_manifest"]["operator_count"] += 1
        (self.root / "houdini" / hda.LOCK).write_text(json.dumps(self.lock))
        (self.root / "houdini" / hda.SHADER_MANIFEST).write_text(json.dumps(self.lock["shader_manifest"]))
        with self.assertRaisesRegex(ValueError, "HDA/catalog generation binding differs"):
            hda.verify_houdini_assets(self.root, self.root / "houdini", "21.0.440")

    def test_line_endings_are_portable_and_generation_edits_are_rejected(self):
        path = self.root / "houdini/python3.11libs/cycles_houdini/synthetic.py"
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        hda.verify_houdini_assets(self.root, self.root / "houdini", "21.0.440")
        inputs = hda.source_inputs(self.root)
        path.write_text("# changed during generation\n")
        with self.assertRaisesRegex(ValueError, "changed while"):
            hda.make_lock(self.root, "21.0.440", [], {}, inputs)

    def test_shader_definition_names_are_exact_including_builder_and_output(self):
        catalog = json.loads((self.root / "src/hdCycles/resources/cycles_node_catalog.json").read_bytes())
        validate_shader_definitions(self.lock, catalog)
        self.lock["assets"]["cycles_shader_nodes.hda"]["definitions"][0] = "cycles::wrong_shader::1.0"
        with self.assertRaisesRegex(ValueError, "definition inventory differs"):
            validate_shader_definitions(self.lock, catalog)


if __name__ == "__main__":
    unittest.main()
