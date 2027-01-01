# AOVs, LPEs and Cryptomatte

[Manual](index.md) · [Lights](lights.md) · [Deep output](advanced.md#deep-exr)

Create USD RenderVars, attach them to a RenderProduct's `orderedVars`, then attach
that product to the selected RenderSettings. The USD Render ROP must render
those products. A RenderVar that is merely present in the stage is not requested
output. The Cycles render setup helper creates this graph for its AOV selections.

| Raw source name | USD data type | Use |
| --- | --- | --- |
| `color` | `color3f` | Beauty |
| `alpha`, `depth`, `sample_count` | `float` | Coverage, depth and sample count |
| `normal` | `normal3f` | Shading normal |
| `position` | `point3f` | Position |
| `motion` | `float4` | Motion vectors |
| `diffuse_color`, `glossy_color` | `color3f` | Material light-path colors |
| `diffuse_direct`, `diffuse_indirect`, `glossy_direct`, `glossy_indirect` | `color3f` | Separated lighting |
| `volume_direct`, `volume_indirect`, `emission` | `color3f` | Volume lighting and emission |
| `cryptomatte_object`, `cryptomatte_material`, `cryptomatte_asset` | `float4` | Cryptomatte base layers |

Set `sourceType="raw"` for these named passes. Additional supported names are
listed in the [authoring helper](../../houdini/python3.11libs/cycles_houdini/artist_tools.py).
Avoid using `object_id` as a replacement for Cryptomatte: the artist helper
explicitly blocks that output because its existing runtime probe failed.

For light-path expressions, author a RenderVar with a supported Karma-style
`lpe:` source expression, such as `lpe:C<RD>.*` for diffuse radiance,
`lpe:C<RS>.*` for specular radiance or `lpe:C.*<L.'key'>` for the key group.
Assign the light's group consistently, and test the expression by muting that
light. Merely writing an extra EXR channel does not establish correct isolation.

## Select a named light group

Set **Light Group** in a light LOP's installed **Cycles** controls to `key`, then
create a standard **Render Var LOP** with **Source Type = Raw**, **Source Name =
`lightgroup:key`**, and **Data Type = `color3f`**. Add that RenderVar's prim path
to the Render Product's **Ordered Render Vars**. The group name after the colon
must match the light tag, including its case. An empty `lightgroup:` is rejected.
The native prefix also accepts `LIGHTGROUP:`, but use one spelling consistently.
An existing `karma:light:lpetag` (or `inputs:karma:light:lpetag`) takes precedence
over the Cycles group alias; confirm the composed tag when working with imports.

The lighting example on the [lights page](lights.md#geometry-emitters-and-dome-lobe-weights)
requests `/Render/Vars/Key` alongside beauty. To add it to the quickstart stage:

```python
from pxr import Sdf, Usd, UsdRender
stage = Usd.Stage.Open('D:/shots/first/scene.usda')
stage.GetPrimAtPath('/World/Key').CreateAttribute(
    'inputs:cycles:light_group', Sdf.ValueTypeNames.Token).Set('key')
key = UsdRender.Var.Define(stage, '/Render/Vars/Key')
key.CreateSourceTypeAttr('raw')
key.CreateSourceNameAttr('lightgroup:key')
key.CreateDataTypeAttr('color3f')
product = UsdRender.Product(stage.GetPrimAtPath('/Render/Products/Beauty'))
product.CreateOrderedVarsRel().SetTargets([
    Sdf.Path('/Render/Vars/Beauty'), key.GetPath()])
stage.GetRootLayer().Save()
```

The Cycles Render Setup **AOVs** folder's **Ordered Render Vars** controls which
passes are requested. Its **IPR Display AOV** menu contains predefined standard
passes; it does not create arbitrary named light-group RenderVars. Inspect the
requested group in the output EXR, and compare a muted or retagged light against
the unchanged other groups. Light-group RGB and beauty coverage/alpha have
different meanings; use the separate alpha output for coverage.

Light groups remain noisy unless requested for denoising. On a standard Render
Settings LOP, **Cycles Advanced Denoising → Denoise AOVs** accepts RenderVar or
husk AOV names when **Use Denoising** is enabled. On the dedicated Cycles Render
Settings HDA, use its **Denoising** folder. A per-RenderVar bool
`driver:parameters:aov:cycles:denoise` overrides that list. Temporal OptiX history
is beauty-only; these passes use spatial denoising. DLSS does not denoise light
groups or LPEs.

For Cryptomatte, request the object/material/asset category you need and its
additional layer such as `cryptomatte_object01` where appropriate. Keep the EXR's
float channels and Cryptomatte metadata intact; do not tone-map, quantize or
rename the ID/coverage channels. Open the EXR in a Cryptomatte-capable compositor,
pick an object and inspect edges and transparency. A colorful preview alone
does not verify the manifest or IDs.

Inspect the exact output with:

```powershell
& "$env:HFS/bin/hoiiotool.exe" D:/renders/beauty.exr --info -v --stats
```

Keep utility passes scene-linear and ungraded. Motion-vector interpretation and
depth conventions must match the compositor's tool; test a known moving object
and known distances before processing a sequence.

Source: [AOV authoring](../../houdini/python3.11libs/cycles_houdini/artist_tools.py),
[pass setup](../../src/hdCycles/session.cpp),
[output driver](../../src/hdCycles/output_driver.cpp).
