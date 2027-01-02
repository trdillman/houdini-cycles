# OSL shaders

[Manual](index.md) · [Materials](materials.md) · [Troubleshooting](troubleshooting.md)

Use a package containing the OSL runtime and its matching out-of-process
`oslc` compiler. CPU is the starting backend for OSL authoring. OptiX GPU OSL
requires an appropriate engine build and is explicitly enabled by
`CYCLES_OPTIX_OSL=1`; recognition of this flag is not final-package qualification
of your shader or its ray-tracing operations.

The package compiles `.osl` files to cached `.oso` files outside Houdini's
process. To compile explicitly from a Houdini Python shell:

```python
from cycles_houdini.osl_cache import compile_osl_to_oso
compiled, diagnostic = compile_osl_to_oso('D:/shaders/surface.osl')
if compiled is None:
    raise RuntimeError(diagnostic)
print(compiled)
```

The cache preprocesses includes and keys compilation by source/compiler
information. Set `CYCLES_OSL_CACHE_DIR` to a writable worker-local cache if needed.
Keep included files available to the compiler. A compile success proves OSL
syntax and bytecode generation, not successful rendering on a particular device.

Native OSL shader nodes accept source/bytecode path fields including `filepath`,
`file`, `osl_file` and `cycles:osl:filepath`. Connect the shader's actual output
to the correct USD material terminal. Dynamic `.oso` inspection provides shader
parameters; names and types must match the compiled interface.

For a CPU job:

```powershell
$env:CYCLES_DEVICE = 'CPU'
& "$env:HFS/bin/husk.exe" -R HdCyclesPlugin -s /Render/Settings -o D:/renders/osl.exr D:/shots/osl.usd
```

Inspect logs for the active shading system and errors. A GPU SVM compatibility
fallback cannot establish that an OSL network ran on the GPU. If the GPU shader
requires unsupported ray-tracing operations, use CPU for that shader or correct
the graph; keep that device choice explicit in render receipts.

Source: [OSL compiler/cache](../../houdini/python3.11libs/cycles_houdini/osl_cache.py),
[shader loading](../../src/hdCycles/material.cpp),
[device/shading policy](../../src/hdCycles/session.cpp).
