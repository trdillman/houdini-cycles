# Cycles for Houdini — Showcase Gallery & Benchmarks

- **Captured:** 2026-12-30 11:15 UTC
- **OS:** Windows-11-10.0.26200-SP0
- **Device:** NVIDIA GeForce RTX 4080 SUPER (`CYCLES_DEVICE=OPTIX`)
- **Renderer:** `husk --renderer HdCyclesPlugin`
- **Resolution:** `1280x720` (8-bit sRGB PNG via `hoiiotool`, OCIO `sRGB - Display` / `ACES 1.0 - SDR Video`)
- **Non-Black Guard:** Every render must pass `max(RGB) > 10` and `mean(RGB) > 0.5` (0–255 scale).
- **VRAM Methodology:** Peak dedicated VRAM measured per `husk` PID tree via Windows PDH (`tests/e2e_viewport/vram_tracker.py`, 250 ms polling).

## Measured Results

| Image | Feature | Scene | Status | Elapsed (s) | Peak VRAM (MB) | Avg RGB | Max RGB |
| --- | --- | --- | --- | ---: | ---: | --- | --- |
| [`01_multi_instancer.png`](01_multi_instancer.png) | Multi-Instancer (Shared Prototype) | `tests/usd_scenes/gate2_ablations/multi_instancer_shared_proto.usda` | PASS | 7.527 | 1695.55 | 56.9, 55.1, 53.0 | 238, 224, 229 |
| [`02_openvdb_volume.png`](02_openvdb_volume.png) | OpenVDB Variable-Density Volume | `tests/usd_scenes/alpha_volumes/ia_alpha_vol_017_variable_density_inside_outside_witness.usda` | PASS | 9.873 | 1699.55 | 131.4, 131.4, 131.4 | 235, 235, 235 |
| [`03_kma_hair.png`](03_kma_hair.png) | Karma Hair (Blonde) | `tests/usd_scenes/gate2_ablations/kma_hair_blonde.usda` | PASS | 6.959 | 1695.55 | 12.4, 12.4, 12.2 | 227, 227, 224 |
| [`04_openpbr12_lookdev.png`](04_openpbr12_lookdev.png) | OpenPBR 1.2 Lookdev (Haze & Emission) | `tests/usd_scenes/gate2_ablations/openpbr12_haze_emission.usda` | PASS | 7.206 | 1695.55 | 62.3, 59.4, 57.1 | 238, 229, 223 |
| [`05_light_material_procedural.png`](05_light_material_procedural.png) | Procedural Light Material | `tests/usd_scenes/gate2_ablations/light_material_on.usda` | PASS | 8.421 | 2205.56 | 171.5, 92.2, 168.7 | 255, 198, 245 |
| [`06_lpe_diffuse_glossy.png`](06_lpe_diffuse_glossy.png) | LPE Diffuse & Glossy AOVs | `tests/usd_scenes/gate2_ablations/lpe_diffuse_vs_glossy.usda` | PASS | 8.671 | 2047.55 | 93.9, 81.9, 83.8 | 254, 255, 255 |

## Reproducible Commands

Regenerate the full gallery and this report from the repository root:

```powershell
python tools/docs/render_gallery.py --package-dir dist/h21 --width 1280 --height 720 --renderer HdCyclesPlugin
```

Per-scene `husk` + `hoiiotool` invocations:

```powershell
# Multi-Instancer (Shared Prototype)
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin -r 1280 720 -s /Render/rendersettings -o gallery\exr\01_multi_instancer.exr tests/usd_scenes/gate2_ablations/multi_instancer_shared_proto.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" gallery\exr\01_multi_instancer.exr --ociodisplay "sRGB - Display" "ACES 1.0 - SDR Video" --clamp:min=0:max=1 -d uint8 -o gallery\01_multi_instancer.png

# OpenVDB Variable-Density Volume
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin -r 1280 720 -o gallery\exr\02_openvdb_volume.exr tests/usd_scenes/alpha_volumes/ia_alpha_vol_017_variable_density_inside_outside_witness.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" gallery\exr\02_openvdb_volume.exr --ociodisplay "sRGB - Display" "ACES 1.0 - SDR Video" --clamp:min=0:max=1 -d uint8 -o gallery\02_openvdb_volume.png

# Karma Hair (Blonde)
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin -r 1280 720 -s /Render/rendersettings -o gallery\exr\03_kma_hair.exr tests/usd_scenes/gate2_ablations/kma_hair_blonde.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" gallery\exr\03_kma_hair.exr --ociodisplay "sRGB - Display" "ACES 1.0 - SDR Video" --clamp:min=0:max=1 -d uint8 -o gallery\03_kma_hair.png

# OpenPBR 1.2 Lookdev (Haze & Emission)
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin -r 1280 720 -s /Render/rendersettings -o gallery\exr\04_openpbr12_lookdev.exr tests/usd_scenes/gate2_ablations/openpbr12_haze_emission.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" gallery\exr\04_openpbr12_lookdev.exr --ociodisplay "sRGB - Display" "ACES 1.0 - SDR Video" --clamp:min=0:max=1 -d uint8 -o gallery\04_openpbr12_lookdev.png

# Procedural Light Material
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin -r 1280 720 -s /Render/rendersettings -o gallery\exr\05_light_material_procedural.exr tests/usd_scenes/gate2_ablations/light_material_on.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" gallery\exr\05_light_material_procedural.exr --ociodisplay "sRGB - Display" "ACES 1.0 - SDR Video" --clamp:min=0:max=1 -d uint8 -o gallery\05_light_material_procedural.png

# LPE Diffuse & Glossy AOVs
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin -r 1280 720 -s /Render/rendersettings -o gallery\exr\06_lpe_diffuse_glossy.exr tests/usd_scenes/gate2_ablations/lpe_diffuse_vs_glossy.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" gallery\exr\06_lpe_diffuse_glossy.exr --ociodisplay "sRGB - Display" "ACES 1.0 - SDR Video" --clamp:min=0:max=1 -d uint8 -o gallery\06_lpe_diffuse_glossy.png

```
