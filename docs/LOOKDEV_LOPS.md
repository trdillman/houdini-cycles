# Solaris look development

The Solaris TAB menu's **Cycles** submenu includes six package-delivered LOPs.
Connect an existing stage to input 0, then edit the node's parameters.

| Node | Authored behavior |
| --- | --- |
| Cycles Sun & Sky | Native Nishita sky, sun direction and angular size, air/dust/ozone, plus optional height-dependent participating scattering. |
| Cycles World | Background color, strength, latlong environment texture, rotation about stage up, and homogeneous world scattering. |
| Cycles Cryptomatte | Object/material/asset RenderVars with one to eight layers; optionally appends them to a RenderProduct. |
| Cycles Water | Sea/Pool/River presets, depth color, volume or deep surface, scattering, animated ripples, and foam driven by a named geometry primvar. |
| Cycles Brushed Metal | Native metallic closure, anisotropy, linear or radial brush lines, angle, scale and strength. Requires a usable UV map. |
| Cycles Camera Glass | Camera-parented pane with procedural rain, frost and dirt; ray portals bend primary rays while retaining their camera-ray identity. |

Sun & Sky and World author DomeLights. Use one environment per stage; the current
delegate selects one background shader when multiple domes are present. A World
texture is multiplied by its background color. Set that color to white for an
untinted HDRI. Clearing the texture returns to the selected constant color.
All lookdev environments are visible to camera rays by default.

Height fog belongs to the environment shader's Volume output. It creates no
opaque cube. Its density is constant below Base Height and decreases exponentially
above it; Density and Falloff are expressed per stage unit. Both Y-up and Z-up
stages are supported. Zero density or disabling Height Scattering removes the
volume closure on recook. Homogeneous World scattering fills the world, so finite
objects and lights are the useful witnesses for its effect.

Water and Brushed Metal create an inspectable native Cycles USD shader network at
Material Path. **Assign To** accepts Houdini's primitive pattern syntax; leave it
empty to create only the material. Water's preset menu preserves controls the
artist has edited. **Reset to Preset** explicitly restores every preset value.
Volume water needs a closed mesh or a surface with a bottom and sides; Deep is an
opaque approximation of endless water and intentionally hides submerged objects.
Foam requires the named float primvar, such as Ocean Evaluate's `cusp`.

Camera Glass requires a perspective or orthographic camera input. It follows the
camera's focal length, aperture, aperture offsets and their time samples. A pane
requested before near clipping moves just beyond the near plane. The Size controls
are relative to frame width, and Seed changes the procedural arrangement. Setting
Rain, Frost and Dirt all to zero omits the pane. Panoramic coverage is not supported
and produces a warning. The pane's visibility flags exclude secondary and shadow
rays; its native material uses ray portals rather than a glass refraction closure.

Cycles Render Settings includes **Material Override**. Leave it empty to restore
the original materials, enter `clay` for gray diffuse surfaces, or enter an
absolute USD material prim path for a whole-material replacement. Clay retains
the source volume and displacement branches. Lights, world materials and
volume-only materials are exempt. Camera Glass hides its pane while an override
is active and restores its authored ray visibility after the override is cleared.
The native image gate is `tests/e2e_husk/material_override_runtime.py`; its receipt
distinguishes actual rendered comparisons from headless HDA authoring checks.

The same packaged assets can be created from Python:

```python
from cycles_houdini.solaris_primary_ux import create_cycles_lookdev_lop
result = create_cycles_lookdev_lop("sunsky", input_node=hou.node("/stage/my_scene"),
                                  elevation=15, fog_enabled=True)
```

Rebuild source HDAs with Houdini's `hython tools/package/build_lookdev_hdas.py`.
Run the real create/cook/edit/save/reopen check with
`hython tests/harness/check_lookdev_hdas.py --output-dir receipts/lookdev-hdas`.
Image qualification uses `tests/e2e_husk/lookdev_runtime.py` against the staged
native renderer package. Headless cook receipts establish authored USD and state
persistence; visible controls, interaction and rendered effects have separate
acceptance checks.

The Water, Brushed Metal and Camera Glass authoring graphs and parameter semantics
are adapted from [Devanshu Tak's hcycles](https://github.com/devanshutak25/hcycles/tree/a477e9a251aa412001c5206e31d7e592af8c750f)
under Apache License 2.0. Attribution and the pinned source paths are retained in
their Python modules.
