#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Qualify requested AOV denoising through a staged package's actual husk renderer.

Run with that Houdini installation's hython. This starts native renders; source-only
preparation uses --prepare-only and does not count as runtime acceptance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
from package_provenance import verify_staged_package
from gate_clean_install_zip import build_scrubbed_env

EXPRESSION = "C<RD>.*L"
DIRECT = "C<RD>L"
# Explicit false must win over BOTH artist lists. List aliases share one exact
# denoised engine pass, while noisy and denoised storage remain different.
VARS = {
    "color": ("color", False, 4),
    "color_denoise": ("color", True, 4),
    "diffuse_noisy": (EXPRESSION, False, 3),
    "diffuse_alias": (EXPRESSION, False, 3),
    "diffuse_denoised": (EXPRESSION, True, 3),
    "diffuse_karma": (EXPRESSION, None, 3),
    "diffuse_cycles": (EXPRESSION, None, 3),
    "glossy_noisy": ("C<RG>.*L", False, 3),
    "glossy_denoised": ("C<RG>.*L", True, 3),
    "direct_noisy": (DIRECT, False, 3),
    "direct_denoised": (DIRECT, True, 3),
    "unoccluded_noisy": ("unoccluded;" + DIRECT, False, 3),
    "unoccluded_denoised": ("unoccluded;" + DIRECT, True, 3),
    "shadow_noisy": ("shadow;" + DIRECT, False, 3),
    "shadow_denoised": ("shadow;" + DIRECT, True, 3),
    "holdout_noisy": ("holdout;" + DIRECT, False, 4),
    "holdout_denoised": ("holdout;" + DIRECT, True, 4),
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare_scene(path: Path, samples: int, seed: int, denoise: bool,
                  denoiser: str, tint=None, holdout=False) -> dict:
    from pxr import Gf, Sdf, Usd
    source = ROOT / "tests/usd_scenes/lpe/arbitrary_tagged_paths.usda"
    stage = Usd.Stage.Open(str(source))
    stage = Usd.Stage.Open(stage.Flatten())
    settings = stage.GetPrimAtPath("/Render/rendersettings")
    def attr(prim, name, kind, value):
        prim.CreateAttribute(name, kind, custom=True).Set(value)
    for name, kind, value in (
        ("cycles:samples", Sdf.ValueTypeNames.Int, samples),
        ("cycles:seed", Sdf.ValueTypeNames.Int, seed),
        ("cycles:use_adaptive_sampling", Sdf.ValueTypeNames.Bool, False),
        ("cycles:use_denoising", Sdf.ValueTypeNames.Bool, denoise),
        ("cycles:denoiser", Sdf.ValueTypeNames.Token, denoiser),
        ("cycles:denoise_aovs", Sdf.ValueTypeNames.String, "diffuse_noisy diffuse_cycles"),
        ("karma:global:imagefilter", Sdf.ValueTypeNames.String,
         json.dumps([["denoise", {"aovs": ["diffuse_noisy", "diffuse_karma"]}]])),
    ):
        attr(settings, name, kind, value)
    paths = []
    for name, (expression, requested, channels) in VARS.items():
        prim = stage.DefinePrim("/Render/Vars/" + name, "RenderVar")
        attr(prim, "dataType", Sdf.ValueTypeNames.Token, f"color{channels}f")
        attr(prim, "sourceName", Sdf.ValueTypeNames.String, expression)
        attr(prim, "sourceType", Sdf.ValueTypeNames.Token, "raw" if expression == "color" else "lpe")
        attr(prim, "driver:parameters:aov:name", Sdf.ValueTypeNames.String, name)
        attr(prim, "driver:parameters:aov:husk:name", Sdf.ValueTypeNames.String, name)
        if requested is not None:
            attr(prim, "driver:parameters:aov:cycles:denoise", Sdf.ValueTypeNames.Bool, requested)
        paths.append(prim.GetPath())
    product = stage.GetPrimAtPath("/Render/product")
    product.GetRelationship("orderedVars").SetTargets(paths)
    product.GetAttribute("productName").Set(str(path.with_suffix(".exr")))
    if tint is not None:
        # Test the combined lighting/LPE lane: do not alter emitted light power.
        for light_path in ("/World/KeyLight", "/World/FillLight"):
            light = stage.GetPrimAtPath(light_path)
            if not light:
                raise RuntimeError(f"Fixture light missing: {light_path}")
            light.AddAppliedSchema("ShadowAPI")
            attr(light, "inputs:shadow:color", Sdf.ValueTypeNames.Color3f, Gf.Vec3f(*tint))
    if holdout:
        attr(stage.GetPrimAtPath("/World/DiffuseCube"), "cycles:object:is_holdout",
             Sdf.ValueTypeNames.Bool, True)
    stage.GetRootLayer().Export(str(path))
    return {"scene_sha256": sha256(path), "samples": samples, "seed": seed,
            "denoising": denoise, "shadow_color": tint, "holdout": holdout}


def read_aovs(path: Path) -> dict:
    import numpy as np
    import OpenImageIO as oiio
    inp = oiio.ImageInput.open(str(path))
    if not inp:
        raise RuntimeError(f"Cannot open rendered image: {path}")
    result = {}
    try:
        index = 0
        while inp.seek_subimage(index, 0):
            spec = inp.spec()
            data = np.asarray(inp.read_image(oiio.FLOAT), dtype=np.float32).reshape(
                spec.height, spec.width, spec.nchannels)
            names = list(spec.channelnames)
            part = spec.get_string_attribute("name", "")
            for name, (_, _, count) in VARS.items():
                # Accept exact authored part/channel identity only. No expression
                # or ordinal fallback can turn a missing AOV into a passing test.
                indices = [names.index(name + "." + c) for c in "RGBA"[:count]
                           if name + "." + c in names]
                if len(indices) != count and (part == name or (name == "color" and part == "C")):
                    indices = [names.index(c) for c in "RGBA"[:count] if c in names]
                if len(indices) == count:
                    if name in result:
                        raise RuntimeError(f"Duplicate authored AOV {name} in {path}")
                    result[name] = data[..., indices]
            index += 1
    finally:
        inp.close()
    missing = set(VARS) - result.keys()
    if missing:
        raise RuntimeError(f"Missing exact AOV identities in {path}: {sorted(missing)}")
    if any(not np.isfinite(a).all() for a in result.values()):
        raise RuntimeError(f"Non-finite AOV pixels in {path}")
    return result


def compare_images(images: dict) -> list[dict]:
    import numpy as np
    checks = []
    on, off, ref_a, ref_b = (images[k] for k in ("requested", "off", "reference_a", "reference_b"))
    def check(name, passed, **metrics):
        checks.append({"name": name, "pass": bool(passed), **metrics})
    def same(name, a, b, atol=2e-6):
        error = float(np.max(np.abs(a - b)))
        check(name, error <= atol, max_abs_error=error, tolerance=atol)
    same("explicit_false_overrides_both_lists", on["diffuse_noisy"], off["diffuse_noisy"])
    same("noisy_alias_reuses_exact_pass", on["diffuse_noisy"], on["diffuse_alias"])
    same("karma_list_uses_requested_pass", on["diffuse_karma"], on["diffuse_denoised"])
    same("cycles_list_uses_requested_pass", on["diffuse_cycles"], on["diffuse_denoised"])
    same("noisy_beauty_preserved", on["color"], off["color"])
    distinct = float(np.mean(np.square(ref_a["diffuse_noisy"] - ref_a["glossy_noisy"])))
    energy = float(np.mean(np.square(ref_a["diffuse_noisy"])))
    check("different_expressions_preserve_distinct_images", distinct > max(1e-8, energy * 0.01),
          expression_difference_mse=distinct, diffuse_energy=energy)
    for stem in ("diffuse", "glossy", "direct", "unoccluded", "color"):
        noisy_name = "color" if stem == "color" else stem + "_noisy"
        den_name = "color_denoise" if stem == "color" else stem + "_denoised"
        ref = (ref_a[noisy_name][..., :3] + ref_b[noisy_name][..., :3]) * 0.5
        peak = float(np.max(np.abs(ref)))
        mask = np.max(np.abs(ref), axis=-1) > max(1e-5, peak * 0.01)
        check(stem + "_reference_nonempty", peak > 1e-4 and int(mask.sum()) >= 32,
              peak=peak, active_pixels=int(mask.sum()))
        if not mask.any():
            continue
        mse = lambda a, b: float(np.mean(np.square((a - b)[mask]), dtype=np.float64))
        noisy = on[noisy_name][..., :3]
        denoised = on[den_name][..., :3]
        noise_mse = mse(noisy, ref)
        denoise_mse = mse(denoised, ref)
        ref_mse = mse(ref_a[noisy_name][..., :3], ref_b[noisy_name][..., :3]) * 0.25
        change = mse(noisy, denoised)
        check(stem + "_stable_reference", ref_mse < noise_mse * 0.25,
              reference_variance=ref_mse, noisy_mse=noise_mse)
        check(stem + "_denoising_improves_reference_error",
              change > 1e-10 and denoise_mse < noise_mse * 0.95,
              noisy_mse=noise_mse, denoised_mse=denoise_mse, change_mse=change)
    for suffix in ("noisy", "denoised"):
        light, unoccluded = on["direct_" + suffix], on["unoccluded_" + suffix]
        expected = 1 - np.divide(light, unoccluded, out=np.ones_like(light), where=unoccluded != 0)
        same("shadow_uses_matching_" + suffix + "_sources", on["shadow_" + suffix], expected, 2e-5)
    coverage_on, coverage_off = images["holdout_on"], images["holdout_off"]
    same("holdout_alpha_not_denoised", coverage_on["holdout_denoised"][..., 3],
         coverage_off["holdout_noisy"][..., 3])
    alpha = coverage_on["holdout_denoised"][..., 3]
    check("holdout_has_coverage_range", float(alpha.max() - alpha.min()) > 0.1,
          minimum=float(alpha.min()), maximum=float(alpha.max()))
    black, red = images["shadow_black"], images["shadow_red"]
    same("shadowcolor_preserves_unoccluded", black["unoccluded_noisy"], red["unoccluded_noisy"])
    b, r = black["direct_noisy"], red["direct_noisy"]
    delta = r - b
    check("red_shadowcolor_changes_only_red_direct", float(np.max(delta[..., 0])) > 1e-4
          and float(np.max(np.abs(delta[..., 1:]))) < 2e-6,
          red_change=float(np.max(delta[..., 0])), other_change=float(np.max(np.abs(delta[..., 1:]))))
    for label, image in (("black", black), ("red", red)):
        u, d = image["unoccluded_noisy"], image["direct_noisy"]
        expected = 1 - np.divide(d, u, out=np.ones_like(d), where=u != 0)
        same(label + "_shadowcolor_shadow_ratio", image["shadow_noisy"], expected, 2e-5)
    for label in ("black", "red"):
        image = images["shadow_" + label + "_denoised"]
        u, d = image["unoccluded_denoised"], image["direct_denoised"]
        expected = 1 - np.divide(d, u, out=np.ones_like(d), where=u != 0)
        same(label + "_shadowcolor_denoised_shadow_ratio", image["shadow_denoised"], expected, 2e-5)
    same("shadowcolor_preserves_denoised_unoccluded",
         images["shadow_black_denoised"]["unoccluded_denoised"],
         images["shadow_red_denoised"]["unoccluded_denoised"])
    return checks


def invocation_checks(log: str, enabled: bool, denoiser: str = "OPTIX") -> list[dict]:
    records = []
    for line in log.splitlines():
        if "HDCYCLES_DENOISE_PASS " in line:
            fields = dict(re.findall(r"(\w+)=(\S*)", line))
            for key in ("name", "lpe", "group"):
                fields[key] = bytes.fromhex(fields.get(key + "_hex", "")).decode("utf-8")
            records.append(fields)
    if not enabled:
        return [{"name": "disabled_has_no_engine_denoise_invocations", "pass": not records}]
    expected = {EXPRESSION, "C<RG>.*L", DIRECT, "unoccluded;" + DIRECT}
    completed = {r.get("lpe") for r in records if r.get("event") == "complete"}
    engines = {r.get("engine") for r in records}
    return [{"name": "engine_completed_requested_expressions", "pass": expected <= completed,
             "expected": sorted(expected), "completed": sorted(completed)},
            {"name": "requested_native_denoiser_invoked", "pass": bool(engines) and engines <= (
                {"OPTIX"} if denoiser == "OPTIX" else {"OIDN", "OIDN_GPU"}), "engines": sorted(engines)},
            {"name": "engine_noisy_denoised_offsets_are_distinct", "pass": bool(records) and all(
                r.get("noisy_offset") != r.get("denoised_offset") for r in records)}]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--husk", type=Path, required=True)
    parser.add_argument("--denoiser", choices=("OPTIX", "OIDN"), default="OPTIX")
    parser.add_argument("--reference-samples", type=int, default=1024)
    parser.add_argument("--timeout-seconds", type=int, default=600)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    if args.reference_samples < 256:
        parser.error("Independent reference controls require at least 256 samples each")
    out = args.out_dir.resolve()
    if out.exists() and any(out.iterdir()):
        parser.error("Use a fresh output directory to prevent stale render acceptance")
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"gate": "lpe_requested_denoise", "status": "fail", "runs": [], "checks": []}
    try:
        manifest, _, manifest_bytes = verify_staged_package(ROOT, args.package_dir)
        receipt.update(build=manifest["build"], package_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
                       package_dir=str(args.package_dir.resolve()), husk=str(args.husk.resolve()))
        env = build_scrubbed_env(args.package_dir, out / "prefs", ROOT)
        env.update(HDCYCLES_DENOISE_OUTPUT_DIAG="1", HDCYCLES_DENOISE_DIAGNOSTICS="1")
        cases = [("requested", 8, 42, True, None, False), ("off", 8, 42, False, None, False),
                 ("reference_a", args.reference_samples, 731, False, None, False),
                 ("reference_b", args.reference_samples, 1709, False, None, False),
                 ("holdout_on", 8, 42, True, None, True),
                 ("holdout_off", 8, 42, False, None, True),
                 ("shadow_black", 128, 42, False, (0, 0, 0), False),
                 ("shadow_red", 128, 42, False, (1, 0, 0), False),
                 ("shadow_black_denoised", 128, 42, True, (0, 0, 0), False),
                 ("shadow_red_denoised", 128, 42, True, (1, 0, 0), False)]
        images = {}
        for name, samples, seed, enabled, tint, holdout in cases:
            scene = out / (name + ".usda")
            record = {"name": name, **prepare_scene(scene, samples, seed, enabled, args.denoiser, tint, holdout)}
            receipt["runs"].append(record)
            if args.prepare_only:
                continue
            command = [str(args.husk), "-R", "HdCyclesPlugin", "-r", "192", "108",
                       "-s", "/Render/rendersettings", "-o", str(scene.with_suffix(".exr")), str(scene)]
            start = time.perf_counter()
            result = subprocess.run(command, env=env, capture_output=True, text=True,
                                    timeout=args.timeout_seconds, check=False)
            log = result.stdout + "\n" + result.stderr
            (out / (name + ".log")).write_text(log, encoding="utf-8")
            record.update(command=command, returncode=result.returncode, elapsed_seconds=time.perf_counter() - start)
            if result.returncode:
                raise RuntimeError(f"Native husk failed for {name}; see its retained log")
            image = scene.with_suffix(".exr")
            record["image_sha256"] = sha256(image)
            images[name] = read_aovs(image)
            actual_samples = [int(s) for s in re.findall(r"HDCYCLES_AOV_SOURCE [^\n]* samples=(\d+)", log)]
            receipt["checks"].append({"name": "actual_render_sample_count", "run": name,
                "pass": bool(actual_samples) and max(actual_samples) == samples,
                "requested": samples, "observed_maximum": max(actual_samples, default=0)})
            receipt["checks"].append({"name": "native_backend_active", "run": name,
                "pass": "HDCYCLES_ACTIVE_RENDER backend=" + env["CYCLES_DEVICE"] in log})
            resource_roots = re.findall(
                r"HDCYCLES_GPU_DIAGNOSTICS plugin_before_path_init resource=.*? root=(.*?) user=", log)
            record["active_plugin_resource_roots"] = resource_roots
            receipt["checks"].append({"name": "active_plugin_resources_from_staged_package", "run": name,
                "pass": bool(resource_roots) and all(Path(p).resolve().is_relative_to(
                    args.package_dir.resolve()) for p in resource_roots)})
            receipt["checks"].extend(dict(check, run=name) for check in invocation_checks(log, enabled, args.denoiser))
            if name == "requested":
                sources = dict(re.findall(r"HDCYCLES_AOV_SOURCE authored=(\S+) source=(\S+)", log))
                receipt["aov_sources"] = sources
                receipt["checks"].append({"name": "actual_noisy_and_denoised_sources_distinct",
                    "pass": bool(sources.get("diffuse_noisy")) and bool(sources.get("diffuse_denoised"))
                    and sources["diffuse_noisy"] != sources["diffuse_denoised"]
                    and sources.get("diffuse_alias") == sources["diffuse_noisy"]
                    and sources.get("diffuse_karma") == sources["diffuse_denoised"]
                    and sources.get("diffuse_cycles") == sources["diffuse_denoised"]})
        if args.prepare_only:
            receipt["status"] = "prepared_not_run"
        else:
            receipt["checks"].extend(compare_images(images))
            receipt["status"] = "pass" if all(c["pass"] for c in receipt["checks"]) else "fail"
    except Exception as exc:
        receipt["error"] = str(exc)
    (out / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps({"status": receipt["status"], "receipt": str(out / "receipt.json")}))
    return 0 if receipt["status"] in ("pass", "prepared_not_run") else 1


if __name__ == "__main__":
    raise SystemExit(main())
