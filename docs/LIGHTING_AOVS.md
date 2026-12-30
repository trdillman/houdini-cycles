# Lighting, Light Mixer, AOVs & LPEs

Covers USD light translation, Cycles light/shadow linking, procedural light materials, the Solaris Light Mixer panel, AOVs, Karma-syntax Light Path Expressions (LPEs), and Cryptomatte.

See [MANUAL.md](MANUAL.md) for setup and [MATERIALS.md](MATERIALS.md) for shader compilation.

---

## USD Lights

Standard USD lights translate directly through `src/hdCycles/light.cpp`:

- `RectLight`, `SphereLight`, `DiskLight`, `CylinderLight`, `DistantLight`, `DomeLight`, `PortalLight`, `GeometryLight`, `MeshLight`, and `CyclesLight`
- Light controls include intensity, exposure, color, spread (`light_spread` verified in Gate 2), dome camera visibility, and per-light bounce cap (`cycles:light:max_bounces` / `inputs:cycles:light:max_bounces`)

---

## Light Linking & Shadow Linking

`hdCycles` reads 64-bit bitmask light/shadow set attributes on lights (`src/hdCycles/light.cpp`) and geometry instances (`src/hdCycles/geometry.inl`):

### Light Prim Attributes (in lookup order)

- **Light set membership:**
  - `cycles:light:light_set_membership` / `inputs:cycles:light:light_set_membership`
  - `cycles:light_set_membership` / `inputs:cycles:light_set_membership`
  - `cycles:light:light_set` / `inputs:cycles:light:light_set`
  - `cycles:light_set` / `inputs:cycles:light_set`
- **Shadow set membership:**
  - `cycles:light:shadow_set_membership` / `inputs:cycles:light:shadow_set_membership`
  - `cycles:shadow_set_membership` / `inputs:cycles:shadow_set_membership`
  - `cycles:light:shadow_set` / `inputs:cycles:light:shadow_set`
  - `cycles:shadow_set` / `inputs:cycles:shadow_set`

### Object / Receiver Prim Attributes

- `cycles:object:receiver_light_set` (primvar alias: `cycles_receiver_light_set`)
- `cycles:object:blocker_shadow_set` (primvar alias: `cycles_blocker_shadow_set`)

Verified live in Gate 2 `light_linking_isolation` (PASS).

---

## Procedural Light Materials

Lights can bind any compiled Cycles material shader directly instead of a flat emissive color:

- Reference a USD `Material` prim via `cycles:light:material` (or `HdSceneDelegate::GetMaterialId`).
- `HdCyclesLight` binds the corresponding `HdCyclesMaterial::GetCyclesShader()` directly to the Cycles light.

Verified live in Gate 2 `light_material_procedural` (PASS).

---

## Solaris Light Mixer Panel (`cycles_lightmixer.pypanel`)

Open the **Cycles Light Mixer** Python Panel in Solaris (backed by `houdini/python3.11libs/cycles_houdini/light_mixer.py`):

- **Stage Discovery:** Automatically traverses the active USD stage for all supported light prim types (or any prim with `LightAPI`).
- **Live Controls:** Per-light `intensity`, `exposure`, `color`, `lightgroup`, **mute**, and **solo**.
- **Lightgroup Attribute Lookup Order:** `cycles:lightgroup`, `inputs:lightgroup`, `primvars:cycles:lightgroup`, `lightgroup`.
- **Verification:** Covered by unit suite `tests/harness/test_light_mixer.py`.

---

## AOVs & Karma-Syntax Light Path Expressions (LPEs)

Standard USD `RenderVar` and `RenderProduct` prims map to Cycles passes and multi-part EXR outputs:

- **Beauty & utility:** Color/Beauty, Alpha, Z-Depth, Normal, Position, Motion Vector, UV, Background
- **Light-path passes:** Diffuse / Glossy / Transmission / Volume (Direct & Indirect)
- **Per-light-group AOVs:** Assigned via `cycles:lightgroup` (verified in Gate 2 `light_groups`)
- **Karma-syntax LPEs:** Supports Karma-style `lpe:` expressions directly on `RenderVar` prims, including:
  - `lpe:C<RD>.*` (diffuse radiance)
  - `lpe:C<RS>.*` (glossy/specular radiance)
  - `lpe:C.*<L.'group'>` (per-light-group radiance, e.g. key/fill isolation)

> **`husk` Note:** Verified in Gate 2 `lpe_karma_syntax` (PASS). Note that omitting `--gpu` on `husk` in that regression ensures all `orderedVars` subimages are written cleanly.

---

## Cryptomatte

Multi-layer Cryptomatte EXR output is supported for:

- `CryptoObject`
- `CryptoMaterial`
- `CryptoAsset`

Verified live in Gate 2 `composition_volume_cryptomatte` (PASS).

---

## Color Management (OCIO)

Cycles uses Houdini's active `OCIO` configuration (default `sRGB - Display` / `Un-tone-mapped`) for viewport-to-`husk` parity (verified in Gate 2 `ocio_husk_transform_parity` and Gate 3 `ocio_viewport_vs_husk_parity`).
