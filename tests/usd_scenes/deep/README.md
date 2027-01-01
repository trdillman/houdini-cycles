# Native deep rendering fixtures

These scenes require the packaged renderer's deep kernel and native deep EXR writer.
They do not reconstruct deep samples from a flat image.

Render `transparent_layers.usda` and compare `deep_layers.deep.exr` with
`deep_layers.beauty.exr` using `deep_exr_verify`. Render `volume_layers.usda`
and pass `--volume` to require nonzero depth intervals as well as multiple depths
and agreement with the matching beauty image.

`distinct_products.usda` authors two independent deep products and matching beauty
products. After rendering, run:

```text
deep_exr_verify distinct_front.deep.exr distinct_front.beauty.exr --expect-full 64 64 --expect-data 0 0 64 64 --expect-aspect 1 --expect-front-z 4
deep_exr_verify distinct_far.deep.exr distinct_far.beauty.exr --expect-full 96 64 --expect-data 24 8 48 48 --expect-aspect 1.25 --expect-front-z 7
```

The cameras sit at Z=6 and Z=9; the first transparent plane lies at Z=2.
Both products therefore have the same emitted colors but different camera depths.
The second product also changes resolution, crop and pixel aspect. The verifier
checks these against the authored expectations, native deep storage, sorted depth
intervals, coverage and an independent front-to-back flatten of all four channels.
The matching flat beauty must have identical full/data windows and pixel aspect.

Parsing these scenes or passing the host writer tests does not qualify their
renderer execution. Qualification requires the actual output files from `husk`.

The serial adapter for the final qualification runner is:

```text
python tests/e2e_husk/gate_deep.py --package-dir PACKAGE_JSON_DIRECTORY --out-dir RECEIPT_DIRECTORY --husk HUSK_EXE --verifier DEEP_EXR_VERIFY_EXE
```

It writes `gate_deep.json` with nine mandatory checks. The first four verify
transparent surfaces, volume intervals and both independently framed products.
A three-frame `husk` process then preserves its delegate, changes only the far
camera at frame two and leaves rendering inputs unchanged at frame three. Native
batch diagnostics must show two completed captures in the same session; the far
camera depth must change from 7 to 8, then retain the same deep file bytes and
modification time on the unchanged frame. Every frame is compared with its beauty.

The final check saves actual native deep film checkpoints and attempts to restore
them into a scene with a different camera. Qualification requires an ordinary
nonzero `husk` exit, the visible scene-identity error, and unchanged checkpoint and
deep EXR bytes. A timeout, crash, black image or zero exit cannot pass this check.
The preparation helper uses the installed SDK's `hython`; override it with
`--hython HYTHON_EXE` when required.
CPU SVM is the default. An authorized GPU worker can explicitly add `--device OPTIX`;
the receipt distinguishes the selected device. `--renderer-library DLL` additionally
binds the receipt to the supplied renderer file hash. No host-test files substitute
for the actual `husk` outputs.
