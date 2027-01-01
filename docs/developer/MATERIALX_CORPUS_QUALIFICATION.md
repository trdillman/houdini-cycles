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

Native authoring uses the SDK's registered `.mtlx` file format and writes the
same frozen USD scene for Karma CPU and Cycles. Source images, stock sphere mesh,
environment, official libraries, SDK libraries, source documents, generated
graphs, scenes, native executables, renderer and kernels are hash-bound. Explicit
standard/custom MaterialX search paths avoid a compiled-in, nonexistent SDK build
path. Original material/surface renderables retain their actual graph. Numeric
and color/vector outputs use an unlit display adapter. Matrix outputs evaluate
the original matrix against basis vectors in spatial panels (4x4 W is displayed
on the upper hemisphere, XYZ below). Displacement outputs attach to a real
surface material as displacement. These adapters are recorded per renderable;
they never replace the original computation with a constant.

`materialx_corpus_runtime.json` requires all native-discovered IDs across the
exact Cartesian backend matrix. Every run must pass native renderer/shading
attestation, finite image checks, actual MaterialX translation without rejection
or fallback, exact authored node/NodeDef identity diagnostics and comparison
against Karma's rendering of that same USD. The relative RMS limit defaults to
0.15 and cannot be loosened beyond that value. It is an initial acceptance limit,
not evidence that an unrun case agrees. Valid black arithmetic results are
allowed; a generic nonblack image is not accepted as corpus proof.

The separate controls require a real procedural frequency edit to change pixels
and an unknown NodeDef to be explicitly rejected. Shader diagnostics require the
native `HDCYCLES_MATERIAL_NODE` implementation, in addition to successful full
graph translation. Missing attestation fails.

Authoring status is separate from rendering. Native SDK import errors, unsupported
types, absent dependencies and rejected shader nodes retain the failing case ID;
they prevent a whole-corpus pass. A successful inventory, a partial authoring run,
or the focused four-material gate cannot qualify this corpus. GPU dispatch and
runtime acceptance remain the qualification owner's responsibility.
