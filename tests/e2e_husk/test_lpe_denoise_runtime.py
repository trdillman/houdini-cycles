# SPDX-License-Identifier: Apache-2.0
"""Test acceptance math and reject counterfeits; these are not render receipts."""
import copy
from pathlib import Path
import tempfile
import unittest

import numpy as np
import lpe_denoise_runtime as gate


class DenoiseGateTests(unittest.TestCase):
    def images(self):
        rng = np.random.default_rng(73)
        shape = (12, 16, 3)
        reference = {name: np.full((12, 16, channels), 0.7, dtype=np.float32)
                     for name, (_, _, channels) in gate.VARS.items()}
        reference["glossy_noisy"][:] = 0.3
        reference["glossy_denoised"][:] = 0.3
        for name, a in reference.items():
            if a.shape[-1] == 4:
                a[..., 3] = 1
        off = copy.deepcopy(reference)
        for stem in ("diffuse", "glossy", "direct", "unoccluded", "color"):
            noisy = "color" if stem == "color" else stem + "_noisy"
            den = "color_denoise" if stem == "color" else stem + "_denoised"
            off[noisy][..., :3] += rng.normal(0, 0.15, shape)
            off[den] = off[noisy].copy()
        on = copy.deepcopy(reference)
        for name in ("color", "diffuse_noisy", "glossy_noisy", "direct_noisy", "unoccluded_noisy"):
            on[name] = off[name].copy()
        on["diffuse_alias"] = on["diffuse_noisy"].copy()
        for suffix in ("noisy", "denoised"):
            on["shadow_" + suffix] = 1 - on["direct_" + suffix] / on["unoccluded_" + suffix]
        images = {"requested": on, "off": off, "reference_a": copy.deepcopy(reference),
                  "reference_b": copy.deepcopy(reference)}
        for key in ("holdout_on", "holdout_off", "shadow_black", "shadow_red",
                    "shadow_black_denoised", "shadow_red_denoised"):
            images[key] = copy.deepcopy(reference)
        alpha = np.linspace(0, 1, 192).reshape(12, 16)
        images["holdout_on"]["holdout_denoised"][..., 3] = alpha
        images["holdout_off"]["holdout_noisy"][..., 3] = alpha
        for key in ("shadow_black", "shadow_red"):
            a = images[key]
            a["unoccluded_noisy"][:] = 1
            a["direct_noisy"][:] = 0.2
            if key == "shadow_red":
                a["direct_noisy"][..., 0] = 0.7
            a["shadow_noisy"] = 1 - a["direct_noisy"]
            den = images[key + "_denoised"]
            for name in ("unoccluded", "direct", "shadow"):
                den[name + "_denoised"] = a[name + "_noisy"].copy()
        return images

    def test_valid_measurements(self):
        checks = gate.compare_images(self.images())
        self.assertTrue(all(c["pass"] for c in checks), [c for c in checks if not c["pass"]])

    def test_noisy_copy_is_not_denoising(self):
        images = self.images()
        images["requested"]["diffuse_denoised"] = images["requested"]["diffuse_noisy"].copy()
        failures = {c["name"] for c in gate.compare_images(images) if not c["pass"]}
        self.assertIn("diffuse_denoising_improves_reference_error", failures)

    def test_shared_wrong_expression_is_rejected(self):
        images = self.images()
        images["reference_a"]["glossy_noisy"][:] = 0
        images["reference_b"]["glossy_noisy"][:] = 0
        self.assertIn("glossy_reference_nonempty", {c["name"] for c in gate.compare_images(images) if not c["pass"]})

    def test_corrupted_coverage_is_rejected(self):
        images = self.images()
        images["holdout_on"]["holdout_denoised"][..., 3] = 1
        self.assertFalse(all(c["pass"] for c in gate.compare_images(images)))

    def test_engine_log_requires_completed_exact_expressions(self):
        self.assertFalse(gate.invocation_checks("", True)[0]["pass"])
        lines = []
        for expression in (gate.EXPRESSION, "C<RG>.*L", gate.DIRECT, "unoccluded;" + gate.DIRECT):
            lines.append("HDCYCLES_DENOISE_PASS event=complete engine=OPTIX name_hex=61 "
                         f"lpe_hex={expression.encode().hex()} group_hex= noisy_offset=4 denoised_offset=20 samples=8")
        log = "\n".join(lines)
        self.assertTrue(all(c["pass"] for c in gate.invocation_checks(log, True)))
        self.assertFalse(gate.invocation_checks(log, False)[0]["pass"])
        self.assertFalse(all(c["pass"] for c in gate.invocation_checks(log, True, "OIDN")))
        self.assertFalse(all(c["pass"] for c in gate.invocation_checks(
            log.replace("denoised_offset=20", "denoised_offset=4"), True)))

    def test_native_exr_channel_identity(self):
        try:
            import OpenImageIO as oiio
        except ImportError:
            self.skipTest("Run with Houdini hython for its native OpenImageIO")
        names = [name + "." + c for name, (_, _, channels) in gate.VARS.items()
                 for c in "RGBA"[:channels]]
        pixels = np.arange(len(names), dtype=np.float32)[None, None, :]
        spec = oiio.ImageSpec(1, 1, len(names), oiio.FLOAT)
        spec.channelnames = names
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "identity.exr"
            output = oiio.ImageOutput.create(str(file))
            self.assertTrue(output.open(str(file), spec))
            self.assertTrue(output.write_image(pixels))
            output.close()
            aovs = gate.read_aovs(file)
            for name, (_, _, channels) in gate.VARS.items():
                expected = [names.index(name + "." + c) for c in "RGBA"[:channels]]
                np.testing.assert_array_equal(aovs[name][0, 0], expected)


if __name__ == "__main__":
    unittest.main()
