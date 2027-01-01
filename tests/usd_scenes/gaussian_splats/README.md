# Static Gaussian splat witness

`static_splats.usda` exercises the Houdini 21 compatibility representation:
an ordinary USD Points prim opts in with constant boolean
`primvars:cycles:gaussian_splats`. The per-point `points`, `scales`,
`orientations` (real, x, y, z), and `opacities` arrays must have the same
length. `radiance:sphericalHarmonicsDegree` is a constant integer 0–3 and
`radiance:sphericalHarmonicsCoefficients` contains `(degree + 1)^2` RGB
coefficients per point in 3DGS order, DC first. Scales and opacity are linear.
Invalid input renders no splats and emits a warning. `motion_splats.usda` also authors time-sampled positions, scales, rotations,
opacity and degree-zero radiance, plus a separate constant `displayColor` fallback.
The translator fills Cycles motion steps for those attributes when motion blur is
active. Display colors are converted from the active scene-linear space to linear Rec.709,
then encoded as the backend's sRGB 3DGS DC coefficients; negative Rec.709
components are clipped by the Cycles color conversion. Animated higher-order coefficients
are rejected because the current Cycles kernel only evaluates their center sample.
Native USD particle-field schema import and renderer-specific relighting or depth
peeling are not implemented. Fixture parsing and object compilation do not prove
motion, color or rendered behavior.

For a causal runtime check, render this scene with the Cycles 5.3 delegate on
CPU, then override the boolean to false and render again. The enabled image
should contain two differently oriented, colored splats; the disabled image
should contain only tiny ordinary points. Record the actual delegate build
identity and both images. This fixture and a successful parse do not prove
rendered behavior.
