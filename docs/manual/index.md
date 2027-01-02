# Cycles for Houdini manual

Use Solaris for USD scenes, viewport look development and `husk` jobs. Use the
classic Cycles ROP for the separate `/obj` and SOP workflow. Settings and node
paths from these two front ends are different.

| Task | Read |
| --- | --- |
| Install, upgrade, isolate a render-worker package | [Installation](install.md) |
| Create and render a first USD scene | [Quickstart](quickstart.md) |
| Choose samples, devices, denoising and memory settings | [Rendering](rendering.md) |
| Build and assign MaterialX, OpenPBR or native shaders | [Materials](materials.md) |
| Light a shot, isolate lights and link receivers | [Lights and linking](lights.md) |
| Render instances, hair, smoke and fire | [Geometry and volumes](volumes.md) |
| Compile and use OSL | [OSL](osl.md) |
| Write utility passes, LPEs and Cryptomatte | [AOVs and compositing](aovs.md) |
| Set focus, panorama and motion blur | [Cameras](cameras.md) |
| Render SOP geometry without Solaris | [Classic HDK ROP](hdk-rop.md) |
| Resume a render, bake textures, use guiding or deep output | [Advanced rendering](advanced.md) |
| Diagnose missing renderers, black images and failed jobs | [Troubleshooting](troubleshooting.md) |

The current native build target is **Windows x64, Houdini 21.0.440 / OpenUSD
25.05, MSVC 14.39, CUDA 12.9 and OptiX 9.0**. A package for another Houdini build
must be compiled and qualified against that build. A recognized backend token
does not mean a particular release includes that backend.

These recipes cover the **1.0 Windows H21 candidate**, including the source
version update `70d5bf5` and its subsequent integration fixes. The engine target
is Cycles `b3f6262640f1a2f2d10b55b6ffccbf310ce0f981` with the repository's declared
patch layers. **Final-package runtime qualification for these new additions is
pending.** Check your package identity and receipts before relying on an advanced
feature in production; older releases can lack these controls. The reflected
shader catalog and generated HDAs must match the final native build. Manual
authoring checks do not replace renderer or artist-interface qualification.

The [screenshot walkthrough](../USER_GUIDE.md) remains useful for locating the
Solaris interface. The [production gallery](../../gallery/production/README.md)
contains seven reproducible 4K workloads and a separate native benchmark runner.
