# Cycles for Houdini — Showcase Gallery & Benchmarks

- **Captured:** 2026-12-30 09:26 UTC
- **OS:** Windows-11-10.0.26200-SP0
- **Device:** NVIDIA GeForce RTX 4080 SUPER (`--gpu`)
- **Renderer:** `husk --renderer HdCyclesPlugin`
- **Resolution:** `1280x720` (8-bit sRGB PNG via `hoiiotool`, OCIO `sRGB - Display` / `Un-tone-mapped`)
- **VRAM Methodology:** Peak dedicated VRAM measured per `husk` PID tree via Windows PDH (`tests/e2e_viewport/vram_tracker.py`, 250 ms polling).

## Measured Results

| Image | Feature | Scene | Status | Elapsed (s) | Peak VRAM (MB) |
| --- | --- | --- | --- | ---: | ---: |
| [`01_multi_instancer.png`](01_multi_instancer.png) | Multi-Instancer (Shared Prototype) | `tests/usd_scenes/gate2_ablations/multi_instancer_shared_proto.usda` | PASS | 7.553 | 72.44 |
| [`02_openvdb_volume.png`](02_openvdb_volume.png) | OpenVDB Variable-Density Volume | `tests/usd_scenes/alpha_volumes/ia_alpha_vol_017_variable_density_inside_outside_witness.usda` | PASS | 9.899 | 72.44 |
| [`03_kma_hair.png`](03_kma_hair.png) | Karma Hair (Blonde) | `tests/usd_scenes/gate2_ablations/kma_hair_blonde.usda` | PASS | 6.200 | 72.44 |
| [`04_openpbr12_lookdev.png`](04_openpbr12_lookdev.png) | OpenPBR 1.2 Lookdev (Haze & Emission) | `tests/usd_scenes/gate2_ablations/openpbr12_haze_emission.usda` | PASS | 7.101 | 72.44 |
| [`05_light_material_procedural.png`](05_light_material_procedural.png) | Procedural Light Material | `tests/usd_scenes/gate2_ablations/light_material_on.usda` | PASS | 14.653 | 72.44 |
| [`06_lpe_diffuse_glossy.png`](06_lpe_diffuse_glossy.png) | LPE Diffuse & Glossy AOVs | `tests/usd_scenes/gate2_ablations/lpe_diffuse_vs_glossy.usda` | PASS | 9.219 | 9.25 |

## Reproducible Commands

Regenerate the full gallery and this report from the repository root:

```powershell
python tools/docs/render_gallery.py --package-dir dist/h21 --width 1280 --height 720 --renderer HdCyclesPlugin
```

Per-scene `husk` + `hoiiotool` invocations:

```powershell
# Multi-Instancer (Shared Prototype)
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin --gpu -r 1280 720 -s /Render/rendersettings -o C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\01_multi_instancer.exr tests/usd_scenes/gate2_ablations/multi_instancer_shared_proto.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\01_multi_instancer.exr --ociodisplay "sRGB - Display" Un-tone-mapped --clamp:min=0:max=1 -d uint8 -o gallery/01_multi_instancer.png

# OpenVDB Variable-Density Volume
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin --gpu -r 1280 720 -o C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\02_openvdb_volume.exr tests/usd_scenes/alpha_volumes/ia_alpha_vol_017_variable_density_inside_outside_witness.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\02_openvdb_volume.exr --ociodisplay "sRGB - Display" Un-tone-mapped --clamp:min=0:max=1 -d uint8 -o gallery/02_openvdb_volume.png

# Karma Hair (Blonde)
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin --gpu -r 1280 720 -s /Render/rendersettings -o C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\03_kma_hair.exr tests/usd_scenes/gate2_ablations/kma_hair_blonde.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\03_kma_hair.exr --ociodisplay "sRGB - Display" Un-tone-mapped --clamp:min=0:max=1 -d uint8 -o gallery/03_kma_hair.png

# OpenPBR 1.2 Lookdev (Haze & Emission)
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin --gpu -r 1280 720 -s /Render/rendersettings -o C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\04_openpbr12_lookdev.exr tests/usd_scenes/gate2_ablations/openpbr12_haze_emission.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\04_openpbr12_lookdev.exr --ociodisplay "sRGB - Display" Un-tone-mapped --clamp:min=0:max=1 -d uint8 -o gallery/04_openpbr12_lookdev.png

# Procedural Light Material
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin --gpu -r 1280 720 -s /Render/rendersettings -o C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\05_light_material_procedural.exr tests/usd_scenes/gate2_ablations/light_material_on.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\05_light_material_procedural.exr --ociodisplay "sRGB - Display" Un-tone-mapped --clamp:min=0:max=1 -d uint8 -o gallery/05_light_material_procedural.png

# LPE Diffuse & Glossy AOVs
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe" --renderer HdCyclesPlugin --gpu -r 1280 720 -s /Render/rendersettings -o C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\06_lpe_diffuse_glossy.exr tests/usd_scenes/gate2_ablations/lpe_diffuse_vs_glossy.usda
"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe" --colorconfig "C:\Program Files\Side Effects Software\Houdini 21.0.440\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio" C:\Users\Tyler\AppData\Local\Temp\hc_gallery_kay_pvxt\exr\06_lpe_diffuse_glossy.exr --ociodisplay "sRGB - Display" Un-tone-mapped --clamp:min=0:max=1 -d uint8 -o gallery/06_lpe_diffuse_glossy.png

```
