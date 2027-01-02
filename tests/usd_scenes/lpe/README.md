LPE runtime acceptance fixtures
===============================

Run these through the staged `husk` plugin on the singleton renderer worker, recording the package and engine patch hashes. A compiler table test does not qualify image accumulation.

`visible_light_vs_emission.usda` places an emissive mesh on the left and a visible rect light on the right. Require positive CL and CO, spatially disjoint masks, CL equal to `cl_dfa`, CO equal to `co_dfa`, and `co_inverse + co_dfa = 1` per RGB channel. Disable the rect light and require CL to vanish while CO remains; disable the mesh and require the converse. Comparing just two nonzero means is insufficient.

`arbitrary_tagged_paths.usda` requires the object tag to reach `ccl::Object::lightgroup`. The `tagged` expression must illuminate the diffuse cube and `wrong_tag` must stay black. Change the cube tag from wall to absent and require the two masks to swap. Direct and indirect expressions must differ. Require unoccluded >= direct within sampling tolerance, a positive blocked-light region, and shadow equal to `1 - direct/unoccluded` without clamping (zero denominator gives zero); inverse + direct must equal one. Removing an occluder must reduce shadow coverage and preserve the incident-light estimate.

`emission_only.usda` requests CO alone from the same scene. Its image must equal the CO output of `visible_light_vs_emission.usda` and exclude the directly visible rect light. This checks hidden visible-light storage instead of relying on an explicitly requested CL pass.

`holdout_rgba.usda` makes the diffuse cube a holdout. Require positive RGB in the holdout lighting output, matching `holdout;`/`holdouts;` RGBA, and alpha matching the matte silhouette. `inverse_holdout + holdout` must equal one in all four channels. Removing the holdout flag must eliminate matte coverage; ordinary beauty must exclude holdout light.

`invalid_expression.usda` deliberately authors `C(` as the source of a RenderVar named `color`. Rendering must fail with an LPE diagnostic naming that RenderVar and expression; it must never fall back to beauty or start a successful render using old bindings. Repeat by changing the expression in an existing viewport session. Cycles marks such errors as terminal cancellation; after repairing the expression, recreate the render session before retrying.

Additional production gates remain: true coat/sss material lobe ablations; V/A/B event fixtures; MNEE and dedicated shadow-linking paths; GPU/CPU agreement. The engine contract suite covers their DFA rules but cannot substitute for these image checks.

`denoise_on_request.usda` requests noisy and denoised copies of one diffuse expression, a different glossy expression, and shadow/unoccluded companions. Require exact equality of the noisy aliases; equality of `diffuse_list` and `diffuse_denoised`; positive, spatially distinct diffuse/glossy outputs; and a visible denoising change with reduced error against an otherwise identical high-sample reference. The explicit false on `diffuse_noisy` must override its inclusion in the Karma denoise list. Require `shadow_denoised = 1 - direct_denoised/unoccluded_denoised` per channel, with zero for zero denominator and no clamp. The original `color` must remain noisy while `color_denoise` is denoised. Repeat with denoising disabled and require every pair to match; change only one expression and require the other cached result to remain unchanged. A lower-variance beauty alone does not prove per-pass denoising.

Reference semantics are pinned to [hcycles](https://github.com/devanshutak25/hcycles/tree/a477e9a251aa412001c5206e31d7e592af8c750f) and its [engine](https://github.com/devanshutak25/hcycles-cycles/tree/8f2b049e38bd703d75c3b214f71c2d7c955f6026), Apache-2.0.
