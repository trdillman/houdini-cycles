# Materials, Shading & Textures

Cycles for Houdini compiles USD, MaterialX, OpenPBR, glTF PBR, Karma, and VEX shader networks directly into Cycles `ccl::ShaderGraph` via `src/mtlx_translator` and `src/hdCycles/material.cpp`, alongside native `Cycles Material Builder` (`cycles::materialbuilder::1.0`) authoring.

See [MANUAL.md](MANUAL.md) for installation and Solaris setup.

---

## Supported Shader Matrix

| Family | Recognized Node IDs / Types | Target Cycles Node |
| --- | --- | --- |
| **UsdPreviewSurface** | `UsdPreviewSurface` | `principled_bsdf` |
| **MaterialX Standard Surface** | `standard_surface`, `mtlxstandard_surface`, `ND_standard_surface_surfaceshader` | `principled_bsdf` |
| **OpenPBR 1.2** | `open_pbr_surface`, `mtlxopen_pbr_surface`, `ND_open_pbr_surface_surfaceshader` | `principled_bsdf` |
| **glTF PBR** | `gltf_pbr`, `mtlxgltf_pbr`, `ND_gltf_pbr_surfaceshader` | `principled_bsdf` |
| **Karma Surface** | `kma_principled_bsdf`, `kma_standard_surface` | `principled_bsdf` |
| **Karma Hair** | `kma_hair`, `kma_hair_surface`, `kma_principled_hair`, `principled_hair_bsdf`, `ND_karma_hair*` | `principled_hair_bsdf` |
| **VEX Shaders** | `principledshader::2.0`, `classicshader`, `vex_principled` | `principled_bsdf` |
| **Volumes** | `kma_volume`, `mtlxvolume`, `principled_volume`, `ND_volume*` | `principled_volume` |
| **Textures** | `UsdUVTexture`, `kma_image`, `mtlximage`, `ND_image*`, `ND_tiledimage*` | `image_texture` |
| **Primvars / Geomprops** | `UsdPrimvarReader_*`, `ND_geompropvalue_*`, `mtlxgeompropvalue`, `kma_geompropvalue`, `geompropvalue` | `attribute` |
| **Utilities** | `ND_normalmap*`/`kma_normalmap`/`mtlxnormalmap`, `ND_bump*`/`kma_bump`, `ND_mix*`/`kma_mix`/`mtlxmix`, `ND_multiply*`/`ND_add*`/`kma_multiply`/`kma_add`, `UsdTransform2d`/`ND_place2d*` | `normal_map`, `bump`, `mix`, `math`, `mapping` |
| **Native Cycles** | `cycles_*` / `cycles:*` via `cycles::materialbuilder::1.0` | Native `ccl::ShaderNode` |

Material bindings recognize `cycles:surface`, `cycles:displacement`, and `cycles:volume` alongside standard USD outputs.

---

## Socket Mapping Highlights

### OpenPBR 1.2 → `principled_bsdf`

In addition to standard base/metal/rough/IOR/transmission/coat/normal mappings, `mtlx_cycles_compiler.cpp` maps OpenPBR 1.2 inputs including:

- **Coat:** `coat_weight` → `Coat Weight`, `coat_roughness` → `Coat Roughness`, `coat_ior` → `Coat IOR`, `coat_tint` / `coat_color` → `Coat Tint`
- **Haze (OpenPBR 1.2):** `specular_haze` → `Coat Weight`, `specular_haze_spread` → `Coat Roughness`
- **Fuzz / Sheen:** `fuzz_weight` / `sheen_weight` / `retroreflectivity` → `Sheen Weight`, `fuzz_roughness` → `Sheen Roughness`, `fuzz_color` → `Sheen Tint`
- **Thin Film:** `thin_film_weight` / `thin_film_thickness` / `iridescence` → `Thin Film Thickness`, `thin_film_ior` / `iridescence_ior` → `Thin Film IOR`
- **Emission:** `emission_color` / `emissive` → `Emission Color`, `emission_luminance` / `emission_strength` / `emission_weight` / `emissive_strength` → `Emission Strength`

Verified in Gate 2: `openpbr12_haze_emission` (PASS), `openpbr_karma_and_fallback` (PASS).

### `ND_gltf_pbr_surfaceshader`

Translates dielectric vs. metallic PBR graphs directly to `principled_bsdf` (Gate 2 `gltf_pbr_ablation`: PASS).

### Karma Hair (`kma_hair`, `kma_hair_surface`)

Maps hair shading controls to Cycles `principled_hair_bsdf`:

- `color` / `base_color` / `diffuse_color` → `Color`
- `melanin` → `Melanin`, `melanin_redness` / `redness` → `Melanin Redness`, `tint` → `Tint`
- `absorption` / `absorption_coefficient` → `Absorption Coefficient`
- `roughness` / `longitudinal_roughness` → `Roughness`, `radial_roughness` / `azimuthal_roughness` → `Radial Roughness`
- `coat` / `coat_weight` → `Coat`, `ior` → `IOR`, `offset` / `cuticle_angle` → `Offset`
- `random`, `random_color`, `random_roughness`, `model`, `parametrization`

Verified in Gate 2: `kma_hair_ablation` (PASS).

### VEX Principled / Classic Shaders

Recognizes Houdini's `principledshader::2.0`, `classicshader`, and `vex_principled` node types and maps parameters such as `diffusecolor`/`basecolor`, `rough`/`roughness`, `opac`/`opacity`, `coat`/`coatrough`, `emitcolor`/`emitint` to `principled_bsdf` (Gate 2 `vex_principled_ablation`: PASS; host CTest PASS).

---

## `geompropvalue` & Primvar Readers

`ND_geompropvalue_color3`, `ND_geompropvalue_float`, `ND_geompropvalue_integer`, `kma_geompropvalue`, and `UsdPrimvarReader_float` / `float2` / `float3` / `float4` / `int` compile directly to Cycles `Attribute` nodes:

- Input `varname` / `geomprop` / `attribute` maps to `attribute`
- Output `out` / `result` maps to `Color`; `fac` / `float` maps to `Fac`
- Works with `Cd`, `pscale`, UVs, and custom `int`/`float` primvars across meshes, curves, and nested `PointInstancer` hierarchies.

---

## Unsupported-Node Diagnostic Fallback

Unsupported shader node types never crash Houdini or `husk`. Instead, `mtlx_translator` emits a **flat magenta diagnostic shader `(1, 0, 1)`** accompanied by a structured warning log naming the unsupported node type (verified in Gate 2 `openpbr_karma_and_fallback`).

---

## Live OSL Shaders

| Backend | Status | Notes |
| --- | --- | --- |
| **CPU OSL** (`cycles:device_type=CPU`) | **Active & verified** | Out-of-process compilation via packaged `oslc.exe` + runtime `oslexec.dll`; verified in Gate 2 (`osl_live_shader`) and Gate Clean-Install (`oslc_isolated_ok=true`) |
| **OptiX GPU OSL** | **Gated (experimental)** | Disabled by default due to an OptiX `9.0` + OSL `1.14.7` JIT stall. Opt in at your own risk with `CYCLES_OPTIX_OSL=1` |

When an OSL shader is encountered on an OptiX device without `CYCLES_OPTIX_OSL=1`, `src/hdCycles/session.cpp` logs a structured warning pointing to `CYCLES_DEVICE=CPU` and the `CYCLES_OPTIX_OSL=1` opt-in.

---

## Texture Pass-Through & `.tx` Cache (`src/common/src/tx_cache.cpp`)

Enable automatic mipmapped `.tx` conversion using Houdini's `imaketx` / `maketx`:

```powershell
$env:CYCLES_TX_CACHE_ENABLE = "1"
$env:CYCLES_TX_CACHE_DIR = "D:\cache\cycles_tx"
```

### Pass-Through Tokens & Formats

Paths that should not be rewritten into single-file `.tx` conversions pass through unchanged (verified by `tests/cpp/common_tx_cache_tests.cpp`):

- **`<UDIM>`** and **`%04d`** tiled texture tokens
- **`.rat`** native Houdini texture files
- **`op:`** Copernicus / operator texture references

Standard single-file textures are hashed (FNV-1a 64-bit) into the cache directory and reused across renders (verified in Gate 2 `live_tx_cache_render_path` and Gate 1 `tx_srgb_pixel`).
