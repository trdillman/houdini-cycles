LPE runtime acceptance fixtures
===============================

Run these through the staged `husk` plugin on the singleton renderer worker, recording the package and engine patch hashes. A compiler table test does not qualify image accumulation.

`visible_light_vs_emission.usda` places an emissive mesh on the left and a visible rect light on the right. Require positive CL and CO, spatially disjoint masks, CL equal to `cl_dfa`, CO equal to `co_dfa`, and `co_inverse + co_dfa = 1` per RGB channel. Disable the rect light and require CL to vanish while CO remains; disable the mesh and require the converse. Comparing just two nonzero means is insufficient.

`arbitrary_tagged_paths.usda` requires the object tag to reach `ccl::Object::lightgroup`. The `tagged` expression must illuminate the diffuse cube and `wrong_tag` must stay black. Change the cube tag from wall to absent and require the two masks to swap. Direct and indirect expressions must differ. Require unoccluded >= direct within sampling tolerance, a positive blocked-light region, and shadow equal to `clamp(1 - direct/unoccluded, 0, 1)` (zero denominator gives zero); inverse + direct must equal one. Removing an occluder must reduce shadow coverage and preserve the incident-light estimate.

Additional production gates remain: true coat/sss material lobe ablations; V/A/B event fixtures; holdout and holdouts RGBA with `holdoutcoverage;C` alpha; MNEE and dedicated shadow-linking paths; GPU/CPU agreement; per-output malformed-expression errors. The engine contract suite covers their DFA rules but cannot substitute for these image checks.

Reference semantics are pinned to [hcycles](https://github.com/devanshutak25/hcycles/tree/a477e9a251aa412001c5206e31d7e592af8c750f) and its [engine](https://github.com/devanshutak25/hcycles-cycles/tree/8f2b049e38bd703d75c3b214f71c2d7c955f6026), Apache-2.0.
