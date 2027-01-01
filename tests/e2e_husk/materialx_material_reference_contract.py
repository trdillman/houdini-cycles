#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Native custom-material lowering contracts; optional bounded Karma CPU images.

This focused regression is separate from the complete official corpus gate.
Each edited source variant is authored in a fresh SDK process and retained.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import sys

from materialx_corpus_author import (author_selected_document, digest,
    enrich_scene_evidence, portable_value, prepare_document_scope, verify_source_contract)
from runtime_command import run_logged_command


def child(args) -> dict:
    import MaterialX as mx
    from pxr import Gf, Usd
    source = args.corpus_dir / "resources/Materials/TestSuite/stdlib/definition/surfacematerial_definition.mtlx"
    document = mx.createDocument(); mx.readFromXmlFile(document, str(source))
    library = mx.createDocument()
    mx.loadLibraries(["libraries"], mx.FileSearchPath(str(args.corpus_dir)), library)
    document.setDataLibrary(library)
    original = document.getNodeGraph("NG_mymaterial").getNode("standard_surface").getInput("base_color")
    if args.variant == "ablation":
        original.setValueString("0.05,0.05,1.0")
    edited = args.out_dir / "selected_source.mtlx"
    mx.writeToXmlFile(document, str(edited))
    scope = prepare_document_scope(document, edited, args.out_dir, args.corpus_dir)
    os.environ["PXR_MTLX_PLUGIN_SEARCH_PATHS"] = scope["directory"]
    os.environ["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(args.corpus_dir / "libraries")
    item = author_selected_document(document, "mymaterial_instance", edited,
        args.out_dir / "authoring", args.corpus_dir, library)
    enrich_scene_evidence(item, library, scope, args.corpus_dir)
    reference = item["karma_reference"]
    contract = reference["lowering"]["body_contract"]
    path = contract["authored_paths"]["NG_mymaterial/standard_surface"]
    operand = [value for value in reference["expected_literals"]
               if value["to"] == path and value["input"] == "base_color"]
    if len(operand) != 1:
        raise RuntimeError("Native reference lost the selected implementation operand")
    # Prove that independent source validation rejects an unchanged/default
    # reference substituted after native expansion.
    negative_path = args.out_dir / "default_reference.usda"
    Usd.Stage.Open(reference["scene"]).Flatten().Export(str(negative_path))
    negative_stage = Usd.Stage.Open(str(negative_path))
    negative_stage.GetPrimAtPath(path).GetAttribute("inputs:base_color").Set(Gf.Vec3f(0, 0, 0))
    negative_stage.GetRootLayer().Save()
    negative_stage.GetRootLayer().Reload(True)
    negative = copy.deepcopy(reference)
    for value in negative["expected_literals"]:
        attribute = negative_stage.GetPrimAtPath(value["to"]).GetAttribute("inputs:" + value["input"])
        value["value"] = portable_value(attribute.Get())
        value["color_space"] = attribute.GetColorSpace()
    mapping = {logical: authored.rsplit("/", 1)[-1]
               for logical, authored in contract["authored_paths"].items()}
    rejected = False
    try:
        verify_source_contract(contract, negative, mapping)
    except RuntimeError:
        rejected = True
    if not rejected:
        raise RuntimeError("Disconnected/default reference negative control was accepted")
    return {"status": "pass", "variant": args.variant, "source": str(edited),
        "source_sha256": digest(edited), "original_official_source_sha256": digest(source),
        "source_edited": args.variant == "ablation", "native": item,
        "observed_operand": operand[0], "default_reference_rejected": rejected,
        "default_reference_scene": str(negative_path), "default_reference_sha256": digest(negative_path)}


def clean(command: dict) -> bool:
    return command["returncode"] == 0 and not command["timed_out"] and not command["cleanup"]["errors"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--husk", type=Path)
    parser.add_argument("--oiiotool", type=Path)
    parser.add_argument("--variant", choices=("baseline", "ablation"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.corpus_dir = args.corpus_dir.resolve(); args.out_dir = args.out_dir.resolve()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    if any(args.out_dir.iterdir()):
        parser.error("Use a fresh output directory")
    receipt = {"status": "fail", "scope": "focused_material_reference_contract",
        "complete_corpus": False, "rendered": False, "errors": [], "variants": [],
        "author_source_sha256": digest(Path(__file__).with_name("materialx_corpus_author.py")),
        "contract_source_sha256": digest(Path(__file__))}
    try:
        if args.variant:
            receipt = child(args)
        else:
            for variant in ("baseline", "ablation"):
                directory = args.out_dir / variant
                env = os.environ.copy()
                env.update(HOUDINI_NO_ENV_FILE="1", HOUDINI_MAXTHREADS="2",
                    HOUDINI_USER_PREF_DIR=str(args.out_dir / (variant + "_preferences/__HVER__")))
                command = run_logged_command([sys.executable, str(Path(__file__)), "--corpus-dir", str(args.corpus_dir),
                    "--out-dir", str(directory), "--variant", variant],
                    args.out_dir / (variant + ".log"), timeout=300, env=env).receipt()
                if not clean(command):
                    raise RuntimeError("Native material reference authoring failed: " + variant)
                result = json.loads((directory / "material_reference_contract.json").read_text())
                if result["status"] != "pass":
                    raise RuntimeError("Native source contract failed: " + variant)
                result["command"] = command
                receipt["variants"].append(result)
            baseline, ablation = receipt["variants"]
            if baseline["observed_operand"]["value"] == ablation["observed_operand"]["value"]:
                raise RuntimeError("Implementation operand edit did not reach the native reference")
            if baseline["native"]["custom_library"]["sha256"] == ablation["native"]["custom_library"]["sha256"]:
                raise RuntimeError("Original Cycles implementation scope ignored its source edit")
            if args.husk or args.oiiotool:
                if not args.husk or not args.oiiotool:
                    raise RuntimeError("Both --husk and --oiiotool are required for native images")
                images = []
                for result in receipt["variants"]:
                    name = result["variant"]
                    reference = result["native"]["karma_reference"]
                    env = os.environ.copy()
                    env.update(HOUDINI_NO_ENV_FILE="1", HOUDINI_MAXTHREADS="2",
                        HOUDINI_USER_PREF_DIR=str(args.out_dir / (name + "_render_preferences/__HVER__")),
                        PXR_MTLX_STDLIB_SEARCH_PATHS=str(args.corpus_dir / "libraries"),
                        PXR_MTLX_PLUGIN_SEARCH_PATHS=reference["custom_library"]["directory"])
                    image = args.out_dir / (name + ".exr")
                    render = run_logged_command([str(args.husk), "-R", "BRAY_HdKarma", "-r", "64", "64", "-s",
                        "/Render/Settings", "-o", str(image), reference["scene"]],
                        args.out_dir / (name + ".render.log"), timeout=300, env=env).receipt()
                    text = Path(render["log_path"]).read_text(errors="replace")
                    if not clean(render) or not image.is_file() or re.search(
                            r"Unhandled node type|Invalid shader|failed to compile|fallback", text, re.I):
                        raise RuntimeError("Native Karma rejected the lowered source: " + name)
                    stats = run_logged_command([str(args.oiiotool), "--stats", str(image)],
                        args.out_dir / (name + ".stats.log"), timeout=60, env=env).receipt()
                    stats_text = Path(stats["log_path"]).read_text(errors="replace")
                    finite = all(re.search(r"Stats " + field + r":\s*0 0 0 0\s", stats_text)
                                 for field in ("NanCount", "InfCount"))
                    if not clean(stats) or not finite:
                        raise RuntimeError("Native Karma reference is not finite")
                    result["render"] = {"command": render, "stats": stats, "image": str(image),
                        "image_sha256": digest(image), "scene_sha256": digest(Path(reference["scene"])), "finite": True}
                    images.append(str(image))
                difference = run_logged_command([str(args.oiiotool), "-v", *images, "--diff"],
                    args.out_dir / "difference.log", timeout=60).receipt()
                match = re.search(r"RMS error\s*=\s*([-+\d.eE]+)", Path(difference["log_path"]).read_text())
                if (difference["returncode"] not in (0, 1, 2) or difference["timed_out"] or
                        difference["cleanup"]["errors"] or not match or float(match[1]) <= .005):
                    raise RuntimeError("Native reference pixels did not respond to the implementation edit")
                receipt.update(rendered=True, difference={"command": difference, "rms": float(match[1])},
                    native_binary_sha256={str(path): digest(path) for path in (args.husk, args.oiiotool)})
            receipt["status"] = "pass"
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        receipt.setdefault("errors", []).append(str(error))
    (args.out_dir / "material_reference_contract.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps({"status": receipt["status"], "out_dir": str(args.out_dir)}), flush=True)
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
