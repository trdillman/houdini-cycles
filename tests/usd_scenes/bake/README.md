# Texture bake runtime witness

`normal_projection.usda` bakes a tilted source mesh onto a flat target's UV
map. The Cycles shelf's **Add Texture Bake Controls** installs the settings on
a selected Render Settings LOP. Specify the target prim, UV primvar, and
optionally source prim paths separated by spaces. Selected-to-active requires
an Embree-enabled build with the Cycles BakeObject pass. The source may use an
explicit cage with matching triangulation, or a cage extrusion and optional
maximum ray distance. A blank source field bakes the target itself. Normal
space may be world, object, tangent mapped to 0–1, or signed tangent.

Run `python tests/e2e_husk/bake_normal_ablation.py --package-dir <package>
--out-dir <evidence>` against the staged candidate. It compares a self bake to
the projected normal, checks their center pixels in the target tangent frame,
and requires an unavailable source to fail. This fixture is not a passed
runtime test until those renders and the receipt have been produced. Source
selection currently accepts exact mesh prim paths or `/` for all eligible
meshes; collections and prim path expansion are not implemented.
