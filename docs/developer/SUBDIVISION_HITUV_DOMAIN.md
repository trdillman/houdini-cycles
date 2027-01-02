# Subdivision FaceValue hit coordinates

`FaceValue` / `ray:hituv` must describe the intersected diced primitive. A coarse
face chart, Ptex coordinates and authored-triangle barycentrics are different
signals. The original `cycles-face-values.patch` substituted those signals on
subdivision meshes. `cycles-subd-hituv-domain.patch` corrects that substitution.
Non-subdivision polygon coordinates and Ptex coordinates are unchanged.

The correction runs in `EdgeDice::set_triangle`, after subdivision attribute
interpolation. It uses the actual `SubPatch`, edge segment counts and generated
triangle coordinates. Two accelerator triangles belonging to a regular dicing
grid cell share the cell's quad coordinates. UV resets at the next cell and is
continuous across the quad's internal diagonal. Unequal-edge crack stitches and
triangular subpatches retain the actual generated triangle's barycentric domain.
No fourth vertex is invented for an unmatched stitch triangle. Reversed Hydra
corners restore the authored orientation by swapping the local axes.

Independent native reference
----------------------------

Houdini 21.0.440 Karma CPU was run with Catmull-Clark subdivision,
`interpolateBoundary=edgeAndCorner`, fixed dicing minimum/maximum depths 0, 1 and
2, one pixel sample, seed 17 and a 96 by 96 orthographic image. Every condition
has paired emissive `ray:hitP` and `ray:hituv` images. Position is encoded as
`(P + 1) / 2`; measurements use actual hit positions, not assumed pixel centers.
The eighteen native renders cover a square, triangle and pentagon.

For the square, depth 0 returns its whole quad domain. Depth 1 returns
`fract(2 * st)` and depth 2 returns `fract(4 * st)`, where `st` is obtained from
the independent hit-position image. Witness errors are below 0.002, including
half-float EXR quantization. These depth changes reject the old global chart.
Native triangle coordinates reject authored-triangle barycentrics, and both
triangle and pentagon coordinates change when actual dicing depth changes.

Reproduce the independent reference with Houdini's `hython`:

```powershell
hython tests/e2e_husk/subdivision_hituv_reference.py `
  --out-dir H:/Codex/hc-parity-builds/deep/karma-subd-domain `
  --husk "C:/Program Files/Side Effects Software/Houdini 21.0.440/bin/husk.exe" `
  --oiiotool "C:/Program Files/Side Effects Software/Houdini 21.0.440/bin/hoiiotool.exe"
```

The script records native commands, exits, image/scene/log hashes, actual
witnesses and nine checks in `native_domain_receipt.json`. `--analyze-existing`
requires successful recorded native jobs and existing images; it never reports
generated scenes as a render pass. All temporary files stay below `--out-dir`.

`subd_face_value_tests` executes the production coordinate helper and Cycles'
production ray-triangle intersection. It covers both halves of a quad, internal
diagonal continuity, adaptive stitch triangles, an unmatched fourth corner,
split patch offsets, reversed winding and independent native Karma witnesses.
The native `dice.cpp` owner also passes an MSVC CPU syntax check against the
immutable 36-layer engine snapshot.

`subd_mesh_domain_tests` additionally links the complete matching engine and
calls `Mesh::tessellate`: production OpenSubdiv evaluation, DiagSplit, attribute
interpolation and EdgeDice all execute. Actual rays test the stored corner
attribute against native triangle barycentrics or geometric quad-cell bounds,
including authored winding reversal. The executed layer-38 contract produced
30, 70 and 200 square triangles at three dicing rates; triangle and pentagon
meshes refined from 24 to 204 and 40 to 340 triangles. Every tested n-gon
witness changed local coordinates when its actual dicing changed.

Semantic and qualification limits
---------------------------------

Karma and Cycles use different adaptive tessellators. Their grid sizes, patch
splits, transition topology and triangle diagonals can differ for the same
camera. Consequently, local hit coordinates can differ numerically even when
both describe their actual intersected primitives correctly. In particular,
Karma's triangle and pentagon results cannot be recovered by simply taking the
fractional part of a fixed authored-face chart. Copying the old chart or fitting
an analytic polygon parameterization would conceal this difference.

This correction establishes Cycles' real local primitive domains and removes a
proven incorrect substitution. It does not establish pixel-identical Karma
subdivision images, identical adaptive dicing, native Karma XPU behavior or a
packaged Cycles render result. The full `EdgeDice`/Mesh CPU runtime contract
passes against captured coherent layer-38 libraries; packaged image comparison
remains a separate gate. Headers from this layer must not be linked against
older scene-library ABIs.

The packaged semantic comparison is executable with matching renderer and
the preserved actual Karma receipt:

```powershell
hython tests/e2e_husk/gate_subdivision_hituv.py --package-dir <package-config-dir> `
  --renderer-library <actual-cycles_hydra.dll> `
  --native-reference-receipt <native_domain_receipt.json> --out-dir <candidate-output>
```

It validates hashes of all eighteen native reference scenes/images/logs, then
renders paired hit position and hit UV for the same three authored meshes in
Cycles. Actual interior witnesses must lie in local primitive domains; square
and triangle coordinates must reject the old coarse-chart substitutions.
Cross-renderer UV differences are recorded as observations with no fabricated
pixel-equivalence threshold. The linked Mesh contract separately proves dicing
rate causality. The packaged receipt is `gate_subdivision_hituv.json`; source
generation and CPU unit contracts do not substitute for its six real renders.

The producer retains all eighteen independent native scenes/images/logs below
`native_reference`. `tools/package/subdivision_hituv_qualification.py` reopens
those bytes, directly decodes every EXR and recomputes the nine native reference
expectations. It also independently checks the six actual candidate images,
their exact queries, actual mapped plugin/CPU/SVM markers, local-domain bounds,
coarse-chart rejection and spatial variation. The candidate has nine semantic
checks; its reported booleans and witness arrays are insufficient by themselves.

SideFX describes `ray:hituv` as surface parametric coordinates and fixed dicing
depths as rows/columns of `2^depth`; the exact local-domain observations above
come from actual native images:
[Karma Ray Import](https://www.sidefx.com/docs/houdini/nodes/vop/kma_rayimport.html),
[Render Settings](https://www.sidefx.com/docs/houdini/nodes/lop/rendersettings.html).
