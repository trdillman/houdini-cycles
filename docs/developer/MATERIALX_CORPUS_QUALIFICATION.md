# Official MaterialX corpus qualification

This gate has a different denominator from the focused material and procedural
graph tests. Its source is ASWF MaterialX `v1.39.3`, immutable revision
`3b79bd735036dc96942836a9d076b6af3bd8fbdf`, matching the MaterialX native version
observed in Houdini 21.0.440. Other native MaterialX versions require an explicitly
reviewed source and renderable lock; platform names never select a substitute.

The independent locks are:

- `tests/fixtures/materialx/official_1_39_3_manifest.json`: all 441 files in the
  official libraries, TestSuite, Geometry, Images and Lights trees, plus LICENSE;
  111,477,359 bytes. Every source descriptor has its path, byte count and official
  Git blob SHA1. The descriptor list is sorted by path; `tree_sha256` hashes its
  UTF-8 `json.dumps(assets, sort_keys=True, separators=(",", ":"))` bytes.
- `tests/fixtures/materialx/renderables_1_39_3.json`: all 131 `.mtlx` documents and
  752 renderable elements discovered by the actual H21 native
  `MaterialX.PyMaterialXGenShader.findRenderableElements` API. A case identity is
  the complete document-relative path plus `#` plus `getNamePath()`. Repeated
  names in different documents or nodegraphs retain independent identities.
  The inventory hash covers the canonical JSON object containing the lock's
  `documents` and `renderables` lists. Utility documents and outputs not selected
  by the native API remain visible in the inventory.
- `tests/fixtures/materialx/custom_scopes_1_39_3.json`: the exact custom
  declarations belonging to each original document. Definition and implementation
  bodies use the `element_v1` digest shared with native translation diagnostics.
  A same-name NodeDef from a different document cannot satisfy this lock.

Fetch into a writable data directory, outside the source or installed SDK:

```powershell
python tools/materialx/fetch_official_corpus.py --out-dir H:/Codex/MaterialX-official-1.39.3
```

Existing files are reused only when their official Git blob hashes match. Large
transfers retain partial bytes in `.downloads`; only complete, verified bytes
become source assets. Missing files, altered bytes, extra source-tree files and
an incomplete download cannot produce a passing gate. The receipt adds an
observed SHA256 for every actual asset; the source lock never invents SHA256s for
bytes that have not been downloaded.

Run the complete renderer packet with explicit native tools and a fresh output
directory:

```powershell
python tests/e2e_husk/materialx_corpus_runtime.py --package-dir PACKAGE --out-dir OUTPUT --corpus-dir CORPUS --hython HYTHON --husk HUSK --oiiotool HOIIOTOOL --device OPTIX
```

Every packet includes CPU/SVM and CPU/OSL. GPU packets additionally include the
chosen backend/SVM, and OptiX also includes OptiX/OSL. `--device CPU` is a CPU
packet, never an entire GPU qualification. The OptiX matrix has 3,008 Cycles cases
and 752 Karma CPU references, plus separate rendered causality/rejection controls.
Commands run through the owned-tree, bounded `runtime_command` helper. There is
no filter, subset, skip or generate-only path to a passing corpus receipt.

Native authoring discovers the whole inventory, then starts a fresh SDK process
for each document. Its plugin search path contains only that document's exported
custom library; the pinned standard library has a separate explicit path. This
prevents global Sdr/HdMtlx caches from selecting a same-name definition from a
different document. The authoring deadline is derived from 131 bounded document
processes, rather than one fixed short timeout for the complete corpus.

Authoring uses the SDK's registered `.mtlx` file format and native typed USD
authoring where that importer omits a source port or cannot represent a typed
literal. The conversion mode and repairs are recorded. Both delegates receive
the same frozen USD scene, with the explicitly guarded material-valued reference
lowering described below. Source images, stock sphere mesh,
environment, official libraries, SDK libraries, source documents, generated
graphs, scenes, native executables, renderer and kernels are hash-bound. Explicit
standard/custom MaterialX search paths avoid a compiled-in, nonexistent SDK build
path. Original material/surface renderables retain their actual graph. Numeric
and color/vector outputs use an unlit display adapter. Matrix outputs evaluate
the original matrix against basis vectors in spatial panels (4x4 W is displayed
on the upper hemisphere, XYZ below). Color4/vector4 adapters likewise expose W
through a real index-3 extraction on the upper hemisphere. Displacement outputs attach to a real
surface material as displacement. These adapters are recorded per renderable;
they never replace the original computation with a constant.

The source contract checks original logical node paths, NodeDefs, dependency
edges, output selections and typed operands against the reachable USD network.
Graph interfaces in document and NodeGraph scopes are resolved before
conversion and retain their actual bindings; resolving an
interface precedes implicit native-node traversal so named multi-output
selections survive. `materialx_interface_author_contract.py` verifies both
selected outputs and a document-level color input, then changes the actual saved
USD connections/operand and requires source-contract rejection. Explicit geometric defaults
such as UV0 become real texcoord/geomprop computations, with their actual edges
and parameters checked. Displacement scenes receive two recorded refinement
steps, including interpolated UVs and normals. The separate adapter gate adds
per-case operand/displacement ablations; an unrelated procedural edit cannot
replace those controls.

Unit-bearing numeric literals retain their original raw values, source units,
UnitDef identities and expected canonical operands. The authorer converts to the
NodeDef's active unit, or the explicitly selected meter scene for distance inputs,
before UsdMtlx import. USD scenes declare one meter per scene unit. Nonnumeric
unit annotations follow MaterialX's explicit no-transform rule. Original active
color-space metadata on color/filename operands is restored on actual USD shader
inputs and checked after reopening the scene. A native semantic regression
verifies the official radians rotation becomes approximately 90 degrees, retains
the official gamma22 declaration and rejects actual USD files with either
semantic change removed. These source checks remain separate from rendered
color, unit and image-default behavior.

The original corpus matrix literal `0.5.0` is retained verbatim. Native MaterialX
1.39.3 interprets it as `0.5`: its
[classic-stream numeric parser](https://github.com/AcademySoftwareFoundation/MaterialX/blob/3b79bd735036dc96942836a9d076b6af3bd8fbdf/source/MaterialXCore/Value.cpp)
does not require the stream to reach the end of a token. Such literals record
their raw spelling and actual native numeric values. A separate pure verifier
replays the pinned parser policy and rejects fabricated canonical values,
missing native evidence, wrong element counts and invalid exponent syntax.
The authoring receipt binds all six source/helper files before imports and
checks those hashes in every child process and after complete dispatch.

Filename guards capture the native SDK's original resolution, then check the
normalized MaterialX graph, scoped library and actual reopened USD AssetPaths.
Existing files must resolve to the exact pinned corpus bytes. An intentionally
missing original reference remains explicitly missing with its original native
canonical spelling; it cannot be replaced by a same-basename file. This source
preservation does not qualify the renderer's missing-image/default-value behavior.

`materialx_corpus_runtime.json` requires all native-discovered IDs across the
exact Cartesian backend matrix. Every run must pass native renderer/shading
attestation, finite image checks, actual MaterialX translation without rejection
or fallback, actual consumed node/edge/terminal translation diagnostics and comparison
against Karma's rendering of the bound reference USD. The relative RMS limit defaults to
0.15 and cannot be loosened beyond that value. It is an initial acceptance limit,
not evidence that an unrun case agrees. Valid black arithmetic results are
allowed; a generic nonblack image is not accepted as corpus proof.

The separate controls require a real procedural frequency edit to change pixels
and an unknown NodeDef to be explicitly rejected. Shader diagnostics require the
native `HDCYCLES_MATERIAL_NODE`, `EDGE` and `TERMINAL` implementation, in addition
to successful full graph translation. Definition source URI, raw document hash,
definition body hash and the actually selected implementation are checked.
Private expansion nodes do not substitute for original source identities.
Translation diagnostics prove translation, while the image comparisons and
causal controls provide separate runtime evidence. Missing attestation fails.

Authoring status is separate from rendering. Native SDK import errors, unsupported
types, absent dependencies and rejected shader nodes retain the failing case ID;
they prevent a whole-corpus pass. A successful inventory, a partial authoring run,
or the focused four-material gate cannot qualify this corpus. GPU dispatch and
runtime acceptance remain the qualification owner's responsibility.

H21 Karma rejects a custom material-valued Shader terminal, including the
official `ND_mymaterial`. Cycles keeps and evaluates that original custom node.
For this case, `karma_reference` records a separate scene produced through native
MaterialX `flattenSubgraphs` of the exact selected NodeGraph implementation.
The `native_material_nodegraph_v1` lowering record retains the original root and
output, complete definition/implementation descriptors and hashes, every body
node mapping, dependency and typed operand, and the actual reference scene SHA.
The strict consumer independently derives the body contract from the pinned
implementation and verifies the reopened reference USD. Interfaces are rejected
until an independent interface-lowering replay is implemented; the pinned
material-valued case has none. Alternate reference scenes cannot qualify from a
producer boolean alone.

`tests/e2e_husk/materialx_material_reference_contract.py` exercises this boundary
in two fresh SDK processes. It changes an implementation color operand, checks
both the original Cycles scope and lowered USD, and rejects a substituted default
reference. Optional explicit `--husk` and `--oiiotool` arguments add two bounded
Karma CPU renders and a required pixel difference. Its receipt labels this as a
focused regression; it does not replace the complete corpus/backend matrix.

`tests/e2e_husk/materialx_native_author_contract.py` provides a separate native
authoring regression: it verifies the actual UV0 edge, severs that composed USD
edge and requires source-contract rejection. Its receipt explicitly has
`rendered: false`; it is not a substitute for the complete renderer packet.
