# First Solaris render

[Manual](index.md) · [Rendering controls](rendering.md)

In Houdini, create geometry, a camera and lights in `/stage`. Put a Material
Library and material assignment upstream of the final render settings. Select
**Cycles** in the Solaris Scene View renderer menu. Use the Cycles render setup
tools to create the standard USD Render ROP, Render Settings, Render Product and
Render Vars. The Python setup helper defaults to settings `/Render/cycles_settings`;
other scenes can use `/Render/rendersettings`. Pass the path that actually exists
in your stage.

For a complete small scene that needs no downloaded assets, run the bundled
authoring example from the repository root. This step creates USD and never
starts a renderer:

```powershell
& "$env:HFS/bin/hython.exe" docs/manual/examples/create_quickstart.py --output D:/shots/first/scene.usda
```

Then render its explicitly selected settings and camera:

```powershell
$env:CYCLES_DEVICE = 'OPTIX'
& "$env:HFS/bin/husk.exe" -R HdCyclesPlugin --gpu -s /Render/Settings -f 1 -r 1280 720 -o D:/shots/first/beauty.exr D:/shots/first/scene.usda
```

Use `CYCLES_DEVICE=CPU` and omit `--gpu` for a CPU job. The first render can
include kernel compilation and scene preparation. Check the actual selected
device diagnostic and output file before judging speed or success.

For a sequence, set `-f` to the first frame and `-n` to the number of frames. Keep
the `$F4` pattern literal in PowerShell:

```powershell
& "$env:HFS/bin/husk.exe" -R HdCyclesPlugin --gpu -s /Render/Settings -f 1 -n 24 -o 'D:/shots/first/beauty.$F4.exr' D:/shots/first/scene.usda
```

Inspect outputs using the target Houdini's image tools:

```powershell
& "$env:HFS/bin/hoiiotool.exe" D:/shots/first/beauty.exr --info -v --stats
```

A file's existence is insufficient: check dimensions, RGB content and every
requested subimage. Keep scene-linear EXRs for compositing; apply an explicit
OCIO display/view transform when exporting display images.

Source: [render setup helper](../../houdini/python3.11libs/cycles_houdini/artist_tools.py),
[native example](examples/create_quickstart.py).
