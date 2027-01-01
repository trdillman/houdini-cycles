#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Cook real Solaris filter VOPs, persist edits, and render causal CPU images."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from gate2_causal_ablations import make_env, oiio_diff_metrics, oiio_stats, render
from instanced_lights_runtime import make_scene


def make_filter_scene(path: Path, case: str, out: Path) -> dict[str, bool]:
    import hou
    from pxr import Sdf, Usd, UsdLux

    base = out / "base.usda"
    if not base.exists():
        make_scene(base, "sphere", False, count=1)
    if case == "none":
        path.write_bytes(base.read_bytes())
        return {"baseline_exists": True}
    hou.hipFile.clear(suppress_save_prompt=True)
    root = hou.node("/stage")
    source = root.createNode("sublayer", "source")
    source.parm("filepath1").set(str(base))
    library = root.createNode("lightfilterlibrary", "filters")
    library.setInput(0, source)
    library.parm("assign1").set(1)
    library.parm("lightpath1").set("/World/Light0")
    kind = "gobo" if case.startswith("gobo") else (
        "barndoor" if case == "barndoor" else "attenuation" if case == "attenuation" else "gel")
    node = library.createNode("kma_lfilter_" + kind, "Filter")
    node.setMaterialFlag(True)
    checks = {"real_filter_vop": node.type().name() == "kma_lfilter_" + kind}
    if case in ("quarter", "linked_target", "linked_none", "relationship_removed"):
        node.parm("intensity").set(.25)
    elif case == "red":
        node.parmTuple("tint").set((1, 0, 0))
    elif case == "exposure":
        node.parm("exposure").set(1)
    elif case.startswith("connected"):
        value = library.createNode("mtlxconstant", "Multiplier")
        value.parm("value").set(.25 if case == "connected_quarter" else 1)
        node.setInput(node.inputNames().index("intensity"), value)
    elif case.startswith("gobo"):
        image = out / (case + ".ppm")
        pixel = b"\xff\xff\xff" if case == "gobo_white" else b"\0\0\0"
        image.write_bytes(b"P6\n4 4\n255\n" + pixel * 16)
        node.parm("map").set(str(image))
        node.parm("wrap").set("repeat")
    elif case == "barndoor":
        node.parm("left").set(1)
    elif case == "attenuation":
        node.parm("style").set("none")
    stage = library.stage()
    prim = stage.GetPrimAtPath("/lightFilters/Filter")
    checks["filter_cooks"] = bool(prim)
    checks["relationship_cooks"] = Sdf.Path("/lightFilters/Filter") in (
        stage.GetPrimAtPath("/World/Light0").GetRelationship("light:filters").GetTargets())
    if case.startswith("connected"):
        checks["materialx_connection_cooks"] = bool(
            prim.GetAttribute("inputs:intensity").GetConnections())
    if case == "quarter":
        checks["edited_value_cooks"] = prim.GetAttribute("inputs:intensity").Get() == .25
        hip = out / "filter_artist_edit.hip"
        hou.hipFile.save(str(hip))
        hou.hipFile.clear(suppress_save_prompt=True)
        hou.hipFile.load(str(hip), suppress_save_prompt=True)
        library = hou.node("/stage/filters")
        stage = library.stage()
        checks["edit_survives_reopen"] = (
            stage.GetPrimAtPath("/lightFilters/Filter").GetAttribute("inputs:intensity").Get() == .25)
    stage.Flatten().Export(str(path))
    authored = Usd.Stage.Open(str(path))
    if case == "relationship_removed":
        UsdLux.LightAPI(authored.GetPrimAtPath("/World/Light0")).GetFiltersRel().ClearTargets(True)
    if case in ("linked_target", "linked_none"):
        collection = Usd.CollectionAPI.Apply(authored.GetPrimAtPath("/lightFilters/Filter"), "filterLink")
        collection.CreateIncludeRootAttr(False)
        collection.CreateIncludesRel().SetTargets(
            [Sdf.Path("/World/Target")] if case == "linked_target" else [])
    authored.GetRootLayer().Save()
    return checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--generate-only", action="store_true")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    cases = ("none", "quarter", "red", "exposure", "connected_quarter", "connected_one",
             "gobo_white", "gobo_black", "barndoor", "attenuation", "linked_target",
             "linked_none", "relationship_removed")
    checks, authoring, metrics, stats, images, errors = {}, {}, {}, {}, {}, {}
    env = make_env(args.package_dir.resolve(), out / "prefs")
    env["CYCLES_DEVICE"] = "CPU"
    for case in cases:
        scene, image, log = (out / (case + suffix) for suffix in (".usda", ".exr", ".log"))
        authoring[case] = make_filter_scene(scene, case, out)
        if args.generate_only:
            continue
        ok, elapsed, error = render(scene, image, env, res=(96, 72), use_gpu=False, log_path=log)
        diagnostics = log.read_text(encoding="utf-8", errors="replace")
        rejected = ("HDCYCLES_MATERIAL_REJECTED", "could not be translated", "MaterialX libraries not found",
                    "No input ", "No output ", "No value ")
        if not ok or any(message in diagnostics for message in rejected):
            errors[case] = error or "Renderer rejected a filter graph"
        else:
            images[case], stats[case] = image, oiio_stats(image)
        print(f"{case}: {'rendered' if case in images else 'FAILED'} ({elapsed} ms)", flush=True)
    if not args.generate_only and not errors:
        baseline = sum(stats["none"]["mean"][:3])
        checks["baseline_nonblack"] = baseline > .005
        for case, factor in (("quarter", .25), ("connected_quarter", .25), ("exposure", 2)):
            ratio = sum(stats[case]["mean"][:3]) / max(baseline, 1e-12)
            metrics[case + ":ratio"] = ratio
            checks[case + ":scales_energy"] = abs(ratio - factor) < .05 * factor
        for case, same in (("connected_one", True), ("gobo_white", True),
                           ("relationship_removed", True), ("linked_none", True),
                           ("barndoor", False), ("attenuation", False), ("linked_target", False)):
            metric = oiio_diff_metrics(images["none"], images[case])
            metrics[case] = metric
            checks[case + ":causal"] = metric["rms_reported"] and (
                metric["rms_error"] < .0001 if same else metric["rms_error"] > .001)
        checks["black_gobo_blocks_light"] = max(stats["gobo_black"]["max"][:3]) < .00001
        red = stats["red"]["mean"][:3]
        checks["gel_tints_red"] = red[0] > .001 and red[1] < .00001 and red[2] < .00001
        checks["finite_images"] = all(data["raw_rc"] == 0 and data["mean"] and
                                      data["finite"] == 96 * 72 * len(data["mean"])
                                      for data in stats.values())
    binary_hashes = {str(path.relative_to(args.package_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
                     for path in args.package_dir.rglob("hdCycles.dll")}
    authoring_passed = all(all(data.values()) for data in authoring.values())
    receipt = dict(source_sha=args.source_sha, binary_sha256=binary_hashes, device="CPU",
                   authoring=authoring, authoring_passed=authoring_passed, checks=checks, metrics=metrics,
                   stats=stats, errors=errors, generated_only=args.generate_only,
                   passed=not args.generate_only and authoring_passed and not errors and bool(checks)
                          and all(checks.values()))
    (out / "light_filters_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if args.generate_only and authoring_passed or receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
