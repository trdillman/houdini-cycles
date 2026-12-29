# Deformation motion blur shutter regression — 2026-12-29

Houdini 21.0.440, Windows x64, RTX 4080 SUPER, OptiX, husk, 160×90, 16 samples.

Baseline: d420d6e8f5e2934b59afe85629f8af5d64d0f3b8 (existing review-implicit staged package).
Candidate: 2773b5e7dfb6fadb1c1623a3d30745f1445160ed. All 23 Hydra translation units rebuilt against the pinned existing Cycles engine, linked into an isolated test package. DLL SHA-256: b16b9486c6747e489cb0cb42c38854d8d3af2abdbdb66835b5074cd52f4c5b97.

| Shutter | Baseline sample times | Fixed sample times | Fixed vertex span |
|---|---|---|---:|
| 0.5 frames | -0.5, +0.5 | -0.25, +0.25 | 1.2 |
| 0.125 frames | -0.5, +0.5 | -0.0625, +0.0625 | 0.3 |
| 0.125 frames, unused camera at 1 frame | — | -0.0625, +0.0625 | 0.3 |

Both independent candidate runs passed all four cases (eight successful husk renders). Final motion diagnostics in both runs agreed with the selected camera. Closed shutter rendered sharp. Wide/narrow RMS difference in the original EXRs was 0.00000203451 before the fix and 0.12935 after in both runs. Wide/closed and narrow/closed RMS after the fix were 0.162121 and 0.0723724.

| | Wide shutter | Narrow shutter |
|---|---|---|
| Before | ![Before wide](before_wide.png) | ![Before narrow](before_narrow.png) |
| After | ![After wide](after_wide.png) | ![After narrow](after_narrow.png) |

Additional controls: [closed shutter](after_off.png), [narrow with unused camera](after_narrow_other_camera.png).

PNGs are RGB conversions of actual husk render EXRs. Reproduce using the isolated package:

```powershell
python tests/e2e_husk/gate2_causal_ablations.py --mesh-shutter-only --package-dir <package> --receipt <receipt.json>
```

Windows and Linux host CI passed for the candidate. Full release packaging and live Solaris camera changes have not been requalified.

