# Performance, ABI Safety & Release Qualification

Documents the 6-gate causal qualification suite, DLL ABI/export auditing, VRAM tracking and texture budget policy, isolated clean-install ZIP verification, multi-OS CI matrix, and optional DLSS build flag.

---

## 6/6 Causal Qualification Gates

Qualification runs on real Houdini `21.0.440` + `NVIDIA GeForce RTX 4080 SUPER` (Driver `621.14`, `OPTIX`) via `tests/harness/run_all_gates.py` and emits machine-readable JSON receipts in `receipts/`.

| Gate | Receipt | What It Verifies | Latest Verified Status |
| --- | --- | --- | --- |
| **Gate ABI Audit** | `receipts/gate_abi_audit.json` | Every staged DLL checked for `$HFS/bin` collisions, forbidden `sycl*.dll`/`embree4.dll` imports, and leaked exports | **PASS** (`31/31` DLLs, `0` collisions, `0` forbidden imports, `0` leaked exports) |
| **Gate 1 (UI Plumbing)** | `receipts/gate_1.json` | LOP/VOP/ROP authoring, USD attribute serialization, disable-when rules, OSL dynamic params, HUD attr, sRGB `.tx` pixel | **PASS** (`12/12`, `skipped=0`) |
| **Gate 2 (Causal Ablations)** | `receipts/gate_2.json` | Live `husk` ablation suite: shadow catcher vs holdout, OptiX/OIDN denoising, light spread, bounces, motion blur (camera/deform/volume/rolling shutter), light groups, light linking, procedural light mats, Karma LPEs, MaterialX/OpenPBR 1.2/glTF PBR/Karma Hair/VEX Principled, `PointInstancer` nested & shared proto dedup, curves, subdiv/disp, live `.tx` cache, OCIO parity, CPU BVH & live CPU OSL, panoramic/fisheye cameras, VRAM texture budget | **PASS** (`33/33` on `ebe9543`; `29/29` on Phase 1 `b70e7af`, `skipped=0`) |
| **Gate 3 (Viewport IPR & VRAM)** | `receipts/gate_3.json` | `husk_50_frame_vram`, `windowed_viewport_ipr`, `ocio_viewport_vs_husk_parity`, `viewport_hud_overlay` | **PASS** (`4/4`, `skipped=0`) |
| **Gate Clean-Install ZIP** | `receipts/gate_clean_install.json` | Fresh isolated extraction of release ZIP, SHA-256 verification, DLL isolation, isolated `oslc.exe`, live `husk` OptiX render | **PASS** (`503` verified files, `all_dlls_isolated=true`, `oslc_isolated_ok=true`, `husk_rc=0`, `optix_active=true`, `husk_peak_dedicated_mb=1670.48`, `husk_rms_vs_black=0.505748`) |
| **Gate 4 (Commit & Receipts)** | `receipts/gate_4.json` | Clean git state, matching manifest/ZIP SHA-256, all sub-gates verified | **PASS** (`6/6` on `main` `d3b4cb7`, `skipped_count=0`, `git_dirty=false`) |

---

## DLL ABI Collision & Export Leak Guard (`tools/ci/check_dll_abi.py`)

Runs against every staged `.dll` in `cycles/runtime_stage` (31 DLLs on Windows H21):

1. **Houdini `$HFS/bin` collision check:** Imports matching `$HFS/bin/*.dll` must appear in the explicit `ALLOWED_HFS_EXACT` or `ALLOWED_HFS_PREFIXES` allowlist (e.g., `tbb12.dll`, `openvdb_sesi.dll`, `opencolorio_sidefx.dll`, `openimagedenoise.dll`, `libpxr_*`).
2. **Forbidden runtime imports:** Fails immediately if any binary imports `sycl*.dll` or `embree4.dll`.
3. **Leaked exports:**
   - First-party plugin DLLs (`hdCycles.dll`, `hdCyclesDiscovery.dll`, `sdrCycles.dll`, `cycles_houdini_rop.dll`) must not export `OIIO`, `CyclesOIIO`, `OSL::`, `rtcNew`, `rtcCommit`, `oidnNew`, or `oidnExecute`.
   - Any staged DLL exporting `rtc*` or `*embree*` fails the audit.

### Embree 4 Guard (`cmake/Houdini21Toolchain.cmake`)

- `WITH_CYCLES_EMBREE=OFF` by default on Houdini 21+ because dynamic Embree 4 with SYCL crashes during Houdini process teardown.
- Enabling Embree requires a local **static, no-SYCL** Embree 4 build (`-DEMBREE_STATIC_LIB=ON -DEMBREE_SYCL_SUPPORT=OFF`), `-DEMBREE_ROOT_DIR=<prefix>`, and `-DHOUDINI_CYCLES_STATIC_EMBREE_NO_SYCL=ON`.
- CMake rejects builds missing `#define EMBREE_STATIC_LIB`, defining `#define EMBREE_SYCL_SUPPORT`, missing static `lib/embree4.lib`, or containing any `*sycl*` or `embree4*.dll` artifacts.

### OpenVDB & OIDN Guards

- Requires `Houdini::Dep::openvdb_sesi` — refuses third-party OpenVDB substitution.
- Warns if `WITH_CYCLES_OPENIMAGEDENOISE=ON` without `HOUDINI_CYCLES_ALLOW_OIDN_ABI=ON` to prevent ONNX Runtime conflicts; defaults to in-process OptiX denoising.

---

## Per-Process VRAM Tracking & Texture Budget Policy

- **Per-process PDH VRAM tracking:** Qualification measures dedicated GPU memory per process (e.g., `husk_peak_dedicated_mb` recorded in `gate_clean_install.json` and `husk_50_frame_vram` in `gate_3.json`). Unit-tested via `tests/harness/test_vram_tracker.py`.
- **`cycles:vram_limit_mb` → `scene->params.texture_limit`:** The **Texture Memory Target (MB)** control on `Cycles Render Settings LOP` caps the longest-side resolution for newly loaded Cycles images:

| `cycles:vram_limit_mb` | Behavior |
| --- | --- |
| `0` | Native texture resolution (no cap) |
| `1–512` MB | 64 px cap |
| `513–4096` MB | 2048 px cap |
| `> 4096` MB | 4096 px cap |

> Restart the renderer after changing `cycles:vram_limit_mb` to reload textures already resident in memory. Host-memory fallback is managed internally by Cycles/GPU backend. Hydra disables Cycles auto-tiling to preserve `OutputDriver` writes.

---

## Clean-Install Isolated ZIP Verification

`gate_clean_install_zip` unpacks the release ZIP into a fresh temp directory with no repo paths on `PATH`, then asserts:

- Every file listed in `package_manifest.json` matches its SHA-256 (`502` files on `ebe9543`).
- `LICENSE`, `NOTICE`, and `THIRD_PARTY_NOTICES.txt` are present.
- `hdCycles.dll`, `hdCyclesDiscovery.dll`, `sdrCycles.dll`, `epoxy-0.dll`, and `oslexec.dll` load strictly from inside the extracted package directory (`all_dlls_isolated=true`).
- `openimagedenoise.dll` resolves cleanly from Houdini `$HFS/bin`.
- Packaged `oslc.exe` executes from inside the extracted directory (`oslc_isolated_ok=true`).
- Headless `husk` renders on OptiX (`husk_rc=0`, `optix_active=true`, `husk_rms_vs_black=0.505748`).

---

## Multi-OS CI Matrix (`.github/workflows/ci.yml`)

Pure-Python harness tests (`test_check_dll_abi.py`, `test_vram_tracker.py`, `test_delegate_headers.py`) run on `ubuntu-22.04`, `windows-latest`, and `macos-14`. The build matrix prepares 6 targets (HDK build & ABI audit run when `HOUDINI_ROOT` is configured on the runner):

| Matrix Target | OS Runner | Houdini / USD | Backends | DLSS Support |
| --- | --- | --- | --- | --- |
| Windows H21 (OptiX) | `windows-latest` | `21.0` / `25.05` | OptiX | Optional (`WITH_CYCLES_DLSS`) |
| Windows H22 (OptiX) | `windows-latest` | `22.0` / `26.05` | OptiX | Optional (`WITH_CYCLES_DLSS`) |
| Linux H21 (OptiX + HIP) | `ubuntu-22.04` | `21.0` / `25.05` | OptiX + HIP | Optional (`WITH_CYCLES_DLSS`) |
| Linux H22 (OptiX + HIP) | `ubuntu-22.04` | `22.0` / `26.05` | OptiX + HIP | Optional (`WITH_CYCLES_DLSS`) |
| macOS H21 (Metal) | `macos-14` | `21.0` / `25.05` | Metal | No |
| macOS H22 (Metal) | `macos-14` | `22.0` / `26.05` | Metal | No |

### Optional Source-Only DLSS

`-DWITH_CYCLES_DLSS` defaults to **`OFF`**. It can be enabled via manual `workflow_dispatch` input `with_cycles_dlss: true` on CUDA/OptiX-capable Windows and Linux targets (source-only opt-in; no proprietary DLSS binaries are redistributed in the package).
