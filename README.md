# `houdini-cycles` — Cycles for Houdini (Dual Front-End Monorepo)

Clean-slate monorepo built on a **shared C++ `cycles_bridge` core** with two thin front-ends:

1. **Primary Workflow — Solaris / USD Hydra 2 (`src/hdCycles`, `src/sdrCycles`, `src/mtlx_translator`):**
   - Hydra 2 `HdCyclesSceneIndexPlugin` + `HdCyclesDelegate` for Solaris Viewport IPR and `husk` rendering.
   - OpenUSD `25.05` `Sdr` node discovery + on-the-fly `.osl → .oso` compilation cache (`$HOUDINI_TEMP_DIR`).
   - MaterialX / OpenPBR / Karma (`kma_*`) / `UsdPreviewSurface` → Cycles shader compiler (`mtlx_translator`).
2. **Preserved Secondary Workflow — Classic Direct HDK (`src/hdk_bridge`):**
   - Ported `/obj` + `/mat` + `/out` ROP (`cycles_houdini_rop.dll`), Scene Viewer IPR, Pyro/OpenVDB, and 23-pass EXR + Cryptomatte from `cycles_houdini_agent_ops_package_v2` (`TASK-R125-W7-W10`).

## Quick Start (Windows Houdini `21.0.440`, MSVC `14.39`, CUDA `12.9`, OptiX `9.0`)

```powershell
# 1. Fast host C++ contract tests (cycles_bridge + mtlx_translator)
cmd /c '"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" -vcvars_ver=14.39 && cmake --preset win-host-tests && cmake --build --preset win-host-tests && ctest --preset win-host-tests'

# 2. Full Houdini 21.0.440 dual front-end build (CUDA/OptiX)
cmd /c '"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" -vcvars_ver=14.39 && cmake --preset win-h21-optix && cmake --build --preset win-h21-optix'

# 3. Python UX & package manifest tests
python -m pytest tests/harness/test_solaris_primary_ux.py -v
python tests/harness/run_release_gates.py --package-json houdini/packages/cycles.json --check-manifest-only
```
