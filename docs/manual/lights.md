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

The **Cycles Light Mixer** Python Panel discovers lights on the active stage
and provides intensity, exposure, color, group, mute and solo controls. Confirm
the panel is observing the intended stage. Solo/mute is useful for diagnosing
which light contributes to a [light-group AOV](aovs.md).

For procedural light shading, `cycles:light:material` references a compiled USD
Material. Use a supported shader graph and compare its emitted pattern with the
untextured light. Light intensity and the material's emission both affect the
result.

Source: [light controls](../../houdini/python3.11libs/cycles_houdini/light_settings_bridge.py),
[light implementation](../../src/hdCycles/light.cpp),
[receiver settings](../../src/hdCycles/geometry.inl),
[Light Mixer](../../houdini/python3.11libs/cycles_houdini/light_mixer.py).
