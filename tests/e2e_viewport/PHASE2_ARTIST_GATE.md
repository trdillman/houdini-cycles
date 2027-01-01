# Phase 2 artist acceptance

`phase2_artist_runtime.py` attaches a real, already leased **Windows Houdini
21** GUI through the dedicated HoudiniXCodex MCP stdio server. It does not
launch Houdini, obtain a GPU lease, alter global MCP registration, or accept a
mock bridge. The orchestrator owns the disposable GUI and must close it before
releasing its lease. Existing `gate3_viewport_ipr.py` remains required separately.

Before launching the leased GUI, stage the candidate and set process-local:

```text
HOUDINI_USER_PREF_DIR=<task-local preference directory>
HC_ARTIST_ACCEPTANCE_SESSION=<unique run token>
HDCYCLES_IPR_DISPLAY_DIAG_FILE=<task-local display trace file>
HDCYCLES_IPR_VERIFY_RAW_AOV=1
HDCYCLES_TEXTURE_CACHE_DIR=<task-local texture cache directory>
```

Launch the exact package and its dedicated MCP bridge using the authorized
session launcher. Preserve its actual native stdout/stderr log. Begin with an
empty `/stage`; the gate refuses to replace existing artist nodes. Bridge and
package paths must be visible in that GUI's environment. `--preference-root`
and `--run-token` must match the GUI's actual environment exactly.

Provide a task-local MCP JSON configuration, using an installed working Python
and the actual HoudiniXCodex source root. This starts only the MCP stdio server:

```json
{
  "command": ["C:/path/to/python.exe", "-m", "houdinixcodex.server"],
  "env": {
    "PYTHONPATH": "C:/path/to/houdinixcodex",
    "HOUDINIXCODEX_BRIDGE_URL": "http://127.0.0.1:8765/api",
    "HOUDINIXCODEX_ARTIFACT_DIR": "H:/qualification/mcp-runtime",
    "HOUDINIXCODEX_MOCK": "0",
    "HOUDINIXCODEX_ADMIN_ENABLE": "1"
  }
}
```

Use the real bridge port and agent id holding the existing GUI lock. The bounded
Python probe is needed for Scene Viewer controls, actual Qt widget interaction,
viewport captures and native HUD telemetry; it is enabled only in this isolated
MCP process. The producer never calls `proof_session_launch`.

```powershell
python tests/harness/houdini_mcp_preflight.py --mcp-config H:/qualification/mcp.json --output-dir H:/qualification/preflight
python tests/e2e_viewport/phase2_artist_runtime.py --package-dir H:/qualification/package --mcp-config H:/qualification/mcp.json --session-id houdini-1234 --agent-id actual-lease-owner --run-token actual-run-token --preference-root H:/qualification/prefs --device OPTIX --display-trace H:/qualification/display.log --native-log H:/qualification/houdini.log --output-dir H:/qualification/phase2
```

The preflight inventories tools and reads session status. It never launches or
edits Houdini. An unavailable bridge fails visibly. Source checks and native
fixture authoring can run before the GUI lease:

```powershell
python -m pytest tests/harness/test_phase2_artist_qualification.py tests/harness/test_light_mixer.py -q
& "$env:HFS/bin/hython.exe" tests/harness/phase2_fixture_hython_check.py --output-dir H:/qualification/fixture-author
& "$env:HFS/bin/hython.exe" tests/harness/light_mixer_hython_check.py --output-dir H:/qualification/mixer-author
```

These checks establish no viewport qualification. The live gate has exactly
**31 named captures and 24 named checks**. It requires navigation-driven reduced
uploads followed by full resolution, full-resolution nonbeauty inspection, an
actual focus-state mouse click and sharpened image, wireframe ON/OFF/restore,
drawn HUD samples/compile status/AOV and LPE badges, independently checked VRAM
source values, real Copernicus texture edit/restore without a stage reload,
per-light and per-group mixer exposure/tint/mute/solo image changes, composed
USD values, and HIP save/reopen stability. It opens the shipped mixer panel and
uses its controls, not a substitute authoring helper.

Scalar/depth data stay in native CPU storage; normal/vector resources keep
their native signed GPU values. Only the separate RGBA color presentation gets
visualization and HUD ink. The opt-in raw-AOV diagnostic reads the actual GPU
texture after HUD compositing and checks the native CPU snapshot. This expensive
readback is disabled in ordinary IPR.

`phase2_artist_receipt.json` starts failed and becomes passing only after all
checks pass. It records the actual loaded DLL hash, process/session identity,
resolved native backend, exact case hashes, native log, per-case display trace
and MCP transcript. The strict consumer in
`tools/package/phase2_artist_qualification.py` keeps an independent denominator,
rehashes artifacts, checks the attached MCP result, and recomputes pixel and
telemetry acceptance. Numeric HUD glyphs must identify the exact source digits;
a generic text-shaped corner or a log alone cannot pass. Missing compile
progress, stale frames, unsupported telemetry and missing owned-session inputs
fail qualification. No candidate is qualified by this source preparation.
