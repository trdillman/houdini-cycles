#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Inspect generated production assets with native USD, without rendering."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from pxr import Usd, UsdGeom, UsdLux, UsdRender, UsdShade, UsdVol

from build_scenes import RESOLUTION, SCENES, SETTINGS, sha256


def verify(root: Path) -> dict:
    receipt = json.loads((root / "scene.json").read_text(encoding="utf-8"))
    assert receipt["generator_sha256"] == sha256(Path(__file__).with_name("build_scenes.py")), "generator revision changed"
    key = receipt["scene"]
    stage = Usd.Stage.Open(str(root / "scene.usdc"))
    assert stage, "USD failed to open"
    settings = UsdRender.Settings(stage.GetPrimAtPath(SETTINGS))
    assert tuple(settings.GetResolutionAttr().Get()) == RESOLUTION, "resolution changed"
    assert settings.GetPrim().GetAttribute("cycles:samples").Get() == SCENES[key]["samples"]
    assert [str(path) for path in settings.GetCameraRel().GetTargets()] == ["/World/Camera"]
    instances = strands = curve_points = 0
    models = set()
    asset_paths = []
    mesh_faces = sphere_count = area_lights = 0
    for prim in stage.Traverse():
        sphere_count += int(prim.IsA(UsdGeom.Sphere))
        area_lights += int(prim.IsA(UsdLux.RectLight))
        if prim.IsA(UsdGeom.PointInstancer):
            inst = UsdGeom.PointInstancer(prim)
            positions = inst.GetPositionsAttr().Get()
            indices = inst.GetProtoIndicesAttr().Get()
            assert len(positions) == len(indices)
            assert len(inst.GetPrototypesRel().GetTargets()) == 1
            instances += len(positions)
        if prim.IsA(UsdGeom.BasisCurves):
            curves = UsdGeom.BasisCurves(prim)
            counts = curves.GetCurveVertexCountsAttr().Get()
            points = curves.GetPointsAttr().Get()
            assert sum(counts) == len(points)
            assert all(value == 8 for value in counts), "production hair topology changed"
            strands += len(counts)
            curve_points += len(points)
        if prim.IsA(UsdGeom.Mesh):
            mesh_faces += len(UsdGeom.Mesh(prim).GetFaceVertexCountsAttr().Get())
        if prim.IsA(UsdShade.Shader):
            models.add(UsdShade.Shader(prim).GetIdAttr().Get())
        if prim.IsA(UsdVol.OpenVDBAsset):
            field = UsdVol.OpenVDBAsset(prim)
            asset = field.GetFilePathAttr().Get()
            path = Path(asset.resolvedPath or root / asset.path)
            assert path.is_file() and path.stat().st_size > 0, "missing actual VDB asset"
            asset_paths.append(field.GetFieldNameAttr().Get())
    if "instances" in SCENES[key]:
        assert instances == SCENES[key]["instances"], (instances, SCENES[key]["instances"])
    if key == "02_hair":
        assert strands == 1_050_000 and curve_points == 8_400_000
        assert "kma_hair" in models
    if key == "03_fire_smoke":
        assert set(asset_paths) == {"density", "temperature", "flame"}
        import hou
        geo = hou.Geometry()
        geo.loadFromFile(str(root / "fire_smoke.vdb"))
        grids = {p.stringAttribValue("name"): int(p.intrinsicValue("activevoxelcount")) for p in geo.prims()}
        assert set(grids) == set(asset_paths)
        assert grids["density"] > 1_000_000 and grids["flame"] > 1_000_000, grids
        assert grids["temperature"] > 500_000, grids
        volume_shader = UsdShade.Shader(stage.GetPrimAtPath("/World/Looks/Smoke/Volume"))
        assert volume_shader.GetInput("density_attribute").Get() == "density"
        assert volume_shader.GetInput("temperature_attribute").Get() == "temperature"
        assert volume_shader.GetInput("temperature").Get() == 1
    if key == "04_openpbr":
        assert set(SCENES[key]["material_models"]) <= models
        assert sum(p.IsA(UsdGeom.Sphere) for p in stage.Traverse()) == 49
    if key == "05_glass_caustics":
        assert sum(p.IsA(UsdGeom.Sphere) for p in stage.Traverse()) == 144
        assert all(settings.GetPrim().GetAttribute("cycles:" + k).Get()
                   for k in ("caustics_reflective", "caustics_refractive"))
    if key == "06_concert_hall":
        assert area_lights == SCENES[key]["area_lights"], "production light count changed"
    if key == "07_live_cop":
        import hou
        hou.hipFile.load(str(root / "live_cop.hip"), suppress_save_prompt=True, ignore_load_warnings=True)
        node = hou.node("/img/gallery_live_cop/source")
        assert node and node.type().category().name() == "Cop"
        assert tuple(node.parent().parmTuple("res").eval()) == (4096, 4096)
        assert node.parent().evalParm("setres") == 1
        assert not list(root.glob("*.exr")), "live fixture must retain op: rather than a disk export"
    for asset in receipt["assets"]:
        assert sha256(root / asset["path"]) == asset["sha256"], "asset hash mismatch"
    return {"scene": key, "resolution": list(RESOLUTION), "instances": instances,
            "samples": settings.GetPrim().GetAttribute("cycles:samples").Get(),
            "sphere_count": sphere_count, "area_lights": area_lights, "scene_contract": receipt,
            "hair_strands": strands, "curve_points": curve_points, "mesh_faces": mesh_faces,
            "shader_models": sorted(models), "vdb_fields": asset_paths,
            "vdb_active_voxels": grids if key == "03_fire_smoke" else {},
            "assets": receipt["assets"], "generator_sha256": receipt["generator_sha256"],
            "verdict": "native_scene_generation_pass", "rendered": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    results = [verify(root) for root in sorted(args.root.iterdir()) if (root / "scene.json").is_file()]
    assert len(results) == 7, "Full gallery requires seven full-size generated scenes"
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    import hou
    args.receipt.write_text(json.dumps({"scenes": results, "hfs_version": hou.applicationVersionString(),
                                      "verifier_sha256": sha256(Path(__file__)),
                                      "render_qualification": "not run"}, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results), flush=True)


if __name__ == "__main__":
    main()
