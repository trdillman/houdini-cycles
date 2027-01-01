# Materials, MaterialX and textures

[Manual](index.md) · [OSL](osl.md) · [Volumes](volumes.md)

Create a Material Library LOP, build a material, and assign it to the intended
geometry prims. Use standard USD material bindings. Check the assignment on the
composed stage when inherited bindings or imported assets appear wrong.

The translator recognizes `UsdPreviewSurface`, MaterialX
`ND_standard_surface_surfaceshader`, `ND_open_pbr_surface_surfaceshader`,
`ND_gltf_pbr_surfaceshader`, supported Karma families and native Cycles nodes.
The Cycles Material Builder exposes native nodes. A node appearing in Houdini's
Tab menu alone does not establish that its shader graph is supported.

For MaterialX Standard Surface, begin with `base_color`, `metalness`,
`specular_roughness`, `specular_IOR` and `transmission`. Connect image textures to
the corresponding inputs and provide UV primvars. For normal maps, use a normal
map node before the shader's normal input, and treat normal/bump data as data
rather than display color.

OpenPBR is translated into Cycles' principled shader. Base metalness, roughness,
IOR, transmission, coat, fuzz, thin film and emission inputs have mappings.
`specular_haze`/`specular_haze_spread` map to coat weight/roughness;
`retroreflectivity` maps to sheen weight. These mappings are approximations of
the respective models, not a promise of identical lobes in every renderer.
Review the material under the shot's lighting and compare the relevant passes.

Supported hair inputs on `kma_hair` include color, melanin, melanin redness, tint,
longitudinal/radial roughness and IOR. Bind the material to actual BasisCurves;
see [geometry](volumes.md). Primvar readers such as
`ND_geompropvalue_color3` and `UsdPrimvarReader_float` read named USD primvars.
The primvar's name, type and interpolation must match the authored data.

Unsupported nodes can produce a magenta diagnostic material and a log naming
the node. Replace the unsupported operation or use a supported native graph;
changing the base color does not repair a failed shader translation.

For disk textures, use paths that resolve on the rendering machine. `<UDIM>`,
`%04d` and `.rat` paths pass through the single-file `.tx` conversion policy.
Optional automatic mipmapped caching is enabled with:

```powershell
$env:CYCLES_TX_CACHE_ENABLE = '1'
$env:CYCLES_TX_CACHE_DIR = 'D:/cache/cycles-tx'
```

Live `op:` textures require the originating Houdini/Copernicus graph in the
renderer process. A USD file containing only `op:/img/...` does not carry that
graph to a separate worker. Keep the HIP available and use a supported in-process
workflow; the [gallery preload probe](../../gallery/production/README.md)
checks graph loading, while actual image evaluation and live edits require
separate native proof. Do not silently replace a live graph with a disk texture
when live updates are required.

Source: [shader translation](../../src/mtlx_translator/src/mtlx_cycles_compiler.cpp),
[Hydra material implementation](../../src/hdCycles/material.cpp),
[texture cache](../../src/common/src/tx_cache.cpp).
