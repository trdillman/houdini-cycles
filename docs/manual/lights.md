# Lights and linking

[Manual](index.md) · [AOVs and light groups](aovs.md)

Use standard Solaris lights: rectangular, disk, sphere, cylinder, distant and
dome lights are translated by the delegate. Start with a key light, a fill or
dome, a material and a camera. Adjust intensity/exposure on the light and keep
the same OCIO view while evaluating changes. Dome rotation changes illumination
orientation; rotating the camera is a different operation.

Add Cycles-specific controls to a standard `light`, `distantlight` or `domelight`
LOP in the Houdini Python shell:

```python
from cycles_houdini.light_settings_bridge import install_cycles_light_controls
install_cycles_light_controls(hou.node('/stage/light1'))
```

The controls author `inputs:cycles:light_group`, `inputs:cycles:light_set` and
`inputs:visibleInPrimaryRay`. Light Set is constrained to `0..63`; zero is the
default all-lights selection. The **Visible to Camera** control affects direct
camera visibility, independently of illumination.

For a simple isolation recipe, put a light in set `1`, then author integer
`primvars:cycles_receiver_light_set=1` on the receiver with the geometry settings
tools. Give another receiver a different set and compare both under that light.
Keep default memberships on other lights in mind: an unlinked dome can still
illuminate both objects.

Advanced light membership uses `cycles:light:light_set_membership` and
`cycles:light:shadow_set_membership` (with `inputs:` aliases) as bit masks.
Object selections use `cycles:object:receiver_light_set` and
`cycles:object:blocker_shadow_set`. A set index and its membership mask are
different values; use the simple set controls unless you need multiple set
memberships. Test shadow linking independently with a visible receiver and
occluder before applying it to a large hierarchy.

Open **Cycles Light Mixer** from the Cycles shelf/menu or select its Python
Panel interface. **Refresh Stage** reads the displayed Solaris LOP. Each row
offers **Intensity**, **Exposure**, **Tint RGB**, **M** (mute) and **S** (solo).
Tint is linear RGB and accepts values above one. Exposure is measured in stops;
it stays separate from intensity, so applying twice does not double it.

With **Live** enabled, changing a row immediately cooks the mixer edit LOP.
Disable **Live** to prepare several changes, then press **Apply to Stage**.
Select a group above the table, enter **Group Exposure** and **Group Tint**,
then press **Apply Group** to set those values on every member. **Mute Group**
and **Solo Group** toggle the selected members together. Solo suppresses lights
outside the solo selection; muting a soloed light still suppresses it. Use this
to inspect a [light-group AOV](aovs.md).

The first apply creates a downstream **cycles_light_mixer_edits** Python LOP
and displays it. Further applies reuse that LOP, including when the displayed
LOP is farther downstream. The original light LOPs remain editable upstream.
The edit LOP owns the authored intensity, exposure, color and light-group
opinions; bypass or delete it to return to upstream lighting. Its saved base
intensity lets Refresh retain a muted light's value instead of replacing it
with zero. The edit layer and controls persist in the HIP file. Confirm the
panel's **Applied …** status names the intended edit LOP and the Scene Viewer
is rendering that branch. A pinned viewer on another branch will not show it.

For a quick check, start Cycles IPR on a scene with separate key/fill groups.
Raise the key exposure by one stop, tint it blue, mute it, then undo the mute
and solo the fill. Check the actual viewport after each edit and reopen the
saved HIP. Packaged viewport qualification of this workflow is pending the
candidate's live artist gate; author/cook tests alone do not establish it.

## Geometry emitters and dome lobe weights

On standard Solaris lights, **Diffuse** and **Specular** author the USD LightAPI
`inputs:diffuse` and `inputs:specular` float inputs. The same controls apply to
dome illumination and actual mesh emitters. They are nonnegative contribution
weights: `0` removes that lobe's lighting, `0.25` gives a quarter contribution,
`1` is unchanged, and `2` doubles it. They affect direct light sampling and
subsequent diffuse/glossy BSDF rays that hit the emitter or world. The other lobe's weight is
independent. Dome camera/background visibility remains a separate control.

For a mesh emitter, apply both **LightAPI** and **MeshLightAPI** to the geometry,
then set its light intensity, color, normalization and material synchronization
mode. An emission material alone does not apply the mesh-light controls.
Use `noMaterialResponse` for light color/intensity alone or
`materialGlowTintsLight` when the bound material supplies its glow. Keep the
material and light values deliberate when comparing a bound emitter.

The [example generator](examples/create_shader_examples.py) supplies a mesh
emitter, a dome and a tagged key light with a requested light-group output:

```powershell
& "$env:HFS/bin/hython.exe" docs/manual/examples/create_shader_examples.py --kind lighting --output D:/shots/lighting.usda
```

It authors mesh diffuse/specular weights `0.25/2` and dome weights `1/0.5`.
To inspect these on an existing stage in Houdini's Python shell:

```python
from pxr import Usd, UsdLux
stage = Usd.Stage.Open('D:/shots/lighting.usda')
mesh_light = UsdLux.LightAPI(stage.GetPrimAtPath('/World/Emitter'))
mesh_light.CreateDiffuseAttr(0.25)
mesh_light.CreateSpecularAttr(2.0)
dome = UsdLux.DomeLight(stage.GetPrimAtPath('/World/Dome'))
dome.CreateDiffuseAttr(1.0)
dome.CreateSpecularAttr(0.5)
stage.GetRootLayer().Save()
```

Use a diffuse receiver and a glossy receiver separately when checking the two
weights. Keep a visible primary dome pixel in the comparison to verify that
changing a lighting lobe does not change its background color. Final candidate
CPU/GPU render qualification for the fractional-weight additions is pending.

For procedural light shading, `cycles:light:material` references a compiled USD
Material. Use a supported shader graph and compare its emitted pattern with the
untextured light. Light intensity and the material's emission both affect the
result.

Source: [light controls](../../houdini/python3.11libs/cycles_houdini/light_settings_bridge.py),
[light implementation](../../src/hdCycles/light.cpp),
[receiver settings](../../src/hdCycles/geometry.inl),
[Light Mixer](../../houdini/python3.11libs/cycles_houdini/light_mixer.py).
