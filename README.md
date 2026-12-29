# Cycles for Houdini (`houdini-cycles`)

Apache 2.0 integration of the **Blender Cycles** path tracer for **Houdini 21.0 Solaris (USD Hydra 2)** and `husk`, built on a shared C++ `cycles_bridge` core with an optional preserved classic Direct HDK front-end.

**[User Guide & Quick Start (with GUI Screenshots)](docs/USER_GUIDE.md)** | **[GitHub Releases (`v0.2.0`)](https://github.com/trdillman/houdini-cycles/releases/tag/v0.2.0)** | **[v0.2.0 Spec](docs/V0.2.0_SPEC.md)** | **[Technical Specification](docs/TECHNICAL_SPEC.md)**

![Cycles for Houdini rendering live in Houdini 21.0 Solaris](docs/images/01_solaris_viewport_cycles.png)

## Supported Matrix (`v0.2.0`)

| Platform | Houdini Build | GPU Backend | Status |
| --- | --- | --- | --- |
| Windows 10/11 (x64) | `21.0.440` | NVIDIA RTX (CUDA `12.9` / OptiX `9.0`), OIDN `2.2.2` (CPU+CUDA), CPU OSL | **Released (`v0.2.0`)** |
| Linux (x64) | `21.0` / `22.0` | CUDA/OptiX, HIP | Planned (`v0.3.0`) |
| macOS (arm64) | `21.0` / `22.0` | Metal | Planned (`v0.3.0`) |

> **ABI Lock Note:** `cycles.json` intentionally locks `"enable": "$HOUDINI_VERSION == '21.0.440'"` for HDK/USD ABI safety. Users on a different Houdini daily build will need a build matching that version.

## Download & Install (End Users)

The public v0.2.0 asset is build `fdf55ce`. For a local review build, use the ZIP and matching `SHA256SUMS.txt` produced together in `dist/releases/`. Check the build ID in `receipts/gate_4.json` before installing.

Download the self-contained Houdini package ZIP from [**GitHub Releases (`v0.2.0`)**](https://github.com/trdillman/houdini-cycles/releases/tag/v0.2.0) — no installer or modification to Houdini's installation directory is required. For a step-by-step walkthrough with GUI screenshots, see the [**User Guide & Quick Start**](docs/USER_GUIDE.md).

1. **Verify SHA-256 and unblock the downloaded ZIP (PowerShell):**
   ```powershell
   Get-FileHash .\cycles-for-houdini-0.2.0-h21.0-win64-optix-fdf55ce.zip -Algorithm SHA256
   Unblock-File .\cycles-for-houdini-0.2.0-h21.0-win64-optix-fdf55ce.zip
   ```
   Published `fdf55ce` ZIP SHA-256: `BCD831442539542A53315A4C409030B1F9528980BFF927FBF3D7D820653C0372`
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

### Environment Variables

- `HDCYCLES_GPU_DIAGNOSTICS=1` — print device selection, OptiX initialization, and memory telemetry (off by default).
- `CYCLES_TX_CACHE_DIR=<path>` (or `CYCLES_TX_CACHE_ENABLE=1`) — enable automatic mipmapped `.tx` texture caching via Houdini's `imaketx` / `maketx`.

## Known Limitations (`v0.2.0`)

- **Windows / Houdini `21.0.440` only** in `v0.2.0` (Linux/macOS and Houdini `22.0` deferred to `v0.3.0`).
- **Embree disabled (`WITH_CYCLES_EMBREE=OFF`)** on Windows Houdini `21.0.440`: Cycles' precompiled `embree4.dll` imports `sycl7.dll` + legacy `tbb.dll` and crashes during Houdini 21 process teardown; CPU BVH2 is active and supports live CPU OSL.
- **CPU OSL only:** Out-of-process `oslc.exe` + runtime `oslexec` runs on CPU (`cycles:device_type=CPU`); OptiX GPU OSL is planned for `v0.3.0`.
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

The full build uses Cycles fork revision `550a31c8c7b1028ecc880b349a1ada61b86935ad` and the checked-in `tools/build/cycles-h21.patch`. Bootstrap it with Git credentials for the [private Cycles fork](https://github.com/trdillman/cycles_houdini_renderer), or use `--repository <local-mirror>` with an authorized clone containing the revision.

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
