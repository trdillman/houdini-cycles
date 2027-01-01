# Static Gaussian splat witness

`static_splats.usda` exercises the Houdini 21 compatibility representation:
an ordinary USD Points prim opts in with constant boolean
`primvars:cycles:gaussian_splats`. The per-point `points`, `scales`,
`orientations` (real, x, y, z), and `opacities` arrays must have the same
length. `radiance:sphericalHarmonicsDegree` is a constant integer 0–3 and
`radiance:sphericalHarmonicsCoefficients` contains `(degree + 1)^2` RGB
coefficients per point in 3DGS order, DC first. Scales and opacity are linear.
Invalid input renders no splats and emits a warning. This route currently
represents static samples only; it does not implement native USD particle-field
schema import, animated splat attributes, displayColor fallback, relighting,
or depth peeling.

For a causal runtime check, render this scene with the Cycles 5.3 delegate on
CPU, then override the boolean to false and render again. The enabled image
should contain two differently oriented, colored splats; the disabled image
should contain only tiny ordinary points. Record the actual delegate build
identity and both images. This fixture and a successful parse do not prove
rendered behavior.
