# Troubleshooting and support

[Manual](index.md) · [Installation](install.md)

| Symptom | Check and action |
| --- | --- |
| Cycles missing from the renderer menu | Check exact Houdini version, package-root layout and version guard. Inspect package loading errors before editing PATH. |
| Renderer listed as unsupported or DLL load failure | Use one complete matching package. Check its ABI/dependency receipts; do not copy random DLLs into `$HFS`. |
| Render uses the wrong device | Enable `HDCYCLES_GPU_DIAGNOSTICS=1`, inspect actual backend/device ID and compare the requested mask. An unavailable explicit GPU should fail. |
| Magenta material | Read the unsupported-node or shader-compile diagnostic; verify material binding and terminal connections. |
| Black volume or glowing box | Verify real grid names/paths, density and temperature attribute bindings, field units, emission and lighting independently. |
| `op:` texture missing in husk | Ensure the originating HIP graph is loaded in that same process. A standalone USD does not contain a Cop graph. |
| Settings edits have no effect | Check the active settings path, render-product graph and stage observed by the viewport/ROP. |
| AOV absent or empty | Verify `orderedVars`, source name/type, attached product and supported pass. Inspect EXR subimages and pixel stats. |
| Checkpoint rejected | Compare exact scene/dependency/engine identities, frame, settings, pass layout and payload budget. Keep the original checkpoint for diagnosis. |
| Apparent VRAM limit exceeded | The texture policy is not a total-allocation cap. Measure geometry/BVH/pass memory on the actual process and scene. |
| Crash during renderer switching | Restore the package's default delegate-cache policy; preserve logs and exact switch steps. Forcing a one-delegate cache has a separate SideFX teardown risk. |

Collect a small reproducible HIP/USD, exact steps, expected/observed images, Houdini
build, OS, GPU/driver, package identity and native log. Include shader sources,
VDBs and textures needed to reproduce the issue. Avoid sending unrelated private
assets; minimize the scene while preserving the failure.

In Houdini, open **About Cycles for Houdini** and choose **Copy Support Report**,
or use the Python shell:

```python
from cycles_houdini.about_support import support_report
print(support_report(hou))
```

The report is plain text for you to review and attach. It does not upload files.
For a headless repro, retain the full `husk` command, relevant environment,
stdout/stderr, source hashes and the output image information. State separately
whether the failure occurs in Solaris IPR, standalone husk or the classic ROP.

For native package qualification, use the repository's local
`tests/harness/run_all_gates.py --package-dir <package>` on the assigned worker.
Skipped checks remain missing evidence. No hosted-runner fallback is required or
permitted by this repository's CI policy; preserve required checks and publish
real commit-specific receipts.

Source: [support report](../../houdini/python3.11libs/cycles_houdini/about_support.py),
[local gate runner](../../tests/harness/run_all_gates.py).
