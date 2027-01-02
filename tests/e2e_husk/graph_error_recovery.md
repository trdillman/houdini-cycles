# Same-session graph error recovery

`graph_error_recovery.py` drives the staged CPU renderer through public OpenUSD
Hydra APIs. It never calls a private error-registry or recovery helper. A single
native process creates one render delegate, render index and USD imaging delegate,
then edits a single mutable USD stage. GPU tasks and presentation are disabled.

The runner is built by the native project as `graph_error_recovery_runner`; its
absolute location is written to
`generated/qualification/<configuration>/graph_error_recovery_runner.path`.
An SDK-only build is also available:

```powershell
cmake -S tests/e2e_husk/graph_recovery_build -B build/graph-recovery -G Ninja `
  -DCMAKE_BUILD_TYPE=Release -DHOUDINI_ROOT="$env:HFS"
cmake --build build/graph-recovery
python tests/e2e_husk/graph_error_recovery.py --package-dir dist/h21 `
  --output-dir receipts/graph-recovery --source-sha <candidate-sha> `
  --runner build/graph-recovery/graph_error_recovery_runner.exe
```

Use the selected platform's native executable suffix. The ordinary package
provenance gate must pass against the exact source checkout. The fixture author
uses that installation's `hython` to cook an actual Solaris connected gel filter;
it does not render during authoring. Both authoring and the native renderer use
the bounded owned-process runner and retain complete merged logs on disk.

The mandatory sequence is valid → bad material → repaired material; two bad
materials → repair one while the other remains blocked → repair both; bad
material plus bad connected light filter → repair the material while the light
remains blocked → repair the filter. Finally an actual material color edit must
change the rendered image and restoring it must restore the baseline. Each
blocked phase must report the remaining prim over five consecutive Hydra
executions. Both bad prims must appear in actual rejection diagnostics for the
paired cases.

The frontend publishes `cycles:session_generation`, a process-wide monotonic
identity assigned only after successful owned native Session construction. A
replacement adopts the newly allocated Session's generation. Borrowed sessions
report generation zero and `cycles:session_owned=false`; they cannot qualify this
test. The gate requires one unchanged positive generation and actual CPU device
type throughout all eleven phases, rather than relying on a reusable pointer.

Successful phases map actual 96×72 float32 CPU color AOVs to PFM files. Every
component must be finite and the images must be nonblack. Repaired/restored
images must have RMS difference below 0.00001 from the baseline; the color edit
must exceed 0.005. The JSON receipt retains all source, candidate, runner, scene,
log and image hashes, process outcomes, per-phase errors and measured image
differences. Missing runtime evidence is failure. Host parser tests and a
successful SDK compile do not qualify rendering or artist recovery.

The separate `native_material_errors_runtime.py` gate checks initial graph
rejections through actual `husk`. Negative cases must exit normally with a code
in 1–127 and a specific shader rejection; crashes, timeouts and failed process
cleanup do not pass. It does not substitute for the same-session gate.
