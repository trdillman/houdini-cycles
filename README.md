# Cycles for Houdini (`houdini-cycles`)

Apache 2.0 integration of the **Blender Cycles** path tracer for **Houdini 21.0 Solaris (USD Hydra 2)** and `husk`, built on a shared C++ `cycles_bridge` core with an optional preserved classic Direct HDK front-end.

**[User Guide & Quick Start (with GUI Screenshots)](docs/USER_GUIDE.md)** | **[GitHub Releases (`v1.0.0`)](https://github.com/trdillman/houdini-cycles/releases/tag/v1.0.0)** | **[v0.3.0 → v1.0.0 Roadmap](docs/V0.3.0_ROADMAP.md)** | **[Technical Specification](docs/TECHNICAL_SPEC.md)**

![Cycles for Houdini rendering live in Houdini 21.0 Solaris](docs/images/01_solaris_viewport_cycles.png)

## Gallery & Benchmarks

The [production gallery](gallery/production/README.md) contains seven reproducible 4K workloads with native scene verification and a benchmark runner. The images below are the showcase renders at `1280x720`; measurements are in [`gallery/BENCHMARKS.md`](gallery/BENCHMARKS.md).

| Multi-Instancer | OpenVDB Volume | Karma Hair |
| --- | --- | --- |
| ![Multi-Instancer Shared Prototype](gallery/01_multi_instancer.png) | ![OpenVDB Variable-Density Volume](gallery/02_openvdb_volume.png) | ![Karma Hair Blonde](gallery/03_kma_hair.png) |
| OpenPBR 1.2 Lookdev | Procedural Light Material | LPE Diffuse & Glossy |
| ![OpenPBR 1.2 Haze and Emission](gallery/04_openpbr12_lookdev.png) | ![Procedural Light Material](gallery/05_light_material_procedural.png) | ![LPE Diffuse vs Glossy](gallery/06_lpe_diffuse_glossy.png) |

## Manual & Architecture Docs

- [**Workflow Manual**](docs/manual/index.md) — focused installation, materials, lighting, cameras, volumes, rendering, and troubleshooting guides, also packaged as offline Houdini help.
- [**User Manual (`docs/MANUAL.md`)**](docs/MANUAL.md) — installation, Solaris workflow, render settings, and troubleshooting.
- [**Materials (`docs/MATERIALS.md`)**](docs/MATERIALS.md) — MaterialX, OpenPBR 1.2, Karma (`kma_*`), and native Cycles shader translation.
- [**Lighting & AOVs (`docs/LIGHTING_AOVS.md`)**](docs/LIGHTING_AOVS.md) — light materials, light linking, LPEs, and multi-pass EXR outputs.
- [**Instancing & Volumes (`docs/INSTANCING_VOLUMES.md`)**](docs/INSTANCING_VOLUMES.md) — USD `PointInstancer` prototypes and OpenVDB volume rendering.
- [**Performance & ABI (`docs/PERFORMANCE_ABI.md`)**](docs/PERFORMANCE_ABI.md) — GPU/OptiX tuning, VRAM limits, and HDK/USD ABI compatibility.
- [**v0.3.0 Roadmap (`docs/V0.3.0_ROADMAP.md`)**](docs/V0.3.0_ROADMAP.md) — upcoming platform, GPU OSL, and Houdini 22.0 plans.

## Supported Matrix (`v1.0.0`)

| Platform | Houdini Build | GPU / CPU Backends | Status |
| --- | --- | --- | --- |
| Windows 10/11 (x64) | `21.0.440` | Cycles `5.3` (`b3f6262` + 42 declared patches), NVIDIA RTX (CUDA `12.9` / OptiX `9.0`), OptiX GPU OSL, static no-SYCL Embree `4.3.2` (CPU BVH), OIDN `2.2.2` (CPU+CUDA), CPU OSL, Deep EXR (OptiX), Checkpoints + Hybrid OPTIX+CPU, live Copernicus `op:`, Gaussian Splatting + sorted depth peeling, Ptex CUDA, OpenPGL, classic HDK ROP + 26 HDAs | **Released (`v1.0.0`)** |
| Linux (x64) | `21.0` / `22.0` | CUDA/OptiX, HIP | Deferred / Unqualified |
| macOS (arm64) | `21.0` / `22.0` | Metal | Deferred / Unqualified |

> **ABI Lock Note:** `cycles.json` intentionally locks `"enable": "$HOUDINI_VERSION == '21.0.440'"` for HDK/USD ABI safety. Users on a different Houdini daily build will need a build matching that version.

## Download & Install (End Users)

The latest release is `v1.0.0` (Windows `21.0.440`, Cycles `5.3` + 42 declared patches, CUDA `12.9` / OptiX `9.0`, OptiX GPU OSL, static no-SYCL Embree `4.3.2`). For a local review build, use the ZIP and matching `SHA256SUMS.txt` produced together in `dist/releases/`. Check the build ID in the attached release manifest and receipts before installing.

Download the self-contained Houdini package ZIP from [**GitHub Releases (`v1.0.0`)**](https://github.com/trdillman/houdini-cycles/releases/tag/v1.0.0) — no installer or modification to Houdini's installation directory is required. For a step-by-step walkthrough with GUI screenshots, see the [**User Guide & Quick Start**](docs/USER_GUIDE.md).

1. **Verify SHA-256 and unblock the downloaded ZIP (PowerShell):**
   ```powershell
   Get-FileHash .\cycles-for-houdini-1.0.0-h21.0-win64-optix-<sha>.zip -Algorithm SHA256
   Unblock-File .\cycles-for-houdini-1.0.0-h21.0-win64-optix-<sha>.zip
   ```
   Check the exact release ZIP SHA-256 in the attached `SHA256SUMS.txt` and `gate_4.json` on the GitHub Release page.
   *(Running `Unblock-File` removes Windows SmartScreen "Mark of the Web" warnings on unsigned DLLs.)*

2. **Extract into your Houdini packages directory:**
   ```text
   %USERPROFILE%\Documents\houdini21.0\packages\
   ├── cycles.json
   └── cycles\
   ```
   *(For studio or render-farm deployments, extract to a shared path and set `HOUDINI_PACKAGE_DIR` to the folder containing `cycles.json`.)*

3. **Launch Houdini `21.0.440` and render:**
   - Switch to the **Solaris** desktop and choose **Cycles** from the Scene View renderer menu (or use the **Cycles** shelf).
   - Drop **Cycles Render Settings LOP** (`cycles::rendersettings::1.0`) to configure sampling, light paths, OptiX denoising, and AOVs.
   - Use **Cycles Material Builder** (`cycles::materialbuilder::1.0`) inside a Material Library LOP for native Cycles shading.

### Headless / Farm Rendering (`husk`)

```powershell
husk -R HdCyclesPlugin --gpu -s /Render/rendersettings path\to\scene.usd -o 'render.$F4.exr'
```

Single-quote output paths containing `$F4` in PowerShell so `husk` can
substitute the frame number. To test a package without loading a copy from
your usual Houdini profile, use both a fresh `HOUDINI_USER_PREF_DIR` and
`HOUDINI_PACKAGE_DIR` in a separate PowerShell window.

### Environment Variables

- `HDCYCLES_GPU_DIAGNOSTICS=1` — print device selection, OptiX initialization, and memory telemetry (off by default).
- `CYCLES_TX_CACHE_DIR=<path>` (or `CYCLES_TX_CACHE_ENABLE=1`) — enable automatic mipmapped `.tx` texture caching via Houdini's `imaketx` / `maketx`.

## Verified Qualification Summary (`v1.0.0`, Windows / Houdini `21.0.440`)

Qualified on Windows x64, Houdini `21.0.440`, RTX 4080 SUPER (Driver `621.14`), CUDA `12.9` / OptiX `9.0`, MSVC `14.39`:

- **Core Gate 1** (`v1_gate_1.json`): **PASS** (`skipped_count: 0`, `git_dirty: false`)
- **Core Gate 2** (`v1_gate_2_r3.json`): **PASS (`68/68`, `skipped_count: 0`, `git_dirty: false`)**
- **Core Gate 3** (`v1_gate_3_r3.json`): **PASS (`9/9`, `skipped_count: 0`, `git_dirty: false`)** — 50-frame in-flight `husk` VRAM test: `f10 = 2667.55 MB`, `f48 = 2667.55 MB`, **`0 MB` drift**, **`0 MB` teardown**, zero crash logs
- **ABI Collision Audit** (`v1_gate_abi_audit.json` + `v1_main_gate_abi_audit.json`): **PASS (`31` DLLs, `0` collisions, `0` leaked exports)**
- **Node Catalog** (`verify_hdcycles_node_catalog.py`): **PASS (`16/16`)**
- **Native `ctest` Suite**: **PASS (`69/69`)**
- **OptiX GPU OSL** (`gate_gpu_osl.py`): **PASS (`4/4`)** — cold `327.07s`, warm `8.03s` (`40.7x` speedup), ablation RMS `0.465304`, warm/precompiled RMS `0.0`
- **Graph Error Recovery** (`graph_error_recovery.py`): **PASS (`11/11` phases)** — multi-owner rejections verified, recovered RMS `0.0`, causal color edit RMS `24.655`
- **Deep EXR on OptiX** (`deep_exr_verify.exe`, no `--gpu`): **PASS** — `transparent_layers` (`12288` samples, `flatten_max_error = 3.81e-6`), `volume_layers` (`10267` samples, `6171` volume samples, `flatten_max_error = 1.67e-6`)
- **Parity Sweep**: **16/26 PASS** (`gate_checkpoint`, `checkpoint_hybrid_optix`, `classic_artist_sockets`, `classic_optional_lights`, `gate_houdini_shader_controls_svm_osl`, `gate_houdini_shader_controls_connected`, `karma_mtlx_parity`, `lightgroup_aov_cpu`, `lightgroup_aov_optix`, `gsplat_peel_cpu`, `gsplat_peel_optix`, `instanced_lights_runtime`, `geometry_lights_runtime`, `gallery_verify_scenes`, `lighting_semantics_runtime`, `gate_materialx_literal_colors`)
- **Clean-Install ZIP Gate** (`v1_main_gate_clean_install.json`): **PASS** (`clean_env_verified: true`)

## Known Limitations & Deferred Targets (`v1.0.0`)

- **Windows / Houdini `21.0.440` only:** Linux (CUDA/OptiX, HIP), macOS (Metal), and Houdini `22.0` native qualification are deferred (unqualified; no release assets published for those targets).
- **`husk --gpu` AOV limitation:** Houdini `21.0.440` `husk --gpu` switches into viewport/Hgi mode and drops custom USD `RenderProduct` AOVs (including Deep EXR beauty companion files). Omit `--gpu` for multi-AOV, LPE, lightgroup, and Deep EXR batch renders.
- **CPU Deep EXR & invalid-bake edge cases:** CPU SVM renders of `transparent_layers.usda` and invalid bake sources (`/World/Missing`) hit a deterministic Cycles 5.3 CPU TBB segfault (`0x80000001` inside `kernel_data_fetch(tri_vindex, prim)`). Deep EXR transparent and volume renders pass cleanly on **OptiX**.
- **Partial parity suite edge cases:**
  - `distinct_products.usda` mixes `[64, 64]` and `[96, 64]` products, which `husk 21.0.440` rejects before rendering.
  - `light_filters_runtime`: `13/14` (`linked_none:causal` empty `filterLink` collection edge case).
  - `lpe_denoise_optix`: `73/81` (8 checks remaining).
  - `gate_temporal_denoise`: all 5 runs `rc=0` with expected reset events; `cut_reset_rms = 0.000644` vs `1e-6` threshold.
  - `bake_normal_ablation`: `self` and `projected` pass; `invalid` hits the CPU `0x80000001` crash noted above.
  - `native_material_errors`: `6/9` (`unknown_output`, `filter_missing_node`, `filter_missing_output`).
  - `gate_native_shader_parity`: `44/58`.
  - `material_override_runtime`: `clay` renders black on OptiX while `replacement_blue` works.
  - `gsplat_motion_cpu`/`optix`: `displayColor` passes; `--disable-motionblur` is not forwarded when the USD stage has no `RenderProduct`.
- **Solaris renderer switching:** the package defaults to two cached render delegates in Houdini `21.0.440`. An explicitly configured `HOUDINI_ACTIVE_RENDER_DELEGATE_COUNT` is preserved.
- **Solaris texture memory:** `cycles:vram_limit_mb` selects a resolution cap for new Cycles image loads. Cycles manages host-memory fallback internally. Hydra disables Cycles auto-tiling to preserve `OutputDriver` writes.

## Architecture

1. **Primary Workflow — Solaris / USD Hydra 2 (`src/hdCycles`, `src/sdrCycles`, `src/mtlx_translator`, `src/common`):**
   - Hydra 2 `HdCyclesSceneIndexPlugin` + `HdCyclesDelegate` for Solaris Viewport IPR and `husk` rendering.
   - OpenUSD `25.05` `Sdr` node discovery (`sdrCycles`).
   - MaterialX / OpenPBR / Karma (`kma_*`) / `UsdPreviewSurface` → Cycles shader compiler (`mtlx_translator`), with diagnostic magenta fallback for unsupported nodes.
   - Shared C++17 `.tx` cache library (`src/common`).
2. **Preserved Secondary Workflow — Classic Direct HDK (`src/hdk_bridge`):**
   - Co-loaded `/obj` + `/mat` + `/out` ROP (`cycles_houdini_rop.dll`), Scene Viewer IPR, Pyro/OpenVDB, and multi-pass EXR + Cryptomatte.

## Developer Build Quick Start (Windows Houdini `21.0.440`, MSVC `14.39`, CUDA `12.9`, OptiX `9.0`)

Use an x64 Visual Studio 2022 developer shell initialized with `vcvars64.bat -vcvars_ver=14.39`. Install CMake 3.22 or newer, Ninja, Git, and Python 3.11 or newer. The host contract tests require only the compiler, CMake, and Ninja.

```powershell
cmake --preset win-host-tests
cmake --build --preset win-host-tests
ctest --preset win-host-tests
```

The development build uses official Cycles 5.3 revision `b3f6262640f1a2f2d10b55b6ffccbf310ce0f981` and the ordered integration layers in [`tools/build/cycles-patches.json`](tools/build/cycles-patches.json). The bootstrap tool fetches the public upstream repository and verifies the exact combined tree. Use `--repository <local-mirror>` with an authorized clone containing that revision, and `--destination <path>` to keep an existing engine checkout intact.

```powershell
python tools/build/bootstrap_cycles.py
```

Point the production preset at the installed SDKs and the provisioned binaries. The two Blender library revisions refer to [`blender/lib-windows_x64`](https://projects.blender.org/blender/lib-windows_x64).

| Environment variable | Directory contents |
| --- | --- |
| `HOUDINI_ROOT` | Houdini `21.0.440`, including `bin`, `toolkit` and `custom/houdini/dsolib`. |
| `CUDA_PATH` | CUDA toolkit `12.9`, including `bin/nvcc.exe`. |
| `OPTIX_ROOT_DIR` | OptiX SDK `9.0`, including `include/optix.h`. |
| `CYCLES_PRECOMPILED_LIBRARIES_DIR` | Blender Windows libraries at `283d5458d373814824e5675d6fcd7a67d7c50cfb`, including `epoxy`, `boost` and `zlib`. |
| `HOUDINI_CYCLES_FMT_ROOT` | `fmt` directory from `17e87e0869383bcf1dd8339502e6008b7c0c8eb0`, including `lib/cmake/fmt`. |
| `HOUDINI_CYCLES_SHADER_DEPS_DIR` | `OpenImageIO`, `aom`, `imath`, `openexr`, `openjph` and `osl` directories from `17e87e0869383bcf1dd8339502e6008b7c0c8eb0`. |
| `HOUDINI_CYCLES_RUNTIME_BIN_DIR` | Supporting Windows runtime DLL bundle for package staging. Supply the provisioned bundle from the Houdini build workstation or pass `--runtime-bin-source` to the staging script. |

On the self-hosted Windows GPU runner, set these variables in the runner environment. `CYCLES_ENGINE_REPOSITORY` can point to a local Cycles mirror. With the engine and provider directories in place, configure, build, stage and run qualification from the repository root.

```powershell
cmake --preset win-h21-optix
cmake --build --preset win-h21-optix
python tools/package/stage_monorepo_package.py --build-dir build/win-h21-optix --out-dir dist/h21
python tests/harness/run_all_gates.py --package-dir dist/h21
```

## License & Attribution

Licensed under the **Apache License 2.0** (see `LICENSE`, `NOTICE`, and `THIRD_PARTY_NOTICES.txt`). Cycles for Houdini is an independent integration powered by Blender Cycles and is not affiliated with or endorsed by the Blender Foundation or SideFX.
