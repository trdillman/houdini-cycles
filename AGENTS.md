# Repository Guidelines

## Project Structure

- For Solaris viewport and `husk` rendering, start in `src/hdCycles/`. Shader discovery lives in `src/sdrCycles/` and material translation in `src/mtlx_translator/`.
- The classic Houdini ROP and Scene Viewer integration lives in `src/hdk_bridge/`. Check both front ends when changing shared renderer code in `src/cycles_bridge/` or texture caching in `src/common/`.
- Find Houdini digital assets in `houdini/otls/`, Python tools in `houdini/python3.11libs/cycles_houdini/`, and example screenshots in `docs/images/`.

## Build and Development

Run from the repository root in an x64 Visual Studio 2022 developer shell with MSVC 14.39. See `README.md` for shell setup.

Configure, build, and run fast C++ contract tests without the Cycles engine or Houdini SDK.

```powershell
cmake --preset win-host-tests
cmake --build --preset win-host-tests
ctest --preset win-host-tests --output-on-failure
```

For Houdini 21.0.440 with CUDA 12.9 and OptiX 9.0, build both front ends and stage the local package.

```powershell
cmake --preset win-h21-optix
cmake --build --preset win-h21-optix
python tools/package/stage_monorepo_package.py --build-dir build/win-h21-optix --out-dir dist/h21
```

## Coding Style

Follow adjacent code. In C++ tests, use two-space indentation, PascalCase helpers, and opening function braces on their own lines. In Python, use four spaces, snake_case functions, PascalCase classes, and type hints. Preserve SPDX headers.

## Testing Guidelines

Add regression cases to the relevant `tests/cpp/*_tests.cpp` suite. CI runs CTest on Windows and Linux for pull requests to `main`.

For rendering changes, use fixtures in `tests/usd_scenes/` and extend `tests/e2e_husk/` or `tests/e2e_viewport/`. After staging, run `python tests/harness/run_all_gates.py --package-dir dist/h21` on a Houdini GPU workstation. Inspect `receipts/gate_*.json` and report skipped checks separately. Host tests alone cannot verify viewport or packaged rendering behavior.

## Commits and Pull Requests

Follow the short, imperative subjects in Git history, such as `fix(m3): correct camera settings` or `docs: update build instructions`. Use a milestone scope when relevant.

Describe the affected workflow, link related issues, and list commands run and results. Include before-and-after renders or screenshots for visible changes, with the Houdini version and render backend.
