# SPDX-License-Identifier: Apache-2.0
"""Native USD checkpoint identity tests. Run with the target Houdini hython."""
from pathlib import Path
import sys
import tempfile
import unittest

_source_package = Path(__file__).resolve().parents[2] / "houdini" / "python3.11libs" / "cycles_houdini"
sys.path.insert(0, str(_source_package.parent))
import cycles_houdini
# Houdini startup may have already imported another installation.
cycles_houdini.__path__.insert(0, str(_source_package))
_loaded_checkpoint = sys.modules.get("cycles_houdini.checkpoint")
if _loaded_checkpoint is not None and Path(_loaded_checkpoint.__file__).resolve() != (_source_package / "checkpoint.py").resolve():
    del sys.modules["cycles_houdini.checkpoint"]
from cycles_houdini.checkpoint import prepare_render, scene_identity
from pxr import Sdf, Usd, UsdGeom, UsdRender


class CheckpointIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hc-checkpoint-identity-")
        self.root = Path(self.temp.name)
        self.source = self.root / "source.usda"
        self.stage = Usd.Stage.CreateNew(str(self.source))
        self.settings = UsdRender.Settings.Define(self.stage, "/Render/Settings").GetPrim()
        self.sphere = UsdGeom.Sphere.Define(self.stage, "/World/Sphere")
        self.stage.GetRootLayer().Save()

    def tearDown(self):
        self.stage = self.settings = self.sphere = None
        self.temp.cleanup()

    def identity(self, frame=1):
        return scene_identity(self.stage, frame)[0]

    def test_repeatable_composition_and_frame_binding(self):
        identity = self.identity()
        self.assertEqual(identity, self.identity())
        self.assertNotEqual(identity, self.identity(2))
        self.sphere.CreateRadiusAttr(3)
        self.assertNotEqual(identity, self.identity())

    def test_launch_controls_do_not_invalidate_film(self):
        identity = self.identity()
        self.settings.CreateAttribute("cycles:checkpoint_file", Sdf.ValueTypeNames.String).Set("other")
        self.settings.CreateAttribute("cycles:checkpoint_resume", Sdf.ValueTypeNames.Bool).Set(True)
        self.settings.CreateAttribute("cycles:checkpoint_identity", Sdf.ValueTypeNames.String).Set("stale")
        self.settings.CreateAttribute("cycles:time_limit", Sdf.ValueTypeNames.Double).Set(1)
        self.assertEqual(identity, self.identity())
        self.settings.CreateAttribute("cycles:samples", Sdf.ValueTypeNames.Int).Set(64)
        self.assertNotEqual(identity, self.identity())

    def test_external_asset_content_is_bound(self):
        texture = self.root / "texture.bin"
        texture.write_bytes(b"original")
        self.settings.CreateAttribute("test:asset", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(str(texture)))
        self.stage.GetRootLayer().Save()
        identity = self.identity()
        texture.write_bytes(b"modified")
        self.assertNotEqual(identity, self.identity())

    def test_missing_asset_fails_instead_of_weakening_identity(self):
        self.settings.CreateAttribute("test:asset", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(str(self.root / "missing.bin")))
        self.stage.GetRootLayer().Save()
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.identity()

    def test_prepare_preserves_input_and_authors_real_renderer_settings(self):
        original = self.source.read_bytes()
        output = self.root / "prepared.usda"
        receipt = prepare_render(self.source, output, "/Render/Settings", self.root / "render.checkpoint",
                                 resume=True, interval=0, time_limit=0.01)
        # Retain the stage so the prim's backing scene remains live.
        prepared = Usd.Stage.Open(str(output))
        prim = prepared.GetPrimAtPath("/Render/Settings")
        self.assertEqual(prim.GetAttribute("cycles:checkpoint_identity").Get(), receipt["identity"])
        self.assertTrue(prim.GetAttribute("cycles:checkpoint_resume").Get())
        self.assertEqual(prim.GetAttribute("cycles:checkpoint_interval").Get(), 0)
        self.assertEqual(original, self.source.read_bytes())
        self.assertTrue(output.with_suffix(".usda.inputs.json").is_file())

    def test_rejects_input_overwrite_and_non_settings_target(self):
        with self.assertRaisesRegex(ValueError, "overwrite"):
            prepare_render(self.source, self.source, "/Render/Settings", self.root / "render.checkpoint")
        with self.assertRaisesRegex(ValueError, "RenderSettings"):
            prepare_render(self.source, self.root / "prepared.usda", "/World/Sphere", self.root / "render.checkpoint")

    def test_rejects_checkpoint_path_collisions(self):
        output = self.root / "prepared.usda"
        for checkpoint in (self.source, output, output.with_suffix(".usda.inputs.json")):
            with self.assertRaises(ValueError):
                prepare_render(self.source, output, "/Render/Settings", checkpoint)

    def test_selected_settings_are_part_of_film_identity(self):
        UsdRender.Settings.Define(self.stage, "/Render/Other")
        self.stage.GetRootLayer().Save()
        first = prepare_render(self.source, self.root / "a.usda", "/Render/Settings", self.root / "a.film")
        second = prepare_render(self.source, self.root / "b.usda", "/Render/Other", self.root / "b.film")
        self.assertNotEqual(first["identity"], second["identity"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
