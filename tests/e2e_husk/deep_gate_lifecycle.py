#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Real same-session deep camera/cache and rejected native checkpoint checks."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import re
import subprocess


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_sequence_scripts(directory: Path) -> tuple[Path, Path]:
    before, after = directory / "before_frame.py", directory / "after_frame.py"
    before.write_text('''from pxr import Gf, Usd
layer = stage.GetSessionLayer()
data = dict(layer.customLayerData)
number = int(data.get("hcDeepGateFrame", 0)) + 1
data["hcDeepGateFrame"] = number
layer.customLayerData = data
if number == 2:
    with Usd.EditContext(stage, layer):
        stage.GetPrimAtPath("/World/CameraFar").GetAttribute("xformOp:translate").Set(Gf.Vec3d(0, 0, 10))
print("HC_DEEP_GATE_FRAME_BEGIN", number, flush=True)
''', encoding="utf-8")
    after.write_text('''import json, shutil
from pathlib import Path
directory = Path(''' + repr(str(directory)) + ''')
number = int(stage.GetSessionLayer().customLayerData["hcDeepGateFrame"])
files = {}
for name in ("distinct_front.deep.exr", "distinct_front.beauty.exr",
             "distinct_far.deep.exr", "distinct_far.beauty.exr"):
    source = directory / name
    if source.is_file():
        shutil.copy2(source, directory / ("frame%d." % number + name))
        files[name] = {"mtime_ns": source.stat().st_mtime_ns, "bytes": source.stat().st_size}
(directory / ("frame%d.json" % number)).write_text(json.dumps(files), encoding="utf-8")
print("HC_DEEP_GATE_FRAME_END", number, flush=True)
''', encoding="utf-8")
    return before, after


def run_lifecycle_checks(root: Path, out: Path, args, environment: dict) -> tuple[list, list]:
    checks, renders = [], []
    env = environment.copy()
    env["HDCYCLES_DEEP_DIAGNOSTICS"] = "1"
    base_command = [str(args.husk.resolve()), "-R", "HdCyclesPlugin", "--lock-random", "17"]
    if args.device != "CPU":
        base_command.append("--gpu")

    def run(command: list[str], directory: Path, label: str) -> tuple[int, str]:
        directory.mkdir(exist_ok=True)
        preferences = directory / "preferences"
        preferences.mkdir(exist_ok=True)
        env["HOUDINI_USER_PREF_DIR"] = str(preferences)
        try:
            proc = subprocess.run(command, cwd=directory, env=env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                timeout=args.timeout, check=False)
            code, text = proc.returncode, proc.stdout
        except subprocess.TimeoutExpired:
            code, text = -1, f"husk exceeded {args.timeout} seconds"
        (directory / (label + ".log")).write_text(text, encoding="utf-8")
        renders.append({"id": label, "command": command, "returncode": code,
                        "status": "pass" if code == 0 else "fail"})
        return code, text

    # One real husk process, persistent delegate (the SDK's documented default),
    # no time samples, no render-product edits, and a fixed random seed. Only the
    # far camera changes at frame 2. Frame 3 leaves all rendering inputs alone.
    sequence = out / "camera_sequence"
    sequence.mkdir(exist_ok=True)
    for name in ("distinct_front.deep.exr", "distinct_front.beauty.exr", "distinct_far.deep.exr", "distinct_far.beauty.exr"):
        (sequence / name).unlink(missing_ok=True)
        for frame in (1, 2, 3):
            (sequence / (f"frame{frame}." + name)).unlink(missing_ok=True)
            (sequence / f"frame{frame}.json").unlink(missing_ok=True)
    before, after = write_sequence_scripts(sequence)
    code, text = run(base_command + ["-f", "1", "-n", "3", "--restart-delegate", "0",
        "--preframe-script", str(before), "--postframe-script", str(after),
        str(root / "tests/usd_scenes/deep/distinct_products.usda")], sequence, "camera_sequence")
    for frame, depth in ((1, 7), (2, 8), (3, 8)):
        deep, beauty = (sequence / f"frame{frame}.distinct_far.deep.exr",
                        sequence / f"frame{frame}.distinct_far.beauty.exr")
        check = {"name": f"camera_frame_{frame}", "status": "fail", "expected_camera_z": depth}
        if code == 0 and deep.is_file() and beauty.is_file():
            verification = subprocess.run([str(args.verifier.resolve()), str(deep), str(beauty),
                "--expect-full", "96", "64", "--expect-data", "24", "8", "48", "48",
                "--expect-aspect", "1.25", "--expect-front-z", str(depth)], env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
            (sequence / f"frame{frame}.verify.log").write_text(verification.stdout + verification.stderr, encoding="utf-8")
            if verification.returncode == 0:
                check.update(status="pass", metrics=json.loads(verification.stdout.strip().splitlines()[-1]),
                             deep_sha256=digest(deep), beauty_sha256=digest(beauty))
        checks.append(check)
    cache = {"name": "same_session_repeated_execute", "status": "fail",
             "same_session": False, "unchanged_frame_reused": False}
    completions = re.findall(r"HDCYCLES_DEEP_BATCH event=completed session=(\S+) completed=(\d+)", text)
    cached = re.findall(r"HDCYCLES_DEEP_BATCH event=cached session=(\S+) completed=(\d+)", text)
    snapshot2, snapshot3 = sequence / "frame2.json", sequence / "frame3.json"
    if len(completions) == 2 and completions[0][0] == completions[1][0] and \
            [int(item[1]) for item in completions] == [1, 2] and any(item[0] == completions[0][0] and int(item[1]) == 2 for item in cached) and \
            snapshot2.is_file() and snapshot3.is_file() and all(check["status"] == "pass" for check in checks):
        second, third = json.loads(snapshot2.read_text()), json.loads(snapshot3.read_text())
        unchanged = second.get("distinct_far.deep.exr") == third.get("distinct_far.deep.exr") and \
            digest(sequence / "frame2.distinct_far.deep.exr") == digest(sequence / "frame3.distinct_far.deep.exr")
        if unchanged:
            cache.update(status="pass", same_session=True, unchanged_frame_reused=True,
                         unchanged_deep_sha256=digest(sequence / "frame3.distinct_far.deep.exr"),
                         frame2_file=second["distinct_far.deep.exr"], frame3_file=third["distinct_far.deep.exr"])
    cache.update(completed_batches=completions, cached_executes=cached)
    checks.append(cache)

    # Save real native per-product film data, then present those same files to a
    # different content-bound scene. A rejected restore must leave all stored
    # film and deep EXR bytes intact and end husk with an ordinary error exit.
    checkpoint_dir = out / "deep_checkpoint"
    checkpoint_dir.mkdir(exist_ok=True)
    checkpoint = checkpoint_dir / "film.checkpoint"
    for path in checkpoint_dir.glob("film.checkpoint*"):
        if path.is_file():
            path.unlink()
    for name in ("deep_layers.deep.exr", "deep_layers.beauty.exr"):
        (checkpoint_dir / name).unlink(missing_ok=True)
    helper = root / "tools/render/checkpoint_husk.py"
    source = root / "tests/usd_scenes/deep/transparent_layers.usda"
    preparation = [str(args.hython.resolve()), str(helper), str(source), "--settings", "/Render/Settings",
        "--checkpoint", str(checkpoint), "--interval", "0", "--max-mb", "128", "--prepare-only"]
    prepared = subprocess.run(preparation, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=120, check=False)
    (checkpoint_dir / "prepare.log").write_text(prepared.stdout + prepared.stderr, encoding="utf-8")
    rejection = {"name": "checkpoint_wrong_scene_rejected", "status": "fail"}
    if prepared.returncode == 0:
        code, _ = run(base_command + [str(checkpoint) + ".render.usda"], checkpoint_dir, "checkpoint_save")
        saved = [path for path in checkpoint_dir.glob("film.checkpoint.deep-*") if path.is_file()]
        if checkpoint.is_file():
            saved.append(checkpoint)
        deep = checkpoint_dir / "deep_layers.deep.exr"
        if code == 0 and saved and any(".deep-" in path.name for path in saved) and deep.is_file():
            hashes = {str(path): digest(path) for path in saved}
            deep_hash = digest(deep)
            changed = checkpoint_dir / "changed_scene.usda"
            changed.write_text('#usda 1.0\n( subLayers = [@' + source.as_posix() + '@] )\n'
                'over "World" {\n    over "Camera" {\n'
                '        double3 xformOp:translate = (0, 0, 7)\n    }\n}\n', encoding="utf-8")
            preparation[2] = str(changed)
            prepared = subprocess.run(preparation + ["--resume"], env=env, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=120, check=False)
            (checkpoint_dir / "prepare_changed.log").write_text(prepared.stdout + prepared.stderr, encoding="utf-8")
            if prepared.returncode == 0:
                code, error = run(base_command + [str(checkpoint) + ".render.usda"], checkpoint_dir, "checkpoint_rejected")
                unchanged = all(Path(path).is_file() and digest(Path(path)) == value for path, value in hashes.items()) and \
                    deep.is_file() and digest(deep) == deep_hash
                visible = "Checkpoint belongs to a different scene, build, or film layout" in error
                if 0 < code < 128 and visible and unchanged:
                    rejection["status"] = "pass"
                    # This job's nonzero return is the expected successful gate result.
                    renders[-1].update(status="pass", expected_rejection=True)
                rejection.update(returncode=code, visible_identity_error=visible,
                                 stored_film_unchanged=unchanged, checkpoint_sha256=hashes,
                                 deep_sha256=deep_hash)
    checks.append(rejection)
    return checks, renders
