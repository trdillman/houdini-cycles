# Technical Specification: Cycles for Houdini (Solaris / Hydra 2)

## 1. Executive Summary & Product Scope

**Objective:** Deliver a production-ready, commercial-grade integration of the open-source **Cycles** path tracer (`Apache 2.0`) as a native renderer for **Houdini 21+ / 22+ Solaris (USD Hydra 2)** and `husk`, achieving artist UX, lookdev, and stability parity with Octane/Karma.

* **Primary Target:** Houdini Solaris (USD Hydra 2 `HdSceneIndex` / `HdRenderDelegate`) and headless `husk` farm rendering.
* **Hardware Backends:** NVIDIA CUDA / OptiX (Windows & Linux), AMD HIP (Linux/Windows), Apple Metal (macOS), and CPU fallback.
* **Optional Phase 2 Extension:** Thin HDK C++ bridge (`/out` ROP, `/mat` VOPs, Qt IPR pane) sharing the same core `CyclesBridge` engine for legacy `/obj` studios.

---

## 2. System Architecture & Repository Layout

### Layered Architecture

| Layer | Implementation | Responsibility |
| --- | --- | --- |
| **Core Engine** | Upstream Cycles (`third_party/cycles`, pinned commit) | Path tracing, BVH, OIIO texture cache, OSL, NanoVDB/OpenVDB, OptiX/OIDN denoising. |
| **Hydra 2 Delegate** | `hdCycles` (C++20) | Consumes USD `HdSceneIndex`, translates prims/primvars/volumes/curves/lights/cameras into `ccl::Scene`, drives async `ccl::Session`. |
| **Shader Registry** | `sdrCycles` (USD `SdrDiscoveryPlugin` + `SdrParserPlugin`) | Exposes native Cycles nodes and `.osl` shaders to Solaris Material Library and VOPs. |
| **Material Translator** | `mtlx_translator` (C++) | Compiles `UsdPreviewSurface`, MaterialX (`open_pbr_surface`, `standard_surface`), and Karma (`kma_*`) graphs to `ccl::ShaderGraph`. |
| **Houdini UX Layer** | HDAs + Python (`hou`, `hython`) | `Cycles Render Settings LOP`, `Cycles Geometry Settings LOP`, `Cycles Material Builder VOP`, shelf tools, viewport HUD. |
| **Distribution** | Houdini Package (`packages/cycles.json`) | Self-contained DSOs, isolated shared libraries, version-locked per Houdini major.minor. |

### Repository Layout

```text
houdini-cycles/
├── third_party/
│   └── cycles/                      # Pinned upstream Cycles submodule (Apache 2.0)
├── src/
│   ├── hdCycles/                    # Hydra 2 render delegate, scene index filters, session/IPR manager
│   ├── sdrCycles/                   # USD Sdr discovery & parser plugins for Cycles + OSL
│   ├── mtlx_translator/             # MaterialX / OpenPBR / Karma -> Cycles shader compiler
│   └── common/                      # OCIO bridge, VRAM telemetry, structured logger, .tx cache manager
├── houdini/
│   ├── otls/
│   │   ├── lop_cycles_rendersettings.hda
│   │   ├── lop_cycles_geomsettings.hda
│   │   └── vop_cycles_materialbuilder.hda
│   ├── python3.11libs/
│   │   └── cycles_houdini/          # Auto-VOP generator, shelf callbacks, diagnostics HUD
│   ├── toolbar/
│   │   └── cycles.shelf
│   └── packages/
│       └── cycles.json              # Package manifest
├── tests/
│   ├── usd_scenes/                  # Deterministic golden-frame USD test scenes
│   ├── unit/                        # C++ / Python unit tests (translator, schema, primvars)
│   ├── e2e_husk/                    # Automated husk ablation, isolation, composition, VRAM tests
│   └── e2e_viewport/                # Windowed Houdini IPR + cancellation + backend tests
└── CMakeLists.txt                   # Links strictly against $HOUDINI_ROOT USD/TBB/OpenEXR/Python
```

---

## 3. Scene, Primitive & Memory Engineering (`hdCycles`)

### Geometry & Primitives

* **Meshes & Subdivision:** Full `HdMesh` translation with smooth/sharp creases, subdivision levels, and adaptive displacement.
* **Instancing & Packed Primitives:** Native `HdInstancer` / `PointInstancer` support (including nested instancers) without flattening geometry. Forward per-instance `primvars` (`int`, `float`, `vec2/3/4`, `color3f`) directly to Cycles `Object` attributes.
* **Curves & Hair:** Native `HdBasisCurves` (cubic, linear, Catmull-Rom, B-spline) to Cycles `Hair` with per-vertex/varying/uniform width, UV, and custom primvars.
* **Volumes:** Zero-copy OpenVDB / NanoVDB handoff for `density`, `temperature`, `flame`, and `vel` grids. Support velocity-based motion blur, heterogeneous step-rate controls, and clipping thresholds.
* **Motion Blur:** Multi-segment transform and deformation motion blur pulled from USD time samples, aligned with Houdini's shutter open/close interval.

### Memory & Color Management

* **Texture memory & `.tx` Caching:** Background OIIO `maketx` conversion into a content-hashed disk cache (`$HOUDINI_TEMP_DIR/cycles_tx_cache`). The Solaris texture memory target caps dimensions at image load time. Cycles GPU devices control host-memory placement for eligible allocations according to available memory and device capabilities.
* **OCIO Parity:** Automatically read Houdini's active `OCIO` environment and display/view transform so Solaris viewport renders and `husk` EXR outputs match 1:1.

---

## 4. Shading, MaterialX / Karma Translation & OSL

1. **Zero-Rebuild MaterialX / Karma Compatibility (`mtlx_translator`):**
* Map `UsdPreviewSurface`, `open_pbr_surface`, `standard_surface`, and core Karma nodes (`kma_...`) to Cycles `Principled BSDF`, `Principled Volume`, and math/image nodes.
* Translate `geompropvalue` / `UsdPrimvarReader` to Cycles `Attribute` nodes so SOP/LOP attributes (`Cd`, `pscale`, custom `int`/`float` primvars) work without rewiring.
* Unsupported nodes degrade gracefully to a diagnostic magenta fallback with a structured warning (never crashing `houdini` or `husk`).

2. **Native Cycles Nodes (`sdrCycles`):**
* Register all Cycles shader nodes via USD `Sdr` so Solaris Material Library exposes them natively.
* Provide a `hython` generator script that builds the **Cycles Material Builder VOP** HDA with clean parameter grouping, sensible defaults, and native Cycles nodes (`Principled BSDF`, `Principled Volume`, `Light Path`, `Ambient Occlusion`, `Ray Portal`).

3. **Live OSL Support:**
* Detect `.osl` shader references, compile on demand to `.oso` in `$HOUDINI_TEMP_DIR/cycles_osl_cache`, and expose OSL parameters dynamically in Solaris.

---

## 5. Artist UX, LOPs & Viewport IPR

### Everyday Workflow

* **Viewport:** Select **Cycles** directly from the Solaris Scene View renderer menu. Supports native camera tumbling, region render, and viewport AOV cycling (Beauty, Diffuse, Glossy, Normal, Denoised).
* **Shelf (`cycles.shelf`):** 4 focused actions: *Switch Viewport to Cycles*, *Drop Cycles Render Settings*, *Convert Selected to Cycles Material*, and *Open Cycles Diagnostics*.
* **Non-Blocking IPR & HUD:**
* Dedicated render thread with immediate `Session::cancel()` on camera movement, timeline scrub, or prim edit to keep Houdini UI responsive.
* Non-blocking viewport HUD overlay showing the active backend, sample progress, and render status. The delegate reports the texture resolution policy in render stats.

### LOP Parameter Schemas (Serialized to USD Attributes)

* **`Cycles Render Settings LOP` (`cycles:*` on `RenderSettings` prim):**
* *Sampling:* `cycles:samples`, `cycles:use_adaptive_sampling`, `cycles:adaptive_threshold`, `cycles:min_samples`, `cycles:seed`.
* *Light Paths:* `cycles:max_bounces`, `cycles:diffuse_bounces`, `cycles:glossy_bounces`, `cycles:transmission_bounces`, `cycles:volume_bounces`, `cycles:sample_clamp_direct`, `cycles:sample_clamp_indirect`, `cycles:caustics_reflective`, `cycles:caustics_refractive`.
* *Device & Memory:* `cycles:device_type` (`OPTIX`, `CUDA`, `HIP`, `METAL`, `CPU`), `cycles:device_mask`, and texture resolution target `cycles:vram_limit_mb`. Solaris preserves the authored legacy `cycles:out_of_core` value for compatibility. The GPU backend owns host-memory placement.
* *Denoising:* `cycles:use_denoising`, `cycles:denoiser` (`OPTIX`, `OIDN`), `cycles:denoising_input_passes` (`RGB`, `RGB_ALBEDO`, `RGB_ALBEDO_NORMAL`), `cycles:denoising_start_sample`.
* *AOVs:* Standard USD `RenderVar` / `RenderProduct` wiring for Beauty, Light Path passes, Z-Depth, Normal, Position, Motion Vector, Per-Light-Group AOVs, and Cryptomatte.

* **`Cycles Render Geometry Settings LOP` (`cycles:object:*` on target prims):**
* `cycles:object:is_shadow_catcher`, `cycles:object:is_holdout`, `cycles:object:visibility:camera/diffuse/glossy/transmission/shadow`, `cycles:object:subdivision_dicing_rate`.

* **Camera & Light API Schemas:**
* Camera: panoramic/fisheye lens projection, rolling shutter.
* Lights: `cycles:light:spread`, `cycles:light:is_portal`, `cycles:light:lightgroup`, `cycles:light:max_bounces`.

---

## 6. Production Outputs, AOVs & Denoising

* **AOVs:** Map USD `RenderVar`s directly to Cycles passes (Diffuse/Glossy/Transmission/Volume Direct & Indirect, Emission, Environment, Z-Depth, Normal, Position, Vector, and **per-light-group AOVs**).
* **Cryptomatte:** Multi-layer `CryptoObject`, `CryptoMaterial`, and `CryptoAsset` written cleanly to multi-part EXR via `husk`.
* **Denoising:** OptiX Denoiser and OIDN (GPU/CPU) available for both interactive viewport post-processing and final `husk` output.
* **Farm Parity:** All LOP/VOP settings serialize strictly to USD attributes so headless `husk --renderer Cycles` produces pixel-identical output to the workstation.

---

## 7. Build, ABI Isolation & Packaging

* **Strict `$HOUDINI_ROOT` Linking:** Link against Houdini's bundled USD, TBB, OpenEXR, and Python. Never ship conflicting USD or Python DLLs.
* **Symbol Isolation:** Build with `-fvisibility=hidden` (Linux/macOS) and explicit DLL export lists (Windows) so Cycles' internal OIIO/OSL/LLVM symbols never collide with Houdini's.
* **Package Manifest (`packages/cycles.json`):**
```json
{
  "env": [
    { "CYCLES_HOUDINI_ROOT": "$HOUDINI_PACKAGE_PATH/cycles" },
    { "PXR_PLUGINPATH_NAME": "$CYCLES_HOUDINI_ROOT/dso/usd_plugins" },
    { "HOUDINI_OTLSCAN_PATH": "$CYCLES_HOUDINI_ROOT/otls" },
    { "HOUDINI_TOOLBAR_PATH": "$CYCLES_HOUDINI_ROOT/toolbar" },
    { "PYTHONPATH": "$CYCLES_HOUDINI_ROOT/python3.11libs" }
  ]
}
```

* **CI Matrix:** Automated builds per Houdini `major.minor` (e.g., 21.0, 22.0) across Windows (`CUDA/OptiX`), Linux (`CUDA/OptiX`, `HIP`), and macOS (`Metal`).

---

## 8. Causal Verification & Release-Gate Protocol

Survival checks (`exit 0`, non-crash, or AST/text greps) are rejected as insufficient proof. Every release candidate must pass four automated gates against the **installed `packages/cycles.json` artifact** on a **clean, committed Git tree**:

### Gate 1: Real UI & Parameter Plumbing (`hython`)

* Launch `hython` with only `packages/cycles.json` installed on a blank `.hip`.
* Instantiate `Cycles Render Settings LOP`, `Cycles Geometry Settings LOP`, and `Cycles Material Builder VOP`.
* Exercise every parameter callback, disable-when rule, and USD stage cook; verify exact `cycles:*` USD attributes are authored on the stage.

### Gate 2: Causal ON/OFF Ablations & Isolation (`husk`)

* **Parameter Ablations:** For every core control (*Shadow Catcher*, *Holdout*, *Denoising*, *Light Spread*, *Max Bounces*, *Motion Blur*, *Light Groups*, *MaterialX/Karma translation*), render the same deterministic USD scene twice via `husk --renderer Cycles` with only that control toggled ON vs. OFF and assert a quantitative pixel/AOV delta (`oiiotool --diff` / channel mean-variance threshold).
* **Two-Object Isolation:** Place at least two distinct prims/instances in every per-object test. Mutate Prim A (e.g., Shadow Catcher or Ray Visibility) and assert Prim B's pixels/alpha remain unchanged. Verify distinct `PointInstancer` primvars (`Cd`, `int`, `float`) produce distinct shaded outputs per instance.
* **Composition Gate:** Render a single scene combining **OpenVDB volume + velocity motion blur + PointInstancer primvars + Cryptomatte + OptiX denoising** and assert every feature's signature is present in the multi-part EXR simultaneously.

### Gate 3: Live Windowed Viewport IPR & Hardware Lifecycle

* Launch a real windowed Houdini session (no dummy/headless bridge), switch the Solaris viewport to `Cycles`, and trigger: camera tumble, material edit, and timeline scrub.
* Assert: non-empty viewport capture, confirmed GPU backend execution (not silent CPU fallback), and `Session::cancel()` latency within budget.
* **VRAM & Teardown:** Render a 50-frame animated `husk` sequence (deforming mesh + VDB) and assert **zero post-warmup VRAM growth**. Switch viewport renderer `Cycles` → `Karma` → `Cycles` and assert GPU memory reclamation on unload.

### Gate 4: Commit-First, Hash-Matched Receipts

* Emit a machine-readable JSON receipt per gate (`receipts/gate_<n>.json`) containing: `git_head`, package archive `sha256`, Houdini build version, GPU model/driver, active backend, zero undisclosed skips, VRAM deltas, and paths to golden-frame diff images.
* Any dirty working tree, mismatched hash, or skipped test automatically fails the release gate.

---

## 9. Phased Delivery Roadmap

1. **Phase 1 — Core Solaris MVP:** Upstream Cycles Hydra build against `$HOUDINI_ROOT`, `packages/cycles.json`, basic `husk` rendering, `UsdPreviewSurface`, Gate 1 & Gate 4 harness scaffold.
2. **Phase 2 — VFX Fidelity:** `PointInstancer` primvars, OpenVDB/NanoVDB velocity blur, `HdBasisCurves`, multi-segment motion blur, AOVs + multi-layer Cryptomatte, Gate 2 ablation/composition suite.
3. **Phase 3 — Artist UX & Lookdev:** `sdrCycles` + `Cycles Material Builder VOP`, `Cycles Render Settings` & `Geometry Settings` LOPs, MaterialX/OpenPBR/Karma translation, live OSL, OptiX/OIDN denoising, viewport HUD, Gate 3 live IPR & VRAM lifecycle suite.
4. **Phase 4 — Commercial Hardening:** Background `.tx` out-of-core cache, multi-version CI matrix, farm licensing, and optional legacy `/out` HDK ROP bridge.
