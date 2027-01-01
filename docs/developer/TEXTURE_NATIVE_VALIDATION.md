# Native RAT and Ptex validation

RAT files are decoded through Houdini IMG into an immutable EXR cache before
Cycles' image handles and UDIM tile lists are created. The key includes the
source path, size and timestamp. A UDIM set has one combined key and preserves
its tile numbers. Decoding failures throw; live `op:` paths retain their existing
deferred COP loader. Houdini's `swrap` option is exposed separately because the
EXR pixel copy does not retain RAT texture options.

`tools/build/bootstrap_ptex_headers.py` stages official WDAS Ptex 2.4.3 headers
at commit `4aa2c35f9f25f025014fbbbf41cef669881b4172`. The installed Houdini 21.0.440
`Ptex_sidefx.dll` exports `Ptex::v2_4` symbols. The native test writes and opens
real files through that runtime, rather than assuming the filename implies
compatibility. The Houdini installation is not modified.

The engine patch ports the attributed Apache-2.0 Ptex atlas/table implementation
to official Cycles 5.3. SVM and OSL use authored per-face coordinates. Polygon
quads, triangle-mesh Ptex, subdivision sub-faces and reversed winding have
coordinate paths. Holes retain the original face numbering. The face table
retains its full size under texture limits, with an exact face count. The local
port also preserves every packed triangle texel using a 2r atlas, expands
grayscale/alpha correctly, and honors an alpha channel outside the first four.

## Executable checks

`houdini_rat_image_tests` writes an actual float RGBA RAT with values above one
and a non-half-representable float. It compares every decoded EXR sample, checks
reload invalidation and UDIM tile identity, and checks missing-file rejection.

`ptex_image_loader_tests` writes actual quad and triangle Ptex files, decodes
their atlas/table images, checks distinct per-face HDR/alpha values, neighboring
quad borders, every packed triangle source texel, declared alpha placement and
on-disk invalidation. Its optional argument retains generated `.ptx` fixtures in
that directory. Place `tests/usd_scenes/textures/ptex_adjacent_quads.usda` there
for a Hydra render witness. No authored UV map is present in that scene.

These executable image checks were run with MSVC 14.39 and Houdini 21.0.440.
They do not establish packaged rendering, live texture reload, OSL/CUDA lookup,
or image equality through husk; those require the integrated native build and
the final package's render gates.

## Remaining Ptex qualification limits

The atlas is bounded to one GPU texture and rejects files larger than that
layout. Polygon n-gons require subdivision to address their Ptex sub-faces.
The inherited border implementation replicates boundaries between a main quad
face and an n-gon sub-face, and collapsed constant faces do not interpolate
neighbor borders. GPU atlas filtering is not the native Ptex adaptive filter.
Triangle source texels are preserved, but square resampling still requires a
native triangle-reference image comparison. These limits must remain explicit
until corresponding seam/filter implementations and render witnesses pass;
the basic loader tests must not be reported as exhaustive Ptex parity.

Attribution and licenses are in `docs/licenses/hcycles-texture-attribution.txt`
and `docs/licenses/Ptex.txt`.
