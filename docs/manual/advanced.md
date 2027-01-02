# Advanced rendering

[Manual](index.md) · [Rendering controls](rendering.md)

These workflows require the new matching engine/package. Native runtime
qualification of the integrated additions remains pending; an older package
can ignore or lack these controls. Test them on a representative shot before
depending on them for recovery or final delivery.

## Render checkpoints

Use the repository launcher with the target Houdini's `hython`. It binds the
checkpoint to composed USD, frame, selected settings and hashed file dependencies,
then writes a prepared render layer and input manifest beside the checkpoint.

```powershell
& "$env:HFS/bin/hython.exe" tools/render/checkpoint_husk.py D:/shots/scene.usd --settings /Render/Settings --checkpoint D:/renders/frame1.hccp --frame 1 --interval 60 --max-mb 8192 --time-limit 600 --output D:/renders/frame1.exr
```

Resume with the **same source, frame, settings and dependencies**, adding
`--resume`. Add `--dependency D:/shaders/include.h` for inputs that USD dependency
discovery cannot see. `--prepare-only` writes the layer/manifest without launching
a renderer. `--husk` selects an explicit native executable.

The raw accumulation checkpoint is separate from an EXR or denoised image. Do not
use an image as a resumable film buffer. A changed dependency, render layout or
incompatible engine identity must reject restore. Unresolved/live `op:` assets
cannot be treated as stable file dependencies by this launcher. Preserve all
input files, the manifest, prepared layer and matching engine/package until
recovery is no longer needed. The payload budget is MiB and also limits restore
allocation; allow sufficient space for all film passes.

Underlying settings are `cycles:checkpoint_file`, `cycles:checkpoint_identity`,
`cycles:checkpoint_resume`, `cycles:checkpoint_interval` and
`cycles:checkpoint_max_mb`. Use the launcher instead of inventing an identity.
IPR is not a durable farm checkpoint workflow.

## CPU path guiding

Guiding requires a CPU device and a build with compatible OpenPGL support.
Author bool `cycles:use_guiding=true` and integer
`cycles:guiding_training_samples=128` on the active RenderSettings. Start from
the same samples, seed and scene with guiding disabled, then compare noise and
elapsed time. A feature flag alone is not a measured speedup.

The provider recipe is `tools/build/bootstrap_openpgl.py`; it pins OpenPGL and
builds against the selected Houdini SDK's oneTBB. Do not add an arbitrary second
TBB DLL to a Houdini process. Selecting guiding on an unsupported device/build
must report an error. GPU guiding is not implied by the CPU controls.

## Gaussian splat depth peeling

On a standard Render Settings LOP with the Cycles controls installed, open
**Cycles Gaussian Splats** and enable **Gaussian Splat Depth Peeling**. On the
dedicated **Cycles Render Settings** HDA, these controls are in **Sampling**.
They author bool `cycles:integrator:use_gsplat_peeling` and float
`cycles:integrator:gsplat_peel_transmittance_min` (default `0.0001`, range `0..1`).
The cutoff stops collection when remaining transmittance becomes small; zero
disables that early cutoff. This sorts and composites unlit Gaussian splats.
It is separate from ordinary stochastic transparent-surface rendering.

The renderer checks the actual active traversal before dispatch:

| Active backend/traversal | Source support |
| --- | --- |
| CPU with Embree | Supported |
| CPU software BVH2 | Requires the matching BVH2 peeling extension |
| OptiX | Supported |
| CUDA software BVH2 | Requires the matching BVH2 peeling extension |
| HIP software BVH2 | Requires that extension and hardware ray tracing disabled |
| HIPRT, Metal, oneAPI | Rejected for depth peeling |

Every leaf of a selected multi-device configuration must support peeling.
Unsupported selections report `HDCYCLES_GSPLAT_PEEL_UNSUPPORTED`; selecting a
device name cannot enable a missing traversal. The final Windows H21 candidate's
rendered CPU/GPU qualification is pending; source support on CUDA/HIP does not
constitute qualification of another platform or package.

Author overlapping splats with complete settings/products without rendering:

```powershell
& "$env:HFS/bin/hython.exe" docs/manual/examples/create_shader_examples.py --kind peeling --output D:/shots/splats.usda
```

See [geometry and Gaussian attributes](volumes.md) for the asset data, and use
the [rendering device settings](rendering.md) to select the intended backend.

## Texture baking

The baking addition (`b7b8d45`) adds **Add Texture Bake Controls** on a standard
Render Settings LOP, or `cycles_houdini.bake_controls.install(node)` in Houdini.
It needs the matching engine BakeObject layer; source projection also requires
Embree. It is not a control in older released packages.

| RenderSettings attribute | Type and meaning |
| --- | --- |
| `cycles:bake:target` | String, exact target mesh prim path |
| `cycles:bake:uv_map` | String, UV map name; blank selects the default |
| `cycles:bake:sources` | String, space-separated exact source paths; `/` selects all; blank self-bakes |
| `cycles:bake:cage` | String, cage mesh prim path |
| `cycles:bake:instance` | Integer instance index, at least zero |
| `cycles:bake:udim` | Integer tile number, at least 1001 |
| `cycles:bake:cage_extrusion` | Nonnegative float, world units |
| `cycles:bake:max_distance` | Nonnegative float, zero means unlimited |
| `cycles:bake:normal_space` | `world`, `object`, `tangent` or `tangent_signed` |

Use a target with valid UV triangles and the desired UDIM. For a normal bake,
request a RenderVar with `sourceName="normal"`. First verify a known tilted
surface in world/object space, then validate tangent orientation and signed
convention in the consuming application. The tangent path can derive a UV
triangle basis when Mikk attributes are unavailable; do not assume an untested
tangent convention matches every downstream tool. Validate projection and cage
distance on a simple source/target pair before processing a complete asset.

## Deep EXR

Deep products require the matching engine's deep sample buffers, a final native
render and complete output buffers. The frontend recognizes product types such
as `cycles:deep`, `karma:deep`, `deepRaster` and `deep`, or the corresponding deep
storage setting. Render separate executions for separate deep products. Regular
RGBA/Z output is not equivalent to deep samples.

For an existing stage with `/Render/Settings`, author a dedicated product in
Houdini's Python shell (replace paths for your shot):

```python
from pxr import Sdf, Usd, UsdRender
stage = Usd.Stage.Open('D:/shots/scene.usda')
settings = UsdRender.Settings(stage.GetPrimAtPath('/Render/Settings'))
deep = UsdRender.Product.Define(stage, '/Render/Products/Deep')
deep.CreateProductTypeAttr('cycles:deep')
deep.CreateProductNameAttr('D:/renders/deep.exr')
deep.CreateCameraRel().SetTargets(settings.GetCameraRel().GetTargets())
deep.CreateResolutionAttr(settings.GetResolutionAttr().Get())
deep.CreateDataWindowNDCAttr(settings.GetDataWindowNDCAttr().Get())
deep.GetPrim().CreateAttribute('cycles:deep_slots', Sdf.ValueTypeNames.Int).Set(8)
deep.GetPrim().CreateAttribute('cycles:deep_z_tolerance', Sdf.ValueTypeNames.Float).Set(.001)
deep.CreateOrderedVarsRel().SetTargets(['/Render/Vars/Beauty'])
settings.CreateProductsRel().SetTargets([deep.GetPath()])
stage.GetRootLayer().Save()
```

This selects the deep product for that execution. Ensure the referenced Beauty
RenderVar exists, and use the same camera, resolution and crop as the render.
`cycles:deep_slots` is clamped to `1..64`; more slots increase film memory.
`cycles:deep_z_tolerance` must be finite and positive. Optional float
`cycles:deep_world_depth` controls the volume range (default `3`), and bool
`cycles:deep_exclude_holdouts` controls holdout exclusion (default false).
Use engine-matched samples when validating these settings.
Inspect per-pixel sample counts, depths, opacity and
holdout behavior in a deep-capable reader before delivery; a valid EXR header or
flat preview does not prove useful deep data.

## Temporal OptiX denoising

The temporal addition authors bool `cycles:denoising_temporal` (default false)
and nonnegative int `cycles:denoising_history_id` (default zero). It requires
`cycles:use_denoising=true`, an active OptiX denoiser, final rendering, integer
host frames and motion blur disabled. Change the history ID at a camera cut.

Adjacent frames in the same process, with matching size/history ID, can reuse
OptiX history. The first frame, a gap, a cut or a size change resets to spatial
denoising. Independently launched one-frame `husk` jobs do not share in-memory
history. The implementation requests real motion samples and disables auto-tiling
while using pixel size one; sequence GPU qualification is still pending.

Source: [checkpoint launcher](../../tools/render/checkpoint_husk.py),
[input identity](../../houdini/python3.11libs/cycles_houdini/checkpoint.py),
[delegate capability guards](../../src/hdCycles/render_delegate.cpp),
[session/output integration](../../src/hdCycles/session.cpp).
