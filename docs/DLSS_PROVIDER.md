# Optional DLSS CUDA provider

The optional native path is upstream Cycles DLSS Ray Reconstruction, with actual CUDA texture inputs and NGX evaluation. It is disabled by default. Fetch the pinned official header provider with:

```powershell
python tools/build/bootstrap_dlss_sdk.py --destination H:/Codex/hc-parity-builds/nvidia-dlss-sdk
```

The source is [NVIDIA/DLSS at 9981c6350dc58c0ce21f024fd65e31e851c31689](https://github.com/NVIDIA/DLSS/tree/9981c6350dc58c0ce21f024fd65e31e851c31689). Each downloaded Git blob is verified against both its Git identity and the reviewed SHA256/byte inventory in `tools/build/dlss-provider-lock.json`. Existing providers are checked offline against that source lock, including the complete file inventory; changing `provider.json` cannot redefine approved content. Existing files are never overwritten. No development or feature DLLs are fetched or staged by this helper.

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

An explicit DLSS selection preserves that requested algorithm. An unsupported build or selected device reports a normal native settings error and terminates that render; it cannot become CPU OIDN or retain a previous spatial denoiser. Changing to OIDN or disabling denoising retires only that exact settings error and its automatic cancellation after rendering stops, allowing the same healthy device to be reused. Hardware failures, checkpoint errors and independent artist cancellation stay intact. The CPU-only `dlss_selection_tests` contract checks rejection and recovery through actual Cycles CPU devices and a CPU MultiDevice. It does not exercise NGX feature discovery or DLSS image generation.

The [official RTX SDK license](https://github.com/NVIDIA/DLSS/blob/9981c6350dc58c0ce21f024fd65e31e851c31689/LICENSE.txt) governs this proprietary provider. Distribution requirements cover application integration, protective downstream terms, notices and NVIDIA attribution/marks; internal developer tools have different distribution treatment. This project has not established permission to ship development feature DLLs. The package stager fails if its runtime provider or final payload contains NGX runtime binaries, including `nvngx_dlssd.dll`; it does not silently copy or omit them. Public redistribution and required attribution remain release-review items; source build success does not satisfy them.

The public NGX API provides an opaque feature handle and a reset input. It exposes no history export/import operation. A faithful checkpoint therefore needs complete deterministic input replay with exact provider/model/driver/device identity. Resetting NGX at resume is not equivalent. DLSS checkpoint replay remains unimplemented, and the checkpoint path rejects it visibly.

## Windows developer and administrator setup

1. Use the repository's x64 VS 2022 developer shell with MSVC 14.39, CMake/Ninja and CUDA 12.9. The default Houdini 21 profile also requires the already documented Houdini and shader providers.
2. Fetch headers into a user-owned directory with the bootstrap above. This step needs no administrator elevation. Keep `provider.json` and the unmodified NVIDIA license with the local provider.
3. Use an official [NVIDIA display driver](https://www.nvidia.com/en-us/drivers/) appropriate for the installed GPU and Windows release. Driver installation is a separate administrator action. Do not copy SDK development binaries into System32 or replace driver-store files. The native probe reports actual NGX support and minimum requirements; a successful CUDA build alone does not prove RR availability.
4. For a renderer build, obtain the application's NGX application ID through NVIDIA's [DLSS developer channel](https://developer.nvidia.com/rtx/dlss). The tool does not contact NVIDIA on the user's behalf. A self-issued ProjectID is valid for the independent discovery probe but is not substituted for the required context/stream renderer initialization.
5. Configure explicitly, replacing the ID placeholder with that assigned value:

```powershell
cmake --preset win-h21-optix -DWITH_CYCLES_DLSS=ON -DCYCLES_DLSS_ROOT_DIR=H:/Codex/hc-parity-builds/nvidia-dlss-sdk -DCYCLES_DLSS_APPLICATION_ID=ASSIGNED_POSITIVE_INTEGER
cmake --build --preset win-h21-optix --parallel 2
```

The standard release configuration keeps `WITH_CYCLES_DLSS=OFF`. A developer must separately qualify any enabled build with actual device discovery, rendered inputs and image results, and complete the SDK's release requirements. The public package must not acquire SDK feature DLLs merely because a developer ran the header bootstrap.

In an enabled developer build, author `cycles:denoiser = "DLSS"` and
`cycles:use_denoising = true` on the USD RenderSettings prim. The delegate preserves
the explicit native DLSS selection. An unavailable provider or unsupported device
must produce an ordinary render error; it must not substitute CPU OIDN. The public
release HDA retains its standard denoiser choices. This authoring route and the
discovery probe do not constitute rendered DLSS qualification.
