# SPDX-License-Identifier: Apache-2.0
"""Executed by husk --prerender-script, in the renderer's own process."""
import json
import os
from pathlib import Path

import hou

hip = Path(os.environ["HC_GALLERY_COP_HIP"]).resolve(strict=True)
hou.hipFile.load(str(hip), suppress_save_prompt=True, ignore_load_warnings=True)
node = hou.node("/img/gallery_live_cop/source")
if node is None or node.type().category().name() != "Cop":
    raise RuntimeError("The in-process native Copernicus graph did not load")
if tuple(node.parent().parmTuple("res").eval()) != (4096, 4096):
    raise RuntimeError("The Copernicus workload is not 4096 square")
proof = {"pid": os.getpid(), "hip": str(hip), "node": node.path(),
         "category": node.type().category().name(), "resolution": [4096, 4096],
         "loaded_into_husk_process": True, "cooked": False}
if os.environ.get("HC_GALLERY_COP_EDIT") == "1":
    node.parmTuple("even").set((1, 0, 0, 1))
    proof["edited"] = True
Path(os.environ["HC_GALLERY_COP_PRELOAD_RECEIPT"]).write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
print("HC_GALLERY_COP_PRELOAD " + json.dumps(proof), flush=True)
if os.environ.get("HC_GALLERY_PRELOAD_PROBE_ONLY") == "1":
    # The CPU-only proof intentionally ends before any renderer or COP cook.
    raise RuntimeError("HC_GALLERY_PRELOAD_PROBE_STOP_BEFORE_RENDER")
