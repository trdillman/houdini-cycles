# Native shader parity gate

`gate_native_shader_parity.py` runs the staged Hydra renderer through real `husk`
renders on CPU, separately with SVM and OSL. It generates 42 USD scenes, validates
every selected shader/socket against the staged native reflection catalog, and
checks 25 image comparisons plus outline and layered-material conditions.

```text
python tests/e2e_husk/gate_native_shader_parity.py --package-dir PACKAGE_DIRECTORY --renderer-library RENDERER_DLL --catalog NATIVE_CATALOG_JSON --out-dir RECEIPT_DIRECTORY
```

The matching advanced renderer and reflected catalog must be staged first. The
gate sets `CYCLES_DEVICE=CPU`, selects `CYCLES_USE_OSL` for each backend, and requires
the renderer's native-node diagnostics to report the actual shader manager backend.
It records source commit, catalog/build identity, DLL and fixture hashes, image
hashes, per-render logs, measured errors and skipped features/backends. Changes to
the DLL or catalog during the run fail qualification. It never adds `--gpu`.

Use repeated `--feature` and `--backend` arguments for a focused run. A successful
subset has receipt status `partial`, so it cannot be mistaken for full coverage.
The default is all eleven features on both backends:

| Feature | Causal and reference conditions |
| --- | --- |
| Scene Time | Frame and seconds at two authored times against constant emission references; changing time must change pixels. Seconds use `(frame - 1) / fps`. |
| Integer Math | Spatially varying integer multiply-add against an independent floor/float arithmetic graph, plus a disabled control. |
| Boolean Math | Spatially varying integer XOR against a float predicate reference, plus a disabled control. |
| Get Vector Component | A varying window-coordinate component against Separate XYZ, plus a disabled control. |
| OpenPBR | One-unit IOR=1 slab with colored interior absorption against its analytic emitted-color reference; white transmission control. |
| Layered BSDF | White furnace energy range, selective coat absorption, and a coat-volume scattering ablation. |
| Glint | Dense microfacet limit against native GGX, then sparse/dense footprint response under a rectangle light. |
| Outline | Real raycast silhouette output with primary rays enabled/disabled; center of the flat object must remain unoutlined. |
| Parallax Occlusion | Oblique view of `h(u)=u`, comparing the traced UV with the analytic intersection `(u - .1) / .9` and an unshifted control. |
| Dome Texture | Bound native dome graph against the unbound native dome; two differently colored domes sharing one material must preserve separate graph sources. |
| Dielectric priorities | Lower-priority inner glass against a transparent-inner reference; higher priority must change refraction. Four wrongly typed/negative render settings must fail explicitly. |

The comparison thresholds are acceptance conditions awaiting measured renderer
results; authoring scenes or compiling the gate does not pass them. The integer
and boolean graphs vary across pixels, so their native nodes cannot all disappear
through constant folding. References and controls are independent render cases.
Missing image statistics, absent RMS output, shader fallbacks and missing native
backend/node diagnostics fail instead of producing default successful values.

The dielectric fixture uses nonabsorbing glass. It verifies interface masking and
refraction, and does not establish priority masking of medium extinction or initial
camera-inside medium detection. Those need separate renderer fixtures and native
support. The standalone production-kernel tests remain useful additional evidence,
but do not replace this packaged-renderer gate.
