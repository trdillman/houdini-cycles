#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Author matched CPU/OSL, OptiX/OSL and OptiX/SVM startup controls; never render."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from pxr import Sdf, Usd, UsdShade

from gate_gpu_osl import scene


def make_fixture(shader: Path, device: str, shading: str) -> Usd.Stage:
    stage = Usd.Stage.CreateInMemory()
    if not stage.GetRootLayer().ImportFromString(scene(shader, 6)):
        raise RuntimeError("Could not parse startup fixture")
    settings = stage.GetPrimAtPath("/Render/Settings")
    settings.GetAttribute("cycles:device_type").Set(device)
    settings.CreateAttribute("cycles:threads", Sdf.ValueTypeNames.Int, custom=True).Set(2)
    if shading == "SVM":
        stage.RemovePrim("/World/Material/OSL")
        material = UsdShade.Material(stage.GetPrimAtPath("/World/Material"))
        emission = UsdShade.Shader.Define(stage, "/World/Material/Emission")
        emission.CreateIdAttr("cycles_emission")
        emission.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set((0.2, 0.6, 1.0))
        emission.CreateInput("strength", Sdf.ValueTypeNames.Float).Set(1.0)
        material.CreateSurfaceOutput().ConnectToSource(
            emission.CreateOutput("Emission", Sdf.ValueTypeNames.Token))
    return stage


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    shader = out / "startup_emission.osl"
    shader.write_text("shader startup_emission(float Freq=6, output closure color CL=0) {\n"
                      "  CL = emission() * color(0.2, 0.6, 1.0);\n}\n", encoding="utf-8")
    records = []
    for device, shading in (("CPU", "OSL"), ("OPTIX", "OSL"), ("OPTIX", "SVM")):
        name = f"{device.lower()}_{shading.lower()}"
        fixture = out / f"{name}.usda"
        stage = make_fixture(shader, device, shading)
        stage.GetRootLayer().Export(str(fixture))
        records.append({
            "name": name, "device": device, "shading": shading,
            "fixture": str(fixture), "fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
            "environment": {"CYCLES_DEVICE": device, "CYCLES_USE_OSL": "1" if shading == "OSL" else "0",
                            "CYCLES_OPTIX_OSL": "1" if shading == "OSL" else "0",
                            "CYCLES_STARTUP_DIAGNOSTICS": "1"},
            "expected_active_marker": f"HDCYCLES_ACTIVE_RENDER backend={device} shading={shading}",
        })
    receipt = {"kind": "startup_counterfactual_inputs", "rendered": False, "cases": records}
    (out / "startup_fixtures.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
