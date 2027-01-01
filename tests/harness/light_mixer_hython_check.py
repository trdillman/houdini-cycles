#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Real Solaris light-mixer author/cook/edit/save/reopen; never render or launch GUI."""
from __future__ import annotations
import argparse
import hashlib
import importlib
import json
from pathlib import Path
import sys

import hou
from pxr import Usd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini/python3.11libs"))
import cycles_houdini
cycles_houdini.__path__.insert(0, str(ROOT / "houdini/python3.11libs/cycles_houdini"))
sys.modules.pop("cycles_houdini.light_mixer", None)
mixer = importlib.import_module("cycles_houdini.light_mixer")


def run(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    assert Path(mixer.__file__).resolve().is_relative_to(ROOT)
    source = hou.node("/stage").createNode("pythonscript", "mixer_source")
    source.parm("python").set('''import hou
from pxr import Sdf, UsdLux
stage = hou.pwd().editableStage()
for path, intensity, group in (('/World/Key', 2, 'key'), ('/World/Fill', 3, 'fill')):
    light = UsdLux.SphereLight.Define(stage, path)
    light.CreateIntensityAttr(intensity)
    light.CreateExposureAttr(1)
    light.GetPrim().CreateAttribute('inputs:cycles:light_group', Sdf.ValueTypeNames.Token).Set(group)
''')
    source.cook(force=True)
    assert not source.errors(), source.errors()
    source.setDisplayFlag(True)
    state = mixer.LightMixerState(mixer.discover_lights_from_stage(source.stage()))
    assert state.lightgroups() == ["fill", "key"]
    state.set_color("/World/Key", (.2, .8, 1.4))
    state.set_exposure("/World/Key", 2)
    edit = mixer.apply_state_to_lop(state, source)
    edit_path = edit.path()
    stage = edit.stage()
    key = stage.GetPrimAtPath("/World/Key")
    assert key.GetAttribute("inputs:intensity").Get() == 2
    assert key.GetAttribute("inputs:exposure").Get() == 2
    assert abs(key.GetAttribute("inputs:color").Get()[2] - 1.4) < 1e-5
    assert key.GetAttribute("inputs:karma:light:lpetag").Get() == "key"
    state.toggle_mute("/World/Key")
    assert mixer.apply_state_to_lop(state, edit).path() == edit_path
    assert edit.stage().GetPrimAtPath("/World/Key").GetAttribute("inputs:intensity").Get() == 0
    refreshed = mixer.LightMixerState(mixer.discover_lights_from_stage(edit.stage()))
    assert refreshed.get("/World/Key").intensity == 2
    assert refreshed.get("/World/Key").muted
    refreshed.toggle_mute("/World/Key")
    refreshed.toggle_solo("/World/Key")
    mixer.apply_state_to_lop(refreshed, edit)
    assert edit.stage().GetPrimAtPath("/World/Fill").GetAttribute("inputs:intensity").Get() == 0
    assert edit.stage().GetPrimAtPath("/World/Key").GetAttribute("inputs:intensity").Get() == 2
    # Updates through a downstream artist node must not rewire into a cycle.
    downstream = source.parent().createNode("null", "after_mixer")
    downstream.setInput(0, edit)
    downstream.setDisplayFlag(True)
    refreshed.toggle_solo("/World/Key")
    assert mixer.apply_state_to_lop(refreshed, downstream).path() == edit_path
    assert downstream.isDisplayFlagSet()
    assert downstream.stage().GetPrimAtPath("/World/Fill").GetAttribute("inputs:intensity").Get() == 3
    assert source.stage().GetPrimAtPath("/World/Key").GetAttribute("inputs:exposure").Get() == 1
    hip = out / "mixer.hip"
    downstream_path = downstream.path()
    hou.hipFile.save(str(hip))
    hou.hipFile.load(str(hip), suppress_save_prompt=True)
    saved = hou.node(downstream_path).stage()
    assert saved.GetPrimAtPath("/World/Key").GetAttribute("inputs:exposure").Get() == 2
    scene = out / "mixer.usda"
    saved.Export(str(scene))
    reopened = Usd.Stage.Open(str(scene))
    assert reopened.GetPrimAtPath("/World/Fill").GetAttribute("inputs:intensity").Get() == 3
    assert reopened.GetPrimAtPath("/World/Key").GetAttribute("cycles:mixer:intensity").Get() == 2
    return {"houdini": hou.applicationVersionString(), "rendered": False, "gui": False,
            "implementation": str(Path(mixer.__file__).resolve()),
            "implementation_sha256": hashlib.sha256(Path(mixer.__file__).read_bytes()).hexdigest(),
            "checks": {name: True for name in ("actual_lop_cook", "hdr_tint", "exposure_not_doubled",
              "mute_authors_zero", "solo_authors_other_zero", "refresh_preserves_base",
              "same_layer_updated", "downstream_preserved", "source_unchanged", "hip_save_reopen", "usd_save_reopen")},
            "passed": True, "limits": "Author/cook lifecycle only; actual widget and viewport causal rendering require the leased GUI gate."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    receipt = run(args.output_dir.resolve())
    (args.output_dir / "light_mixer_authoring_receipt.json").write_text(json.dumps(receipt, indent=2))
    print(json.dumps(receipt))
