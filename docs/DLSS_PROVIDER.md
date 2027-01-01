# Optional DLSS CUDA provider

The optional native path is upstream Cycles DLSS Ray Reconstruction, with actual CUDA texture inputs and NGX evaluation. It is disabled by default. Fetch the pinned official header provider with:

```powershell
python tools/build/bootstrap_dlss_sdk.py --destination H:/Codex/hc-parity-builds/nvidia-dlss-sdk
```

The source is [NVIDIA/DLSS at 9981c6350dc58c0ce21f024fd65e31e851c31689](https://github.com/NVIDIA/DLSS/tree/9981c6350dc58c0ce21f024fd65e31e851c31689). Each downloaded Git blob is verified, and `provider.json` records SHA256 for every installed file. Existing providers are checked without overwriting them. No development or feature DLLs are fetched or staged by this helper.

Enable `WITH_CYCLES_DLSS`, set `CYCLES_DLSS_ROOT_DIR` to that directory, and supply `CYCLES_DLSS_APPLICATION_ID` assigned by NVIDIA for this application. The production configuration rejects an absent, zero or invalid ID. The CUDA context/stream implementation uses `NVSDK_NGX_CUDA_Init1` and `CreateFeature1`. The public SDK also supports self-issued CUSTOM project GUIDs, but its ProjectID initialization lacks this context/stream overload. It is not substituted for the multithreaded renderer API.

`dlss_capability_probe` is a build target when DLSS is enabled. It queries the installed driver provider with a supported CUSTOM project identifier and reports the actual result, GPU UUID, driver API and minimum requirements. It is deliberately excluded from automatic CTest because it touches the GPU. Run it only under the qualification lane's device grant:

```powershell
dlss_capability_probe.exe 0 H:/Codex/hc-parity-builds/dlss-probe-logs
```

The probe can also be built independently of the renderer, without an application ID:

```powershell
cmake -S tools/dlss_probe -B H:/Codex/hc-parity-builds/dlss-probe -G Ninja -DCYCLES_DLSS_ROOT_DIR=H:/Codex/hc-parity-builds/nvidia-dlss-sdk
cmake --build H:/Codex/hc-parity-builds/dlss-probe --parallel 2
```

The log directory must already exist. Exit 0 means feature discovery reported support; 2 means NGX did not report support; 3 means CUDA initialization or identity failed. Discovery is not a rendered-image qualification.

## Current validation and release constraints

The pinned SDK compiles the actual Cycles `denoiser_dlss.cpp` object and the native probe with MSVC 14.39. The object-only fixture supplies ID zero solely to compile declarations; that object is not a configured renderer or runtime result. No capability probe or DLSS render has been executed in this lane.

The [official RTX SDK license](https://github.com/NVIDIA/DLSS/blob/9981c6350dc58c0ce21f024fd65e31e851c31689/LICENSE.txt) governs this proprietary provider. Distribution requirements cover application integration, protective downstream terms, notices and NVIDIA attribution/marks; internal developer tools have different distribution treatment. This project has not established permission to ship development feature DLLs and does not stage them. Public redistribution and required attribution remain release-review items; source build success does not satisfy them.

The public NGX API provides an opaque feature handle and a reset input. It exposes no history export/import operation. A faithful checkpoint therefore needs complete deterministic input replay with exact provider/model/driver/device identity. Resetting NGX at resume is not equivalent. DLSS checkpoint replay remains unimplemented, and the checkpoint path rejects it visibly.
