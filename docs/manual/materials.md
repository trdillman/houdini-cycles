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

The current Solaris MaterialX translator maps OpenPBR Surface to Cycles'
native **OpenPBR BSDF**, including the specular haze, transmission, coat, fuzz,
thin-film and emission inputs. This requires the matching native engine and
MaterialX libraries. Review the material under the shot's lighting and compare
the relevant passes; an older package's Principled approximation is different.

## Native coordinate and normal inputs

Native Cycles inputs such as **Normal**, **Tangent**, **Position** and texture
coordinates keep their connection pins. When unconnected, Cycles supplies the
appropriate geometry or texture coordinate automatically; the unused stored
fallback control is hidden. The node help lists the automatic source for each
input. Connect a compatible shader output to override it. For example, connect
**Combine XYZ** to Raycast **Direction** to cast along a constant vector such as
`(0, 0, -1)`, or connect a Bump/Normal Map result to a BSDF **Normal** input.

Texture Coordinate **Object Transform** describes an object-to-world coordinate
frame. With **Use Transform** enabled, sampling uses its inverse to express the
shading position in that frame. Translating the frame by `(1, 0, 0)` therefore
subtracts one from the sampled X coordinate. Disabling **Use Transform** restores
the shaded object's ordinary local coordinates.

## Hair and independent transmission roughness

In a Material Library LOP, use Houdini's **Karma Hair** shader (`kma_hair` or
`kma_hair_surface`) and bind it to actual BasisCurves; see [geometry](volumes.md).
Its advanced roughness controls translate to the native Chiang hair model:

| Karma Hair parameter | Behavior |
| --- | --- |
| Advanced Roughness (`roughness_advanced`) | Enable the TT/TRT scale inputs below |
| Roughness TT Scale (`roughness_ttscale`) | TT longitudinal variance scale; default `0.25` |
| Roughness TRT Scale (`roughness_trtscale`) | TRT/residual longitudinal variance scale; default `4` |
| Tint (`tint`) | RGB surface weight, independent of absorption/dye color; values above one are retained |
| Custom Hair ID / Hair ID (`customHairID`, `hairID`) | Enable and supply an integer identity for randomization |
| Random Seed (`randSeed`) | Seed for the identity/random hash |
| Melanin Randomize / Roughness Randomize (`melaninRandomize`, `roughnessRandomize`) | Make identity/seed changes observable in melanin/roughness |

Without a custom identity or nonzero seed, the curve's native random value is
retained. A constant custom ID gives fibers the same identity; connect a varying
ID when each fiber needs its own result. Keep the ID and seed fixed between
frames to avoid changing the random material pattern.

Inside **Cycles Material Builder**, the native **Principled Hair BSDF** has
**TT Roughness Scale** (`tt_roughness_scale`), **TRT Roughness Scale**
(`trt_roughness_scale`), and RGB **Weight** (`closure_weight`). Choose **Model =
Chiang** to use the scales; Huang ignores them. They are variance multipliers, not unit-range
roughness sliders: the UI's upper range is soft and the native limit is `10000`.
The native **Random** socket accepts an explicit scalar; the Karma ID/seed
controls above build the hash before that socket. **Weight** multiplies the
surface closure; **Tint** changes the absorption/dye calculation.

The native **Principled BSDF** has **Transmission Roughness**
(`transmission_roughness`). Its default `-1` follows **Roughness**. Set `0` for
smooth transmission or a positive value up to `1` for independent rough
transmission; reflection continues to use **Roughness**. Preserve `-1` when
restoring the default. Houdini Classic Shader's `refr_rough` maps to this
independent input.

Generate complete, editable USD examples from the repository root:

```powershell
& "$env:HFS/bin/hython.exe" docs/manual/examples/create_shader_examples.py --kind hair --output D:/shots/hair.usda --hair-tt-scale 2 --hair-tint 0.2 0.8 1.4 --hair-id 17 --hair-seed 7
& "$env:HFS/bin/hython.exe" docs/manual/examples/create_shader_examples.py --kind glass --output D:/shots/glass.usda --transmission-roughness -1
```

Change one parameter, save to another path, and render both with the same
lighting, samples, seed and view. The example generator only authors and reopens
USD; it does not establish candidate image qualification. These new native
controls require the matching reflected catalog and regenerated shader HDAs;
an older package can omit them.

Primvar readers such as
`ND_geompropvalue_color3` and `UsdPrimvarReader_float` read named USD primvars.
The primvar's name, type and interpolation must match the authored data.

Rejected native, MaterialX or Houdini graphs report a material error and fail
the render. Read the named node/socket in the log and repair that operation;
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

Source: [Solaris MaterialX translation](../../src/hdCycles/light_materialx.cpp),
[Hydra material implementation](../../src/hdCycles/material.cpp),
[texture cache](../../src/common/src/tx_cache.cpp).
