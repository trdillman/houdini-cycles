# Instances, hair and volumes

[Manual](index.md) · [Materials](materials.md) · [Cameras and motion](cameras.md)

Use USD PointInstancer prototypes for repeated geometry. Keep the prototypes
shared instead of expanding every copy to a unique mesh. Provide equal-length
`positions` and `protoIndices` arrays, valid prototype indices and matching
per-instance data. Export and reopen the stage before measuring memory; a
viewport proxy count does not establish the number of rendered instances.

For hair, author BasisCurves with valid `curveVertexCounts`, points and widths.
The point count must equal the sum of the curve counts. Width is a diameter;
check scene scale and interpolation before increasing samples to solve an
unexpectedly thick or sparse groom. The renderer supports the `kma_hair`
translation described in [materials](materials.md).

For smoke/fire:

1. Export actual OpenVDB grids from SOPs, or load a VDB asset in Solaris.
2. Make a USD Volume with OpenVDBAsset field prims. Each field needs a resolvable
   `filePath`, a `fieldName` matching a real grid, and a relationship from the Volume.
3. Bind a volume material through its volume output. Keep density/color and
   emission separate while diagnosing the result.
4. Set a useful camera, lighting and volume bounce budget. Inspect both density
   and emission contributions before grading the beauty.

The production example authors `density`, `temperature` and `flame` grids and
binds `ND_standard_volume_surfaceshader`. Its `density_attribute="density"` and
`temperature_attribute="temperature"` explicitly select the grids. Density
scales extinction; blackbody intensity enables temperature-driven emission. If
the temperature grid stores Kelvin values, avoid applying another large
temperature multiplier. Attribute names and units must match your field producer.

A grid named `flame` does not automatically prove it drives emission: inspect
the volume shader's actual connections. Velocity blur similarly requires a
supported velocity field, correct units and shutter settings; the field's
existence alone does not prove moving samples are used. Diagnose a still frame
first, then compare a moving reference with blur disabled/enabled.

The [production gallery](../../gallery/production/README.md) provides 2M tree
instances, 1.05M eight-point hair strands, and a real 256×384×256 source-domain
VDB workload. Its plume is analytically generated rendering data, not a fluid
simulation. Native authoring receipts establish the actual arrays/grids; beauty,
memory, performance and feature effects require the final-package render.

Source: [volume translation](../../src/hdCycles/volume.cpp),
[curve translation](../../src/hdCycles/curves.cpp),
[production authoring](../../gallery/production/build_scenes.py).
