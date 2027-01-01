# Production gallery

Seven deterministic **3840 × 2160** workloads implement roadmap Phase 4. The older
720p smoke-gallery timings in `../BENCHMARKS.md` describe different workloads.
This suite has no scale-down option. Assets, manifests, EXRs, PNGs and raw receipts
are generated outside the repository; the scripts are the reproducible deliverable.

| Scene | Actual authored workload | Samples |
| --- | --- | ---: |
| Forest | 2,000,000 shared-prototype tree instances across two instancers; 262,144 terrain quads | 256 |
| Hair | 1,050,000 round strands, eight points each, seven chunks; Karma hair material | 256 |
| Fire/smoke | 256 × 384 × 256 dense source domain converted to real sparse OpenVDB density, temperature and flame grids | 256 |
| Material studio | 49 MaterialX standard_surface/OpenPBR swatches, roughness/metalness/haze/retroreflectivity and emission | 256 |
| Glass/caustics | 144 glass objects with IOR/roughness variation, focused source, reflective and refractive caustics enabled | 1024 |
| Concert hall | 240,000 shared seats, 48 native area lights, indirect-lighting interior | 512 |
| Live Copernicus | 60,000 textured panels; actual 4096² Copernicus checker graph saved in a HIP; `op:` binding, no exported texture substitution | 256 |

Seed: `20261231`. Adaptive sampling and denoising are disabled so the sample
budgets remain fixed across candidates. The VDB fields are an **analytic plume
rendering workload, not a pyro simulation**. Native beauty, fire emission,
caustic effects, live texture invalidation and owner visual acceptance require
runtime checks on the final package; authoring checks cannot establish them.

From the repository root, using the target Houdini's `hython`:

```powershell
& "$env:HFS/bin/hython.exe" gallery/production/build_scenes.py --output F:/gallery-assets
& "$env:HFS/bin/hython.exe" gallery/production/verify_scenes.py F:/gallery-assets --receipt F:/gallery-evidence/native-generation.json
```

Generation refuses to overwrite an existing scene. Use a new output directory for
a new generator revision. Each scene records exact counts, dimensions, samples,
seed, dependencies, generator hash, native USD version and all asset hashes.
Numeric workload generation is deterministic; Houdini/OpenVDB container metadata
may change file bytes between runs, so every generated run carries its own hashes.
The native verifier independently opens the exported USD, counts actual arrays,
reads VDB grids and checks the saved Cop graph without rendering or cooking COPs.

After the parent workstation scheduler authorizes the GPU singleton, run the
native benchmark. Do not run this beside another render/build qualification:

```powershell
python gallery/production/benchmark.py --assets F:/gallery-assets --package-dir F:/final-package --hfs "$env:HFS" --output F:/gallery-evidence/render-run --device OPTIX --trials 3 --execute
```

The renderer receives the untouched 4K scene and its fixed sample count. Each trial
uses a fresh process and Houdini preference directory. The preference path includes
Houdini's required `__HVER__` expansion token; Houdini 21.0.440 otherwise ignores
the override. Timing spans process start through exit and includes scene loading,
BVH and kernel preparation, rendering and
EXR writing. Generation and PNG conversion are excluded. OS/GPU kernel caches are
retained; raw trial order and values are recorded. Three trials give absolute
median/range observations, **not** a baseline speedup or a release-budget verdict.

Receipts retain all 250ms per-PID telemetry observations, the full native log,
loaded renderer module paths and hashes, package tree SHA-256, scene hashes,
commands, wall time, backend diagnostics and output hashes. Missing telemetry,
fallback, a foreign loaded module, constant pixels or wrong image size fail the
trial. Windows uses WDDM per-process dedicated usage; Linux uses the repository's
per-PID NVML/DRM sampler. These are process GPU allocation/residency observations,
not a claim of total board VRAM. Unsupported telemetry fails explicitly.

For Metal, each trial creates a fresh `metal-telemetry-*` directory in its output
directory. The child renderer's `HC_METAL_TELEMETRY_DIR` and the external sampler
use that same directory. The declared native Metal layer publishes the owning
renderer's PID, timestamp and actual `MTLDevice.currentAllocatedSize`; this is
device allocation memory, not resident VRAM. Foreign PID, future or more than
two-second-old packets are rejected. The sampler environment is restored after
the trial, while packets remain beside receipts for inspection. Remove them only
when removing that run's evidence directory. Activation and host tests do not
establish native macOS/Metal qualification.

The live Cop scene adds `--prerender-script cop_preload.py`, loading its actual HIP
into the husk process before texture resolution. `cop_preload.json` proves the
node graph loaded; it does not prove image evaluation. The trial additionally
requires the native resolver's `materialized_houdini_op_texture` event. A parent
native live edit must change the checker colors without replacing the stage and
prove texture invalidation; a successful first render alone is insufficient.

For a **CPU-only preload probe**, set `HC_GALLERY_COP_HIP` to the generated HIP,
`HC_GALLERY_COP_PRELOAD_RECEIPT` to a new JSON path, and
`HC_GALLERY_PRELOAD_PROBE_ONLY=1`, then invoke husk with the Cop USD,
`--renderer Karma --engine cpu --prerender-script gallery/production/cop_preload.py`.
The intentional `HC_GALLERY_PRELOAD_PROBE_STOP_BEFORE_RENDER` exception ends it
before rendering or cooking a COP. This distinguishes missing `hou`/OP registry
support from renderer failure. Never use the probe environment for a benchmark.

Exported `hero.png` files use the target Houdini OCIO configuration and accompany
their scene-linear EXRs. Before publication, review every hero image, prove the
feature effects (especially glass caustics, volume emission and live Cop edits),
and attach the final candidate's ordinary native qualification receipts.

The checked-in `evidence/20261231` receipts record native authoring and the
controlled preload probe on Houdini 21.0.440. All seven full assets are available
locally at `H:/hc-gallery-final-production-20261231`. No GPU renders, timings or
showcase images are claimed by these authoring receipts. The preload process
reported a license warning and unknown task-node types, then loaded the actual
Cop graph and reached the deliberate stop exception; its exit code is expected
to be one. Native render licensing and image evaluation still require the final
package run.
