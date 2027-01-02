#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run with Houdini's hython; prepare a content-bound frame and invoke husk."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

_source_package = Path(__file__).resolve().parents[2] / "houdini" / "python3.11libs" / "cycles_houdini"
sys.path.insert(0, str(_source_package.parent))
import cycles_houdini
# Houdini startup may have already imported another installation.
cycles_houdini.__path__.insert(0, str(_source_package))
_loaded_checkpoint = sys.modules.get("cycles_houdini.checkpoint")
if _loaded_checkpoint is not None and Path(_loaded_checkpoint.__file__).resolve() != (_source_package / "checkpoint.py").resolve():
    del sys.modules["cycles_houdini.checkpoint"]
from cycles_houdini.checkpoint import prepare_render


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--settings", required=True)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--frame", type=float, default=1)
    parser.add_argument("--interval", type=float, default=60)
    parser.add_argument("--max-mb", type=int, default=8192)
    parser.add_argument("--time-limit", type=float)
    parser.add_argument("--dependency", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--husk", type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    husk = args.husk
    if husk is None:
        executable = "husk.exe" if os.name == "nt" else "husk"
        hfs = os.environ.get("HFS")
        husk = Path(hfs) / "bin" / executable if hfs else Path(shutil.which(executable) or executable)
    # The prepared stage lives beside its manifest/checkpoint so interrupted
    # jobs retain the exact input identity. The source stage is never modified.
    render_layer = Path(str(args.checkpoint.resolve()) + ".render.usda")
    result = prepare_render(args.source, render_layer, args.settings, args.checkpoint,
                            frame=args.frame, resume=args.resume, interval=args.interval,
                            max_payload_mb=args.max_mb, time_limit=args.time_limit,
                            extra_dependencies=args.dependency)
    print(json.dumps(result), flush=True)
    if args.prepare_only:
        return 0
    command = [str(husk), "-R", "HdCyclesPlugin", "-s", args.settings,
               "-f", str(args.frame), str(render_layer)]
    if args.output is not None:
        command.extend(["-o", str(args.output)])
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
