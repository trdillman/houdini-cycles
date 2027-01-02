# Cycles for Houdini — User Guide & Quick Start (`v0.2.0`)

For current controls and package requirements, use the [structured manual](manual/index.md).
This page preserves the original screenshot walkthrough.

**Cycles for Houdini** integrates the open-source **Blender Cycles** path tracer directly into **Houdini 21.0 Solaris (USD Hydra 2)** and `husk`, delivering interactive NVIDIA OptiX GPU viewport rendering, MaterialX/Karma compatibility, production AOVs, Cryptomatte, and headless farm rendering.

> **Version & Platform:** `v0.2.0` supports **Windows 10/11 (x64)**, **Houdini `21.0.440`**, and **NVIDIA RTX GPUs** (CUDA `12.9` / OptiX `9.0`).

---

## 1. System Requirements

| Requirement | Supported (`v0.2.0`) |
| --- | --- |
| Operating System | Windows 10 or Windows 11 (64-bit) |
| Houdini Build | SideFX Houdini `21.0.440` |
| GPU & Driver | NVIDIA RTX GPU with driver supporting CUDA `12.9` / OptiX `9.0` |
| Disk Space | ~150 MB for the extracted package (+ space for OptiX kernel cache and optional `.tx` cache) |

> **ABI Lock Note:** `cycles.json` intentionally sets `"enable": "$HOUDINI_VERSION == '21.0.440'"` to guarantee HDK and OpenUSD ABI safety. Users on a different Houdini daily build need a package built for that exact version.

---

## 2. Installation

Cycles for Houdini ships as a **self-contained Houdini package ZIP** — no installer or changes to `C:\Program Files\Side Effects Software\Houdini 21.0.440` are required.

### Option A — Single User Install

1. **Download** `cycles-for-houdini-0.2.0-h21.0-win64-optix-fdf55ce.zip` from [GitHub Releases (`v0.2.0`)](https://github.com/trdillman/houdini-cycles/releases/tag/v0.2.0).
2. **Verify the SHA-256 hash and unblock the ZIP** in PowerShell (removes Windows SmartScreen warnings on unsigned DLLs):
   ```powershell
   Get-FileHash .\cycles-for-houdini-0.2.0-h21.0-win64-optix-fdf55ce.zip -Algorithm SHA256
   Unblock-File .\cycles-for-houdini-0.2.0-h21.0-win64-optix-fdf55ce.zip
   ```
   Published `fdf55ce` ZIP SHA-256:
   ```text
   BCD831442539542A53315A4C409030B1F9528980BFF927FBF3D7D820653C0372
   ```
3. **Extract into your Houdini packages directory** so `cycles.json` and `cycles\` sit directly inside `packages\`:
   ```text
   %USERPROFILE%\Documents\houdini21.0\packages\
   ├── cycles.json
   └── cycles\
   ```
4. **Restart Houdini `21.0.440`.** You should see **Cycles** in the Solaris Scene View renderer menu and the **Cycles** shelf.

### Option B — Studio / Render Farm Deployment

Extract the ZIP to a shared network or farm directory and set `HOUDINI_PACKAGE_DIR` to the folder containing `cycles.json`:

```powershell
$env:HOUDINI_PACKAGE_DIR = "Z:\pipeline\houdini\21.0.440\cycles_pkg"
husk -R HdCyclesPlugin --gpu -s /Render/rendersettings path\to\scene.usd -o 'render.$F4.exr'
```

For a clean-install check, also set `HOUDINI_USER_PREF_DIR` to a fresh
directory, such as `'C:\houdini-check\prefs\houdini__HVER__'`, in the
same PowerShell window. Houdini still scans the preference directory's
`packages` folder when `HOUDINI_PACKAGE_DIR` is set. Close the test
window to leave your normal profile unchanged.

### Upgrading or Uninstalling

To uninstall or replace with a newer release, close Houdini and remove `cycles.json` and the `cycles\` folder from your `packages\` directory.

---

## 3. Quick Start: Your First Cycles Render in Solaris

### Step 1 — Switch to Solaris & Activate Cycles

1. Open Houdini `21.0.440` and switch to the **Solaris** desktop.
2. Build or load geometry, lights, and a camera in `/stage` (for example, a `SOP Create` hero asset, a ground plane, an Area light, a Dome light, and a Camera).
3. Select **Cycles** from the Scene View renderer menu — or click **Switch Viewport to Cycles** on the **Cycles** shelf.

![Houdini 21.0 Solaris desktop rendering a glossy shaderball live with Cycles (OptiX)](images/01_solaris_viewport_cycles.png)

*Live Solaris viewport rendering with Cycles (`Sample 61/64` in `0:01` on RTX OptiX), the **Cycles** shelf at top-left, and the `/stage` LOP graph at bottom-right.*

---

### Step 2 — Configure Render Settings (`Cycles Render Settings LOP`)

1. Click **Drop Cycles Render Settings** on the shelf (or Tab-create **Cycles Render Settings** in `/stage`).
2. Keep the default **Render Settings Prim** (`/Render/rendersettings`) so both the Solaris viewport and `husk` pick up your settings automatically.
3. Configure quality and performance across the four tabs:
   - **Sampling:** Samples, Adaptive Sampling, Adaptive Threshold, Min Samples, Seed.
   - **Light Paths:** Max/Diffuse/Glossy/Transmission/Volume bounces, direct/indirect clamping, caustics.
   - **Device & Memory:** Device Type (`OPTIX`, `CUDA`, `HIP`, `METAL`, `CPU`), Device Mask, and Texture Memory Target (MB).
   - **Denoising:** Use Denoising, Denoiser (`OPTIX` or `OIDN`), Input Passes (`RGB`, `RGB + Albedo`, `RGB + Albedo + Normal`), Start Sample.

![Cycles Render Settings LOP showing Sampling, Light Paths, Device & Memory, and Denoising tabs](images/02_cycles_render_settings_lop.png)

*All controls serialize directly to `cycles:*` USD attributes on `/Render/rendersettings` so `husk` farm renders match the viewport.*

**Texture Memory Target** sets the longest-side resolution cap for Cycles image loads. Use `0` for native resolution, `1–512` MB for a 64-pixel cap, `513–4096` MB for a 2048-pixel cap, or a higher value for a 4096-pixel cap. Restart the renderer after a change to reload textures it already has in memory. This target controls texture resolution only. The GPU backend manages its own host-memory fallback.

---

### Step 3 — Author & Assign Materials

Inside a **Material Library** LOP in `/stage`, you have two seamless shading workflows:

- **MaterialX / Karma / UsdPreviewSurface (zero-rebuild):** Use `mtlxstandard_surface`, `open_pbr_surface`, `UsdPreviewSurface`, or Karma (`kma_*`) nodes directly. Cycles compiles them automatically into `ccl::ShaderGraph`.
- **Native Cycles (`Cycles Material Builder`):** Drop a **Cycles Material Builder** (`cycles::materialbuilder::1.0`) to configure Cycles **Principled BSDF** and **Principled Volume** controls directly.

![Material Library LOP with Cycles Material Builder VOP selected](images/03_cycles_material_builder.png)

*The **Cycles Material Builder** VOP exposes **Principled BSDF** and **Principled Volume** parameter tabs alongside MaterialX nodes in the same Material Library.*

---

### Step 4 — Per-Object Overrides (`Cycles Render Geometry Settings LOP`)

Drop a **Cycles Render Geometry Settings** LOP (`cycles::geomsettings::1.0`), set **Primitives** to a USD path pattern (for example `/ground_geo*`), and toggle per-object properties:

- **Shadow Catcher:** Turns the ground plane into a transparent matte receiver for shadows and indirect bounce (ideal for VFX plate integration).
- **Holdout:** Cuts a zero-alpha hole for compositing.
- **Ray Visibility:** Individually toggle `Camera`, `Diffuse`, `Glossy`, `Transmission`, and `Shadow` visibility.
- **Subdivision Dicing Rate:** Control Catmull-Clark adaptive subdivision/displacement density.

![Cycles Render Geometry Settings LOP with Shadow Catcher enabled on the ground plane](images/04_cycles_geom_settings.png)

*Toggling **Shadow Catcher** ON turns the opaque slate ground plane into a transparent shadow receiver in real time inside the Solaris viewport.*

---

### Step 5 — Render Final Frames with `husk`

Write out your USD stage (via a `USD ROP` LOP) and render headlessly with `husk`:

```powershell
husk -R HdCyclesPlugin --gpu -s /Render/rendersettings -r 1920 1080 -p 128 -f 1 -n 24 -o 'renders\shot.$F4.exr' stage.usd
```

Keep the single quotes around the output path in PowerShell. That leaves
`$F4` for `husk` to expand to the four-digit frame number.

Useful `husk` flags:
- `-R HdCyclesPlugin` — select the Cycles Hydra delegate.
- `--gpu` — enable NVIDIA CUDA/OptiX GPU rendering.
- `-s /Render/rendersettings` — point to your `Cycles Render Settings` prim.
- `-r <width> <height>` — override output resolution.
- `-p <samples>` — override sample count.
- `-f <start> -n <count>` — render an animated frame range.

---

## 4. Solaris Tools & Node Reference

### Cycles Shelf (`cycles.shelf`)

| Tool | Action |
| --- | --- |
| **Switch Viewport to Cycles** | Switches the active Solaris Scene Viewer renderer to Cycles (OptiX GPU). |
| **Drop Cycles Render Settings** | Creates a `Cycles Render Settings` LOP in `/stage`. |
| **Convert Selected to Cycles Material** | Creates a Cycles Material Library / Material Builder for the selected Solaris node. |
| **Open Cycles Diagnostics** | Displays backend, kernel, and VRAM diagnostic telemetry. |

### `Cycles Render Settings LOP` (`cycles::rendersettings::1.0`)

Authors custom `cycles:*` USD attributes on the target `UsdRender.Settings` prim:

| Tab | Key USD Attributes |
| --- | --- |
| **Sampling** | `cycles:samples`, `cycles:use_adaptive_sampling`, `cycles:adaptive_threshold`, `cycles:min_samples`, `cycles:seed` |
| **Light Paths** | `cycles:max_bounces`, `cycles:diffuse_bounces`, `cycles:glossy_bounces`, `cycles:transmission_bounces`, `cycles:volume_bounces`, `cycles:sample_clamp_direct`, `cycles:sample_clamp_indirect`, `cycles:caustics_reflective`, `cycles:caustics_refractive` |
| **Device & Memory** | `cycles:device_type`, `cycles:device_mask`, `cycles:vram_limit_mb`. The legacy `cycles:out_of_core` attribute is retained for compatibility. |
| **Denoising** | `cycles:use_denoising`, `cycles:denoiser`, `cycles:denoising_input_passes`, `cycles:denoising_start_sample` |

### `Cycles Render Geometry Settings LOP` (`cycles::geomsettings::1.0`)

Authors per-object `cycles:object:*` (and matching `primvars:cycles:object:*`) attributes on every prim matching `primpattern`:

- `cycles:object:is_shadow_catcher`
- `cycles:object:is_holdout`
- `cycles:object:visibility:camera` / `diffuse` / `glossy` / `transmission` / `shadow`
- `cycles:object:subdivision_dicing_rate`

### Material Translation & Unsupported-Node Fallback

- **Supported shaders:** `UsdPreviewSurface`, MaterialX (`standard_surface`, `open_pbr_surface`), Karma (`kma_*`), and native `cycles::materialbuilder::1.0`.
- **Primvars / attributes:** `geompropvalue` and `UsdPrimvarReader` translate directly to Cycles `Attribute` nodes (e.g., `Cd`, `pscale`, custom `int`/`float` primvars).
- **Safe fallback:** Unsupported shader nodes render as a flat **magenta diagnostic shader** `(1, 0, 1)` with a structured warning log instead of crashing Houdini or `husk`.

---

## 5. Production Features

- **AOVs & Multi-Layer Cryptomatte:** Map standard USD `RenderVar` / `RenderProduct` prims to Beauty, light-path passes (Diffuse/Glossy/Transmission/Volume Direct & Indirect), Z-Depth, Normal, Position, Motion Vector, **per-light-group AOVs**, and **Cryptomatte** (`CryptoObject`, `CryptoMaterial`, `CryptoAsset`) written to multi-part EXR.
- **Motion Blur:** Supports camera transform motion blur, vertex deformation motion blur (from multi-segment USD time samples), and OpenVDB velocity-grid motion blur respecting shutter open/close.
- **Curves & Hair:** Native `HdBasisCurves` translation with varying widths, UVs, and custom primvars.
- **Nested `PointInstancer`:** Preserves instancing without flattening geometry, forwarding per-instance `Cd` and custom `int`/`float` primvars to Cycles.
- **Subdivision & Displacement:** Catmull-Clark subdivision meshes with displacement and per-object dicing rate control.
- **Automatic `.tx` Texture Cache:** Set `CYCLES_TX_CACHE_DIR=<path>` (or `CYCLES_TX_CACHE_ENABLE=1`) to automatically convert raw images into mipmapped `.tx` files using Houdini's `imaketx` / `maketx` and reuse them across renders.
- **OCIO Color Management:** Uses Houdini's active `OCIO` configuration (default `sRGB - Display` / `Un-tone-mapped`) for viewport-to-`husk` parity.

---

## 6. Classic `/out` HDK Bridge (Optional)

In addition to the primary Solaris / Hydra 2 workflow, `v0.2.0` co-loads the optional classic Direct HDK ROP (`cycles::rop::1.0` / `cycles::rop::2.0`) for legacy `/obj` + `/mat` + `/out` setups. New projects should prefer **Solaris / USD Hydra 2** for full feature parity and farm rendering.

---

## 7. Troubleshooting & Known Limitations (`v0.2.0`)

### Troubleshooting

- **Enable GPU & backend diagnostics:** Set `HDCYCLES_GPU_DIAGNOSTICS=1` in your shell before launching Houdini or `husk` to print device selection, OptiX initialization, and memory telemetry (off by default).
- **First-run pause:** The first render after installing a new release or updating GPU drivers may pause briefly while OptiX compiles and caches kernels on disk. Subsequent sessions start immediately.
- **Cycles does not appear in Solaris:** Confirm `cycles.json` and `cycles\` sit directly inside `%USERPROFILE%\Documents\houdini21.0\packages\` and that you are running **Houdini `21.0.440`**.
- **Windows SmartScreen / blocked DLL warnings:** Run `Unblock-File` on the downloaded `.zip` **before** extracting.

### Known Limitations (`v0.2.0`)

- **Windows / NVIDIA OptiX only:** Linux (CUDA/OptiX, HIP), macOS (Metal), and Houdini `22.0` builds are planned for future releases.
- **CPU shading and denoising.** CPU OSL uses the packaged compiler and BVH2. OIDN uses Houdini’s bundled runtime. Embree and OptiX OSL are disabled.

---

## License & Attribution

Cycles for Houdini is licensed under the **Apache License 2.0** (see [`LICENSE`](../LICENSE), [`NOTICE`](../NOTICE), and [`THIRD_PARTY_NOTICES.txt`](../THIRD_PARTY_NOTICES.txt)). It is an independent integration powered by Blender Cycles and is not affiliated with or endorsed by the Blender Foundation or SideFX.
