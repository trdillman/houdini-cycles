# Native MaterialX patterns

`cycles-materialx-patterns.patch` ports the genuine `mx_noise`, `mx_flake` and
`mx_hextile` nodes from Devanshu Tak's Apache-2.0 hcycles-cycles reference at
`8f2b049e38bd703d75c3b214f71c2d7c955f6026`. It applies after the 38-layer engine.
The pattern kernel retains its additional MaterialX/OSL BSD-3-Clause and mmikk
MIT attribution. See `docs/licenses/MATERIALX_PATTERNS.txt`.

An upfront inventory of the actual translator's 84 creation calls and the
Houdini builders' 29 typed creation classes found exactly these three missing
native node types. All other literal and dynamic-ternary names existed in the
actual 171-type native38 reflection. The check is executable, and fails closed
for an unrecognized dynamic creation expression:

```powershell
python tools/check_native_node_dependencies.py `
  --translator src/hdCycles/light_materialx.cpp `
  --builder src/hdCycles/houdini_shader_builder.cpp `
  --engine-src <matching-engine>/src `
  --native-reflection <actual-exporter-output.json> `
  --out <receipt.json>
```

The core port includes real node sockets, SVM byte-code payloads and dispatch,
OSL compilation, the reference integer hashes, 2D/3D Perlin/fractal/cell/Worley
noise, flake selection and normals, and MaterialX/Karma hex-coordinate modes.
The hex node propagates analytic coordinate derivatives for filtered texture
lookups. Native types are implemented in the existing shader-node translation
unit so a static archive cannot discard their registration when a frontend
creates them only by name. Existing SVM node IDs remain unchanged.

`mx_pattern_kernel_tests` executes the production SVM implementations. Its four
groups check position/octave/diminish causality, cell boundaries and Worley
distance/style/jitter, flake coverage/normals, and actual hex coordinates and
derivatives. With `HDCYCLES_TEST_OSL_RUNTIME`, the same executable also runs the
actual compiled node shaders in the provider's OSL CPU JIT. Production OSL
Geometry supplies the varying input for hex coordinates.

The CTest shader setup uses `tools/run_native_mx_pattern_contracts.py
--compile-only --engine-src <engine>/src --oslc <selected-oslc> --out-dir
<compiled-shader-dir>`, with selected provider `--dependency-dir` arguments.
It compiles all three pattern shaders and production Geometry, records source
and compiled shader hashes, and fails if a current compilation does not produce
its output. The OSL test takes that directory as its single argument. Omitting
`--compile-only` and supplying `--svm-exe` and `--osl-exe` also executes both
native contracts and requires all eleven SVM/OSL comparison metrics. Each owned
compiler or test process tree has a bounded timeout; cleanup never targets a
process by image name.

The executed CPU contracts compare 64 positions per condition. Eight noise
type/dimension cases agree between SVM and OSL within `2.4e-7`. Flake IDs match
exactly, with normals/random/presence within `1.7e-8`. Karma hex mode agrees
within `3.4e-6`; MaterialX hex mode within `7.7e-4` under the tested floating-point
compiler/JIT settings. The MaterialX hex hash uses floating-point arithmetic,
so exact bitwise cross-backend equality is not asserted.

Full CPU kernel and native shader-node syntax checks pass, and all three actual
OSL shaders compile with `oslc`. These are native execution contracts, not a
packaged Houdini image qualification. Final acceptance still requires actual
updated native reflection, the complete MaterialX translator corpus, packaged
SVM/OSL images, and the mandatory GPU build/runtime gates. No GPU runtime was
used for these CPU results.

The packaged image gate is executable as:

```powershell
python tests/e2e_husk/gate_mx_patterns.py --package-dir <staged-package-config-dir> `
  --renderer-library <actual-cycles_hydra.dll> --catalog <matching-native-catalog.json> `
  --out-dir <qualification-output>
```

It authors 16 real graphs, renders both CPU SVM and CPU OSL, and requires noise
dimension/octave/jitter changes, exact empty/full flake coverage, flake-size and
hex-seed changes. The same images are compared across backends. A separate
native Karma CPU render of an ordinary MaterialX noise graph supplies an
independent spatial distribution and numeric image witness; Cycles' direct
native graph and its MaterialX translation must both agree with that witness.
The full gate requires 32 Cycles renders, one native Karma render and 40 image
checks. Its receipt is `gate_mx_patterns.json`. Merely authoring these scenes
does not pass the gate; an explicitly selected single backend is reported as
partial.

Transferred packets are independently checked by
`tools/package/mx_pattern_qualification.py`. It reopens the retained producer,
generator, native catalog, exact case sources and hashed logs. It requires the
actual mapped plugin library and CPU/SVM/OSL dispatch markers, then decodes the
retained RGBA EXR scanlines and recomputes all forty image checks. Receipt pass
flags and old OIIO statistics cannot qualify unreadable or replaced images.
The decoder supports the fixtures' ordinary HALF/FLOAT NONE/ZIPS/ZIP storage;
other EXR storage modes fail closed. It never executes receipt-supplied paths.
