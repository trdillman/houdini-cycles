# Render settings and devices

[Manual](index.md) · [AOVs](aovs.md) · [Advanced rendering](advanced.md)

Use the Cycles controls on a standard Solaris Render Settings LOP. In a Houdini
Python shell, install the supported controls on an existing node with:

```python
from cycles_houdini.render_settings_bridge import install_cycles_render_settings_controls
install_cycles_render_settings_controls(hou.node('/stage/rendersettings1'))
```

The standard camera, resolution, products and output paths belong to USD render
settings/products and the USD Render ROP. Renderer-specific values belong to the
selected RenderSettings prim. Do not edit a different settings prim and expect
`husk -s` to use it.

| USD attribute | Purpose |
| --- | --- |
| `cycles:samples` | Maximum sample budget |
| `cycles:use_adaptive_sampling`, `cycles:adaptive_threshold`, `cycles:min_samples` | Adaptive sampling and minimum samples |
| `cycles:seed` | Sampling seed for repeatable comparisons |
| `cycles:time_limit` | Render time limit in seconds |
| `cycles:max_bounces` | Total light-path bounce limit |
| `cycles:diffuse_bounces`, `cycles:glossy_bounces`, `cycles:transmission_bounces`, `cycles:volume_bounces` | Per-path limits |
| `cycles:sample_clamp_direct`, `cycles:sample_clamp_indirect` | Firefly clamps; zero disables the clamp |
| `cycles:caustics_reflective`, `cycles:caustics_refractive` | Enable the corresponding caustic paths |
| `cycles:use_denoising`, `cycles:denoiser` | Denoising; `OPTIX` or `OIDN` subject to package/device support |
| `cycles:denoising_input_passes` | Denoising guides, such as `RGB_ALBEDO_NORMAL` |
| `cycles:denoising_start_sample` | Sample at which denoising may begin |
| `cycles:vram_limit_mb` | Texture-resolution policy for new image loads |

Start with a fixed sample count and denoising disabled when diagnosing materials
or comparing candidates. Raise transmission bounces for glass stacks and volume
bounces for multiple scattering. Aggressive indirect clamping changes energy;
compare against an unclamped reference before accepting the look.

Select a device using `cycles:device` (`cycles:device_type` is an alias) or the
process environment:

```powershell
$env:CYCLES_DEVICE = 'OPTIX:0,1+CPU'
$env:HDCYCLES_GPU_DIAGNOSTICS = '1'
```

The mask chooses indices within the backend, not Windows process IDs. Examples
include `OPTIX`, `CUDA`, `CPU`, `OPTIX:0` and `OPTIX:0,1+CPU`. The parser also
recognizes `HIP`, `HIPRT`, `METAL` and `ONEAPI`; they require an appropriate build,
OS, driver and actual hardware. `AUTO` requests automatic selection. Explicit
unavailable GPU selections must report an error instead of silently becoming a
CPU render. Use active-device diagnostics to confirm what rendered the frame.
The native `HDCYCLES_ACTIVE_RENDER backend=... shading=...` log line is emitted
at validated render dispatch. Match it to the requested backend and check the
process exit status and finite image output; a device token alone is insufficient.

`cycles:vram_limit_mb` is not a hard total-VRAM allocation ceiling. It caps texture
resolution for new image loads; geometry, BVHs, passes and engine allocations
also use memory. Hydra disables engine auto-tiling to preserve output writes.
Measure per-process GPU usage on the final workload instead of inferring it from
this setting.

## Optional source-only DLSS

The standard release build keeps `WITH_CYCLES_DLSS=OFF`. DLSS is an optional
developer source integration, not a denoiser available in the default package.
An enabled developer build requires the pinned SDK, an assigned NGX application
ID, a supported NVIDIA device/provider, and separate rendered qualification.
With denoising enabled, an unsupported `cycles:denoiser="DLSS"` selection fails; it cannot
silently become OIDN. Select OIDN/OptiX or disable denoising to recover.

DLSS checkpoint replay is unsupported and rejected. The package stager rejects
NGX runtime/feature DLLs; the header bootstrap does not grant distribution rights
or stage those binaries. See the [provider/build instructions](../DLSS_PROVIDER.md)
for the exact source options and current limits. No DLSS image qualification is
implied by the 1.0 candidate's source version.

Source: [render settings bridge](../../houdini/python3.11libs/cycles_houdini/render_settings_bridge.py),
[device grammar](../../houdini/python3.11libs/cycles_houdini/device_selection.py),
[delegate settings](../../src/hdCycles/render_delegate.cpp).
