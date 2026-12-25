# Gate 7 and Gate 8 AOV fixtures

These fixtures are task-local authoring inputs for `TASK-G7-009`.

`color_depth_render_vars.usda` defines a minimal USD render-settings surface with
one render product and two ordered render vars:

- `sourceName = "color"`, `dataType = "color3f"`;
- `sourceName = "depth"`, `dataType = "float"`.
- `sourceName = "alpha"`, `dataType = "float"` for IA-F1-007 availability
  inspection only.
- `sourceName = "emissive"` and `sourceName = "emission"`, `dataType =
  "color3f"` for IA-F1-008 availability inspection only.

Each color/depth `RenderVar` also authors the matching Houdini driver AOV name
as `driver:parameters:aov:name`. IA-F1-002 showed `husk` rejects the fixtures
without that attribute before a color/depth rendered EXR can be tested.

The scene uses only camera, mesh, displayColor, and a rectangular light. It does
not add material, texture, viewport, GPU, package, install, or source behavior.

`TASK-G8-002` adds a static regression fixture matrix for later repeatability
validation:

- `color_depth_render_vars.usda` preserves the Gate 7 near/far baseline;
- `color_depth_render_vars_depth_steps.usda` adds three separated mesh depths;
- `color_depth_render_vars_definition_order.usda` keeps `orderedVars` color then
  depth while declaring the `RenderVar` prims in the opposite order.

The Gate 8 matrix remains limited to `color` and `depth`. It does not run
renders or claim AOV implementation behavior, general AOV support, material
correctness, emissive semantic correctness, alpha compositing correctness,
viewport behavior, GPU behavior, packaging behavior, release readiness,
production readiness, or production support.
