# Arbitrary light path expressions

`cmake/patches/cycles-lpe.patch` targets official Cycles 5.3 commit `b3f6262640f1a2f2d10b55b6ffccbf310ce0f981`. Its source and license are recorded in the adjacent NOTICE. It ports the pinned donor's OSL automaton compiler and per-path kernel state, including next-event lobe writes, dedicated light-linking paths, volume events, named albedo/background events, coat/sss labels, object/light tags, unoccluded light and holdout coverage.

The compiler lives in `scene/lpe.cpp`; `film_lpe.cpp` uploads its tables. `lpe_compile()` compiles arbitrary expressions into one DFA rather than selecting a stock pass from a fixed expression map. Unknown prefixes, malformed syntax, unsafe empty/zero-repeat expressions, unsupported builds and rule/state limits produce explicit per-expression diagnostics.

## Front-end integration

- Read each authored expression with `ccl::lpe_read()`. Its result gives the optimized stock pass or `PASS_LPE`, normalized `lpe`, optional `unoccluded`, and `holdout`/`negated` flags. `lpe_errors()` gives a diagnostic for each requested expression. Report errors on the authored RenderVar; avoid silently mapping a rejected expression to beauty.
- Create each arbitrary pass with `Pass::set_type(PASS_LPE)`, `set_lpe(ustring(reading.lpe))`, `set_name()` and `set_mode(PassMode::NOISY)`. Expressions and light groups form part of pass identity. Do not add denoised LPE passes on this base.
- For `shadow;X`, add a separate noisy pass for `reading.unoccluded`; read both by their exact pass names. The RGB ratio is `1 - X/unoccluded`, or zero for a zero denominator, without clamping. Alpha remains the source alpha.
- For holdout RGBA, add `holdoutcoverage;C` and use the mean of its RGB coverage as alpha. The holdout expression accumulates the light on the matte object, while its path writes no ordinary image passes. Apply complement after this conversion to every requested channel, including alpha. `hdcycles::TransformLpePixels` implements this order directly from the [pinned donor readback](https://github.com/devanshutak25/hcycles-cycles/blob/8f2b049e38bd703d75c3b214f71c2d7c955f6026/src/hydra/output_driver.cpp#L221-L249).
- CL (`PASS_VISIBLE_LIGHTS`) and CO (`PASS_EMISSION`) are distinct. CO needs hidden `PASS_VISIBLE_LIGHTS` storage even when CL was not requested; its presence activates separation of directly visible lamps from emission. Alternatively retain CO as an actual DFA `C[O]` expression.
- Object and light tags use `ccl::Object::lightgroup`, sharing the existing namespace. `Film::update_lightgroups()` reserves actual output groups first and appends expression-only quoted tags. Set object/light groups from authored Karma LPE tags as well as the existing Cycles group aliases. Preserve the `is_geometry_light` flag so geometry lights are L rather than O.
- `<RD'wall'>` selects an object tag, `<L.'key light'>` selects a light tag and `<RG.'coat'>`/`<TD.'sss'>` select BSDF labels. The tag slot precedes the label slot.

## Verification and remaining gates

MSVC 19.39 syntax checks passed the host film/compiler/pass/buffer/object/light owners and the full CPU kernel entry. A standalone executable linked the actual `scene/lpe.cpp` against OSL 1.14.7 and passed event sequences, repetition, object/light tag exclusions, coat/sss labels, CL/CO separation, prefix flags, complement reading and invalid-expression errors. It uses real production compiler tables, not a second parser.

`lpe_output_tests` checks readback channel semantics. `lpe_engine_contract_tests` is enabled when the engine and OSL are built. The donor's original compiler regression suite is also included in the engine patch.

Frontend wiring compiles all five owning native objects (`session`, `output_driver`, `render_pass`, `geometry` and `light`) with MSVC 14.39 against Houdini 21.0.440 and the aggregated Cycles 5.3 headers. The host suite passes 8/8, including production readback transforms for unclamped ratios, RGB-only shadow conversion, RGBA holdout/complement order and narrower output buffers. All five USDA fixtures parse and resolve their products and RenderVars. Invalid LPE diagnostics stop before film mutation or session reset; the Cycles error cancels the current session, so repairing an invalid expression requires session recreation.

Image fixtures and causal checks are specified in `tests/usd_scenes/lpe/README.md`. Rendering, CPU/GPU comparison, packaged integration and holdout/coat/sss image ablations require the singleton runtime worker. No rendering or GPU qualification was performed in this lane. The donor's broader denoise-on-request architecture remains an explicit parity gap. OSL's compiler can still be expensive for combinatorial nested patterns; the inherited guard and final table limits do not provide a compilation-time bound.

When aggregating with deep output, restore `PATH_RAY_LPE_HOLDOUT` exclusions to the deep surface, visible-light, background and volume writers; the deep-only patch omitted those guards while the flag was absent. Resolve shared film/kernel edits using the pinned donor semantics, then recompile both effects together.
