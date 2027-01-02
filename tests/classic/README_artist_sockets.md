# Classic artist socket qualification

This gate exercises the public generated shader HDAs, actual Houdini parameter
evaluation, HDK material extraction, native graph compilation, and final classic
ROP output. Its current public profile is **CPU/SVM**. The classic ROP currently
has no public OSL selector; this gate does not claim a classic OSL qualification.

Generate the HDAs from the matching native catalog, build the HDK ROP with its
optional extraction diagnostic, and stage the package before running:

```powershell
python tests/classic/gate_artist_sockets.py `
  --package-dir <staged-package-config-directory> `
  --renderer-library <actual-packaged-classic-ROP-DLL> `
  --catalog <matching-native-cycles-node-catalog.json> `
  --out-dir C:/workspace/classic-artist-socket-proof
```

The renderer argument identifies the classic HDK DLL, not the Hydra DLL. Each
owned hython process checks `rop.type().sourcePath()` against this path, chooses
the ROP's explicit CPU menu entry and device ID, renders through `rop.render()`,
and checks the ROP's actual active device readback. Shader definitions must come
from the selected package and their DialogScript must match its catalog and
generator. No global HDA library is installed by the gate.

There are seventeen render cases and ten independent pixel checks:

| Artist socket | Cases | Observable effect |
| --- | --- | --- |
| RGB Curves | identity, middle channel only | Green changes; red/blue preserve identity |
| Vector Curves | identity, middle component only | Y changes; X/Z preserve identity |
| RGB Ramp | base color, middle channel only, full alpha, quarter alpha | Separate color and alpha tables reach the rendered closure |
| Image Texture tiles | one tile, two tiles | The second authored UV tile becomes its actual green input image |
| UINT trace mask | zero, hexadecimal full range, decimal full range | Global raycast hits; nonempty trace-set queries miss without members; parsed values remain exact |
| Coordinate transform | identity, translation, rotation, disabled | Row-major affine translation/rotation affect actual position shading; disabling restores object coordinates |

The coordinate node's `ob_tfm` is the coordinate object's **object-to-world**
placement, authored as a Houdini row-major matrix with translation in its last
row. Both `TextureCoordinateNode::compile(SVMCompiler&)` and
`TextureCoordinateNode::compile(OSLCompiler&)` in the native engine's
`src/scene/shader_nodes.cpp` invert this matrix. The SVM
`svm_node_tex_coord_eval` implementation in `src/kernel/svm/tex_coord.h` applies
the compiled inverse to the world-space shading position. Moving a coordinate
object therefore moves its coordinate origin; it subtracts that translation
from sampled positions. The frontend transpose preserves the authored matrix
and does not perform this sampling inversion itself.

The witness emits `C = 0.2 * P + 0.5`. The authored translation
`(0.5, -0.25, 0.75)` must change color by `(-0.1, +0.05, -0.15)`.
The authored positive 90-degree Z rotation must map color `(R,G,B)` to
`(G,1-R,B)`. The consumer checks all interior pixels with its existing `0.004`
absolute tolerance. Separate negative controls reject the opposite, forward
transform relationships. The native transform test also inspects the actual
SVM compiler's packed transform for identity, translation, rotation and their
composition. With `use_transform` disabled, the compiler selects ordinary
object coordinates and the rendered image must match the identity control.

The native trace implementation provides 31 physical membership bits and reserves
the high bit. Image hit/miss cannot prove preservation of that reserved bit, so
the UINT cases additionally require `HDCYCLES_CLASSIC_SOCKET` diagnostics emitted
**after** the actual OP_Node string is validated and parsed into the snapshot.
The gate requires both decimal `4294967295` and hexadecimal `FFFFFFFF` in that
native diagnostic. It does not claim an additional physical trace set.

Raycast direction uses a connected Combine XYZ HDA with world vector `(0,0,-1)`.
Cycles resolves an unconnected normal socket to the shading normal, so an
unlinked direction parameter alone cannot establish this hit/miss witness.

Each render retains a HIP file, Houdini's material source, evaluated ramp/
multiparm/matrix values, actual graph edges, native log, and unmodified EXR. HDA
libraries are copied once per distinct hash. Both UDIM input images are retained
and independently decoded. The strict consumer reopens the source files, HDA
bytes, logs, input texels, and all seventeen real `Combined.R/G/B/A` EXRs and
recomputes the pixel checks. Package qualification must also bind the retained
HDA hashes and classic DLL hash to the staged or ZIP payload.

The output receipt is `classic_artist_socket_receipt.json`. A default run owns
17 sequential processes, each limited to 180 seconds; an outer orchestrator
should allow at least `17 * per_process_timeout + 60` seconds. Timeouts or crashed
processes fail qualification and preserve their logs. CPU fixtures are small
(64×64 outputs); no GPU render is started. Synthetic Python consumer tests are
separate from actual package qualification.
