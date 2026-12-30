# Instancing, Curves, Volumes & Motion Blur

Covers nested USD `PointInstancer` hierarchies, cross-`PointInstancer` shared prototype deduplication, `HdBasisCurves`, OpenVDB/NanoVDB volumes, motion blur, and Catmull-Clark subdivision/displacement.

See [MANUAL.md](MANUAL.md) for general Solaris usage.

---

## Nested `PointInstancer` & Primvars

`hdCycles` preserves USD `PointInstancer` hierarchies without flattening geometry into a single mesh:

- Supports nested instancers (instancer-of-instancers) with per-instance transforms, rotation, scale, and motion samples.
- Forwards per-instance `Cd` (`displayColor`) and custom `int`/`float` primvars into Cycles shaders via `Attribute` / `geompropvalue` nodes.
- Handles zero-instance recovery cleanly without crashing.

Verified live in Gate 2 `pointinstancer_nested_primvars` (PASS).

---

## Cross-`PointInstancer` Shared Prototype Deduplication

When multiple `PointInstancer` prims reference the same underlying prototype geometry and material, `hdCycles` strips the USD/Houdini `/ForInstancer<hex>` suffix in `ExtractCanonicalPrototypePath` and deduplicates the Cycles prototype geometry via the shared prototype registry in `src/hdCycles/geometry.inl`.

### Diagnostics

Enable instancer diagnostics before launching Houdini or `husk`:

```powershell
$env:HDCYCLES_INSTANCER_DIAGNOSTICS = "1"
# Optional: write diagnostics to a file instead of stderr
$env:HDCYCLES_INSTANCER_DIAGNOSTICS_FILE = "D:\logs\instancer_diag.log"
```

When a prototype is reused across instancers, `hdCycles` emits a structured log line prefixed with `HDCYCLES_INSTANCER_DIAG`:

```text
HDCYCLES_INSTANCER_DIAG event=shared_prototype_reused key=path:/Prototypes/Cube|type=mesh|mat=/World/Looks/SharedInstMat|... prim=...
```

Verified live in Gate 2 `multi_instancer_shared_proto` (PASS, `reuse_events=1`).

> **Concurrency Fix:** Prototype initialization inside lock-held `Sync()` uses `initNewGeomLocked()` to avoid recursive `SceneLock` deadlocks.

---

## Curves & Hair (`HdBasisCurves`)

- Native translation of `HdBasisCurves` with linear and cubic primitives.
- Supports varying and uniform widths, UVs, motion samples, and custom primvars.
- Pairs directly with Karma Hair (`kma_hair` / `kma_hair_surface` → Cycles `principled_hair_bsdf`, see [MATERIALS.md](MATERIALS.md)).

Verified live in Gate 2 `curves_hair_primvars` and `kma_hair_ablation` (PASS).

---

## Volumes (OpenVDB / NanoVDB)

- Links against Houdini's own `Houdini::Dep::openvdb_sesi` runtime (enforced by `cmake/Houdini21Toolchain.cmake`) for ABI-safe OpenVDB handoff — never substitutes a conflicting third-party OpenVDB library.
- Supports `kma_volume`, `mtlxvolume`, and `principled_volume` shaders (`Density`, `Color`, `Temperature`, `Blackbody Intensity`, `Anisotropy`).
- Supports **OpenVDB/NanoVDB velocity-grid motion blur** respecting shutter open/close.

Verified live in Gate 2 `volume_velocity_motion_blur` and `composition_volume_cryptomatte` (PASS).

---

## Motion Blur

| Type | Support |
| --- | --- |
| **Camera transform blur** | Verified live in Gate 2 `motion_blur_camera` (PASS) |
| **Deformation motion blur** | Multi-segment USD time samples honoring shutter open/close and midpoint sampling; verified in Gate 2 `deformation_motion_blur` (PASS) |
| **Rolling shutter** | Supported via camera settings; verified in Gate 2 `camera_rolling_shutter` (PASS) |
| **Volume velocity blur** | Velocity-grid advection respecting shutter interval; verified in Gate 2 `volume_velocity_motion_blur` (PASS) |
| **Curves & PointInstancer motion** | Multi-sample transforms and vertex motion forwarded to Cycles |

---

## Catmull-Clark Subdivision & Displacement

- Adaptive Catmull-Clark subdivision meshes with displacement mapping.
- Per-object dicing rate controlled via `cycles:object:subdivision_dicing_rate` on the **Cycles Render Geometry Settings LOP** (`cycles::geomsettings::1.0`).

Verified live in Gate 2 `subdivision_displacement` (PASS).
