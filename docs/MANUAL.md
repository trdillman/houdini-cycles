# Cycles for Houdini — Manual

**[Open the current structured manual](manual/index.md)** for installation,
quickstart, materials, lights, volumes, OSL, AOVs, cameras, classic ROP and advanced
rendering recipes. The reference below preserves earlier-build documentation;
use the structured manual and your matching package receipts for current controls
and qualification requirements.

Apache 2.0 integration of **Blender Cycles** for **Houdini 21.0 Solaris (USD Hydra 2)** and `husk`, built on a shared C++ `cycles_bridge` core with an optional preserved classic Direct HDK `/out` ROP.

## Documentation Index

| Page | Covers |
| --- | --- |
| **[MANUAL.md](MANUAL.md)** (this page) | Platform matrix, install, quickstart, Solaris workflow, HDK `/out` ROP, Light Mixer, Lookdev LOPs, Viewport HUD |
| **[MATERIALS.md](MATERIALS.md)** | `UsdPreviewSurface`, MaterialX / OpenPBR 1.2, glTF PBR, Karma (`kma_*`, `kma_hair`), VEX shaders, `geompropvalue`, magenta fallback, live CPU OSL, `<UDIM>`/`.rat`/`op:` pass-through & `.tx` cache |
| **[LIGHTING_AOVS.md](LIGHTING_AOVS.md)** | USD lights, light/shadow linking, procedural light materials, Light Mixer panel, AOVs, Karma-syntax LPEs, Cryptomatte |
| **[INSTANCING_VOLUMES.md](INSTANCING_VOLUMES.md)** | Nested `PointInstancer` primvars, cross-`PointInstancer` shared prototype deduplication, `HdBasisCurves`, OpenVDB/NanoVDB velocity blur, camera & deformation motion blur, Catmull-Clark subdiv/displacement |
| **[PERFORMANCE_ABI.md](PERFORMANCE_ABI.md)** | 6/6 causal qualification gates, `check_dll_abi.py` (31/31 DLLs), per-process PDH VRAM tracking, `cycles:vram_limit_mb` / `texture_limit`, clean-install ZIP verification, multi-OS CI matrix & optional source-only DLSS |

Additional references: [USER_GUIDE.md](USER_GUIDE.md) (GUI walkthrough with screenshots) · [TECHNICAL_SPEC.md](TECHNICAL_SPEC.md) · [V0.2.0_SPEC.md](V0.2.0_SPEC.md)

---

## Platform & Qualification Status

| Platform | Houdini / USD | Backends | Status |
| --- | --- | --- | --- |
| **Windows 10/11 (x64)** | `21.0.440` (OpenUSD `25.05`) | CUDA `12.9` / OptiX `9.0`, OIDN `2.2.2`, CPU OSL (`oslc.exe` + `oslexec`) | **Verified live** (`NVIDIA GeForce RTX 4080 SUPER`, Driver `621.14`) |
| Windows (x64) | `22.0` (OpenUSD `26.05`) | CUDA / OptiX | Compatibility shims & CI matrix prepared; pending runner hardware qualification |
| Linux (x64) | `21.0` / `22.0` | CUDA / OptiX, HIP | Compatibility shims & CI matrix prepared; pending runner hardware qualification |
| macOS (arm64) | `21.0` / `22.0` | Metal | Compatibility shims & CI matrix prepared; pending runner hardware qualification |

> **Runtime Guards (Active by Default)**
> - **OSL:** CPU OSL is active via packaged `oslc.exe` + `oslexec.dll`. OptiX GPU OSL is gated behind experimental `CYCLES_OPTIX_OSL=1` due to an OptiX `9.0` + OSL `1.14.7` JIT stall.
> - **Embree 4:** `WITH_CYCLES_EMBREE=OFF` by default until a static, no-SYCL Embree 4 library (`-DEMBREE_STATIC_LIB=ON -DEMBREE_SYCL_SUPPORT=OFF`) is built locally. Enforced by `cmake/Houdini21Toolchain.cmake` and `tools/ci/check_dll_abi.py`.
> - **ABI Lock:** `cycles.json` sets `"enable": "$HOUDINI_VERSION == '21.0.440'"` for HDK/OpenUSD ABI safety.

---

## Install

Cycles for Houdini distributes as a self-contained Houdini package ZIP — nothing is written into `$HFS`.

### Single-User Install (Windows)

```powershell
# 1. Verify SHA-256 and remove Mark-of-the-Web warnings on unsigned DLLs
Get-FileHash .\cycles-for-houdini-0.2.0-h21.0-win64-optix-<build>.zip -Algorithm SHA256
Unblock-File .\cycles-for-houdini-0.2.0-h21.0-win64-optix-<build>.zip
```

Extract so `cycles.json` and `cycles\` sit directly inside your Houdini packages folder:

```text
%USERPROFILE%\Documents\houdini21.0\packages\
├── cycles.json
└── cycles\
```

Restart Houdini `21.0.440`.

### Studio / Render Farm Deployment

Extract to a shared path and set `HOUDINI_PACKAGE_DIR` to the folder containing `cycles.json`:

```powershell
$env:HOUDINI_PACKAGE_DIR = "Z:\pipeline\houdini\21.0.440\cycles_pkg"
husk -R HdCyclesPlugin --gpu -s /Render/rendersettings path\to\scene.usd -o 'render.$F4.exr'
```

To upgrade or uninstall, close Houdini and remove `cycles.json` and `cycles\`.

---

## Quickstart

1. Open Houdini `21.0.440` and switch to the **Solaris** desktop.
2. Author geometry, lights, and a camera in `/stage`.
3. Select **Cycles** from the Scene View renderer menu (or click **Switch Viewport to Cycles** on the **Cycles** shelf).
4. Click **Drop Cycles Render Settings** (`cycles::rendersettings::1.0`) targeting `/Render/rendersettings`.
5. Render headlessly with `husk`:

```powershell
husk -R HdCyclesPlugin --gpu -s /Render/rendersettings -r 1920 1080 -p 128 -f 1 -n 24 -o 'renders\shot.$F4.exr' stage.usd
```

Useful `husk` flags: `-R HdCyclesPlugin`, `--gpu`, `-s <rendersettings>`, `-r <w> <h>`, `-p <samples>`, `-f <start> -n <count>`, `-o <output>`.

> **First-Run Kernel Compile:** The first render after installing a package or updating drivers pauses briefly while OptiX compiles and caches kernels. Subsequent renders start immediately.

---

## Solaris Workflow & Core LOPs

### Cycles Shelf (`cycles.shelf`)

| Tool | Action |
| --- | --- |
| **Switch Viewport to Cycles** | Activates Cycles (OptiX GPU) in the Solaris Scene Viewer |
| **Drop Cycles Render Settings** | Creates `cycles::rendersettings::1.0` in `/stage` |
| **Convert Selected to Cycles Material** | Creates a Cycles Material Library / Builder for the selected node |
| **Open Cycles Diagnostics** | Reports backend, kernel, and VRAM telemetry |

### `Cycles Render Settings LOP` (`cycles::rendersettings::1.0`)

Serializes `cycles:*` attributes onto `UsdRender.Settings` (`/Render/rendersettings`) so Solaris IPR and `husk` stay identical:

- **Sampling:** `cycles:samples`, `cycles:use_adaptive_sampling`, `cycles:adaptive_threshold`, `cycles:min_samples`, `cycles:seed`
- **Light Paths:** `cycles:max_bounces`, `cycles:diffuse_bounces`, `cycles:glossy_bounces`, `cycles:transmission_bounces`, `cycles:volume_bounces`, `cycles:sample_clamp_direct`, `cycles:sample_clamp_indirect`, `cycles:caustics_reflective`, `cycles:caustics_refractive`
- **Device & Memory:** `cycles:device_type` (`OPTIX`, `CUDA`, `HIP`, `METAL`, `CPU`), `cycles:device_mask`, `cycles:vram_limit_mb` (legacy `cycles:out_of_core` retained for compatibility)
- **Denoising:** `cycles:use_denoising`, `cycles:denoiser` (`OPTIX` or `OIDN`), `cycles:denoising_input_passes`, `cycles:denoising_start_sample`
- **Viewport HUD:** `cycles:hud:enabled`

### `Cycles Render Geometry Settings LOP` (`cycles::geomsettings::1.0`)

Applies per-object `cycles:object:*` (and matching `primvars:cycles:object:*`) attributes over `primpattern`:

- `cycles:object:is_shadow_catcher`, `cycles:object:is_holdout`
- `cycles:object:visibility:camera` / `diffuse` / `glossy` / `transmission` / `shadow`
- `cycles:object:subdivision_dicing_rate`
- `cycles:object:receiver_light_set`, `cycles:object:blocker_shadow_set` (see [LIGHTING_AOVS.md](LIGHTING_AOVS.md))

### `Cycles Camera Settings LOP` (`lop_cycles_camerasettings.hda`)

Supports perspective, panoramic/fisheye (`equisolid`), stage-scale adjustments, and rolling shutter controls.

---

## Lookdev LOPs (`cycles_houdini.lookdev_lops`)

Pure-Python and `hou`-compatible USD authoring helpers for environment lookdev:

- **Cycles Sun & Sky** (default prim `/lights/cycles_sun_sky`): Nishita physical sky (`cycles:sky:model = "nishita"`) with `cycles:sky:elevation` (`-90..90°`), `azimuth` (`0..360°`), `intensity`, `sun_size`, `air`, `dust`, `ozone`, plus optional height fog (`cycles:fog:enabled`, `density`, `height`, `falloff`, `color`).
- **Cycles World** (default prim `/lights/cycles_world`): background color/strength, HDRI texture path, rotation, and world volume density.

---

## Light Mixer Panel (`cycles_lightmixer.pypanel`)

Dockable Python Panel backed by `cycles_houdini.light_mixer`:

- Discovers USD/Solaris lights (`RectLight`, `SphereLight`, `DiskLight`, `CylinderLight`, `DistantLight`, `DomeLight`, `PortalLight`, `GeometryLight`, `MeshLight`, `CyclesLight`, or any prim with `LightAPI`).
- Reads and edits `intensity`, `exposure`, `color`, and `lightgroup` (`cycles:lightgroup` / `inputs:lightgroup` / `primvars:cycles:lightgroup` / `lightgroup`), with per-light **mute** and **solo** state.
- Full lighting and linking reference: [LIGHTING_AOVS.md](LIGHTING_AOVS.md).

---

## Viewport HUD

Toggle the Solaris viewport status overlay with `cycles:hud:enabled` on `/Render/rendersettings`. The overlay displays live sample progress and render status directly in the viewport (verified by Gate 3 `viewport_hud_overlay`, `glyph_match=1.0`, zero crash logs).

---

## Classic HDK `/out` ROP (Optional Secondary Workflow)

The package co-loads the preserved classic Direct HDK bridge (`cycles_houdini_rop.dll`, `cycles::rop::1.0` / `cycles::rop::2.0`) supporting `/obj` + `/mat` + `/out` ROP rendering, Scene Viewer IPR, Pyro/OpenVDB, and multi-pass EXR + Cryptomatte. New scenes should prefer **Solaris / USD Hydra 2** for full feature parity and farm rendering.

---

## Key Environment Variables

| Variable | Effect |
| --- | --- |
| `HDCYCLES_GPU_DIAGNOSTICS=1` | Print device selection, OptiX initialization, and memory telemetry (off by default) |
| `CYCLES_TX_CACHE_DIR=<path>` / `CYCLES_TX_CACHE_ENABLE=1` | Enable automatic mipmapped `.tx` texture caching via `imaketx` / `maketx` |
| `CYCLES_OPTIX_OSL=1` | Experimental opt-in for OptiX GPU OSL (disabled by default due to OptiX `9.0` + OSL `1.14.7` JIT stall) |
| `HDCYCLES_INSTANCER_DIAGNOSTICS=1` | Emit instancer diagnostics (see [INSTANCING_VOLUMES.md](INSTANCING_VOLUMES.md)) |
| `HDCYCLES_INSTANCER_DIAGNOSTICS_FILE=<path>` | Optional file path for instancer diagnostic logs |
