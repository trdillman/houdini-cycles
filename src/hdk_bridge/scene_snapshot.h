/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <array>
#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <variant>
#include <vector>

namespace ccl::houdini {

struct Float3 {
  float x;
  float y;
  float z;
};

struct Float2 {
  float x;
  float y;
};

/* These domains describe the emitted Cycles mesh, not the source Houdini
 * owner. The current mesh extractor duplicates every triangle corner into an
 * emitted vertex, so point-owned N and Cd become vertex-domain data while
 * vertex-owned values remain corner-domain data. Point-owned uv is promoted
 * to corners because Cycles ATTR_STD_UV is a corner attribute. */
enum class MeshAttributeDomain {
  Vertex,
  Corner,
  Face,
};

/* Direct OBJ subdivision supports the two Cycles schemes exposed by the object UI. */
enum class MeshSubdivisionScheme {
  None,
  Bilinear,
  CatmullClark,
};

struct MeshFloat3AttributeSnapshot {
  MeshAttributeDomain domain;
  std::vector<Float3> values;
};

struct MeshFloat2AttributeSnapshot {
  MeshAttributeDomain domain;
  std::vector<Float2> values;
};

struct TransformSnapshot {
  std::array<float, 16> matrix;

  static TransformSnapshot identity();
};

std::array<float, 12> cycles_affine_transform(const TransformSnapshot &snapshot);
std::array<float, 12> cycles_camera_affine_transform(const TransformSnapshot &snapshot);
float perspective_fov_radians(double focal_length_mm, double aperture_mm);
/* Converts the horizontal angle above into the vertical angle Cycles' camera
 * expects for a given render resolution. */
float cycles_vertical_fov_radians(float horizontal_fov_radians, int width, int height);
float camera_aperture_size_meters(double focal_length_mm, double f_stop);
std::vector<std::string> ordered_unique_object_sources(
    const std::vector<std::string> &configured_paths,
    const std::string &legacy_path);

/* Cryptomatte layer tokens.
 *
 * Cycles keeps a single `Film::cryptomatte_depth` for every enabled type. It counts 4-channel
 * layers and each layer carries two (id, coverage) ranks, so this ceiling is Blender's
 * "levels 16" -- the deepest any Cryptomatte consumer asks for. */
inline constexpr int kMaxCryptomatteDepth = 8;

/* The type and zero-based layer an AOV token names. Layer 0 is spelled bare
 * ("cryptomatte_object"); deeper layers carry the two-digit EXR layer number
 * ("cryptomatte_object01"). Depth is therefore the set of layers the artist enabled and
 * nothing else: there is no separate depth control that could disagree with the AOV list. */
struct CryptomatteAovLayer {
  std::string type;
  int layer = 0;
};

/* False for every token that is not a Cryptomatte layer -- including a layer-0 token spelled
 * with an explicit "00", because one pass must answer to exactly one token or the AOV set
 * could name it twice and the duplicate check would not see it. A layer past
 * `kMaxCryptomatteDepth` still parses; refusing it is validation's job, where the message can
 * say what the limit is. */
bool parse_cryptomatte_aov(const std::string &aov, CryptomatteAovLayer *parsed);

/* The token for a type and layer: ("object", 0) -> "cryptomatte_object",
 * ("object", 1) -> "cryptomatte_object01". */
std::string cryptomatte_aov_token(const std::string &type, int layer);

/* The layer count an AOV set asks for, zero when it enables no Cryptomatte. Meaningful only
 * once `validate()` has accepted the set, which is what proves the count is contiguous from
 * layer 0 and identical across every enabled type. */
int cryptomatte_aov_depth(const std::vector<std::string> &aovs);

struct MeshSnapshot {
  std::vector<Float3> points;
  /* None uses the original fan-triangle path. Selected subdivision preserves
   * shared Houdini points and coarse polygon corners below. */
  std::vector<std::array<int, 3>> triangles;
  std::vector<std::string> material_paths;
  std::vector<int> source_primitive_indices;
  std::vector<int> triangle_material_indices;
  std::optional<MeshFloat3AttributeSnapshot> normals;
  std::optional<MeshFloat2AttributeSnapshot> uv;
  std::optional<MeshFloat3AttributeSnapshot> color;
  MeshSubdivisionScheme subdivision_scheme = MeshSubdivisionScheme::None;
  int subdivision_level = 2;
  std::vector<int> subdivision_face_corners;
  std::vector<int> subdivision_start_corners;
  std::vector<int> subdivision_num_corners;
  std::vector<int> subdivision_source_primitive_indices;
  std::vector<int> subdivision_material_indices;
};

enum class CurveBasis {
  Linear,
  Bezier,
  NURBS,
};

enum class CurveWrap {
  NonPeriodic,
  Periodic,
};

struct CurvesSnapshot {
  std::vector<Float3> keys;
  std::vector<float> radii;
  std::vector<int> first_key;
  std::vector<std::string> material_paths;
  std::vector<int> curve_material_indices;
  CurveBasis basis = CurveBasis::Linear;
  CurveWrap wrap = CurveWrap::NonPeriodic;
};

struct PointsSnapshot {
  std::vector<Float3> positions;
  std::vector<float> radii;
  std::vector<std::string> material_paths;
  std::vector<int> point_material_indices;
  /* Houdini point id, scoped by the owning OBJ path. Required for deforming particles. */
  std::vector<int64_t> ids;
  /* Ordered shutter samples excluding the center frame, each in center point order. */
  std::vector<std::vector<Float3>> motion_positions;
  std::vector<std::vector<float>> motion_radii;
};

PointsSnapshot merge_point_motion_samples(const std::vector<PointsSnapshot> &samples);

/* This is a runtime-only payload. It deliberately has no serialization surface:
 * extraction deep-copies Houdini's grids so Scene/Session lifetime never retains cooked GEO data. */
enum class VolumeGridSemantic {
  Density,
  Color,
  Temperature,
  Flame,
  Velocity,
  VelocityX,
  VelocityY,
  VelocityZ,
  /* Any other field (heat, soot, burn, ...), kept under its Houdini name so a shader can read
   * it by that name, as Karma and Redshift allow. */
  Named,
};

struct VolumeGridSnapshot {
  VolumeGridSemantic semantic;
  /* Opaque ownership of a Houdini-ABI OpenVDB grid. Typed access is deliberately
   * restricted to volume_snapshot_openvdb.h so ordinary snapshot consumers do
   * not need Houdini's versioned OpenVDB headers. */
  std::shared_ptr<const void> grid;
  /* The field name a shader reads: the canonical name for the standard semantics, the
   * Houdini grid name for Named. */
  std::string name;
};

struct VolumeSnapshot {
  std::vector<VolumeGridSnapshot> grids;
  /* Gate velocity advection independently of motion elsewhere in the scene.
   * Enabled volumes retain the existing velocity scale until field units are qualified. */
  bool velocity_motion_enabled = false;
};

enum class GeometryFamily {
  Mesh,
  Curves,
  Points,
  Instances,
  Volume,
};

struct GeometrySnapshot {
  std::string source_path;
  GeometryFamily family;
  std::string material_slot;
  TransformSnapshot object_to_world = TransformSnapshot::identity();
  std::optional<MeshSnapshot> mesh;
  std::optional<CurvesSnapshot> curves;
  std::optional<PointsSnapshot> points;
  std::optional<VolumeSnapshot> volume;
  std::string geometry_id;
  std::string display_sop_path;
  std::string render_sop_path;
};

struct ObjectSnapshot {
  std::string source_path;
  std::string geometry_id;
  /* Artist-owned asset grouping used by native Cycles Cryptomatte. Empty means source_path. */
  std::string asset_name;
  TransformSnapshot object_to_world = TransformSnapshot::identity();
  std::vector<TransformSnapshot> motion;
  unsigned int visibility = ~0u;
  int pass_id = 0;
  unsigned int receiver_light_set = 0;
};

enum class MaterialValueType {
  Boolean,
  Integer,
  UnsignedInteger,
  IntegerArray,
  Transform,
  Float,
  Color,
  Vector,
  String,
  EnumToken,
  /* A Houdini float ramp (Float Curve, a Color Ramp's alpha) sampled at
   * MATERIAL_RAMP_SAMPLES evenly spaced positions over 0..1. */
  FloatArray,
  /* A Houdini colour ramp (Color Ramp) sampled the same way. */
  ColorArray,
  VectorArray,
};

/* Blender bakes its ramps to the same table size before handing them to Cycles. */
inline constexpr size_t MATERIAL_RAMP_SAMPLES = 256;

using MaterialValue =
    std::variant<bool, int, std::uint32_t, float, Float3, TransformSnapshot, std::string, std::vector<int>,
                 std::vector<float>, std::vector<Float3>>;

struct MaterialInputSnapshot {
  std::string socket;
  MaterialValueType type;
  MaterialValue value;
};

struct MaterialNodeSnapshot {
  std::string node_id;
  std::string operator_type;
  std::string cycles_node_type;
  std::vector<MaterialInputSnapshot> inputs;
};

struct MaterialEdgeSnapshot {
  std::string source_node_id;
  std::string source_socket;
  std::string target_node_id;
  std::string target_socket;
};

struct MaterialTerminalSnapshot {
  std::string node_id;
  std::string socket;
};

struct MaterialGraphSnapshot {
  std::string source_path;
  std::string catalog_hash;
  std::string renderer_identity;
  std::vector<MaterialNodeSnapshot> nodes;
  std::vector<MaterialEdgeSnapshot> edges;
  std::optional<MaterialTerminalSnapshot> surface;
  std::optional<MaterialTerminalSnapshot> volume;
  std::optional<MaterialTerminalSnapshot> displacement;
};

struct MaterialSnapshot {
  std::string source_path;
  std::string output_node_type;
  Float3 base_color = {0.8f, 0.8f, 0.8f};
  float metallic = 0.0f;
  float roughness = 0.5f;
  std::optional<MaterialGraphSnapshot> graph;
};

/* The standard field a Houdini or Cycles field name stands for ("vel" is velocity), or
 * nullopt for any other name, which renders as a Named field. */
std::optional<VolumeGridSemantic> volume_semantic_for_name(const std::string &name);

/* The volume fields a material reads, following Cycles' own request rules: Principled
 * Volume's density and colour fields when it has density, its temperature field when it has
 * blackbody, and the fields named by connected Attribute and Volume Info nodes. */
std::vector<std::string> volume_fields_read_by_material(const MaterialSnapshot &material);

/* One notice per field `material` reads that `volume` does not carry, naming `source_path`. */
std::vector<std::string> missing_volume_field_notices(const std::string &source_path,
                                                      const VolumeSnapshot &volume,
                                                      const MaterialSnapshot &material);

enum class CameraProjection {
  Perspective,
  Orthographic,
};

struct CameraSnapshot {
  std::string source_path;
  TransformSnapshot camera_to_world = TransformSnapshot::identity();
  CameraProjection projection = CameraProjection::Perspective;
  float fov_radians = 0.78539816339f;
  float orthographic_width = 2.0f;
  float near_clip = 0.001f;
  float far_clip = 10000.0f;
  float focal_distance = 5.0f;
  float aperture_size = 0.0f;
  std::vector<TransformSnapshot> motion;
};

enum class LightFamily {
  Point,
  Sun,
  Area,
  Spot,
};

struct LightSnapshot {
  std::string source_path;
  bool enabled = true;
  LightFamily family = LightFamily::Point;
  TransformSnapshot light_to_world = TransformSnapshot::identity();
  Float3 color = {1.0f, 1.0f, 1.0f};
  float intensity = 100.0f;
  float radius = 0.1f;
  float size_u = 1.0f;
  float size_v = 1.0f;
  float angle = 0.009f;
  float smooth = 0.0f;
  std::string light_group;
  unsigned int light_set = 0;
  int pass_id = 0;
  bool normalize = true;
};

struct EnvironmentSnapshot {
  std::string source_path;
  bool enabled = true;
  Float3 color = {0.05f, 0.05f, 0.05f};
  float strength = 1.0f;
  /* Expanded path of the dome's latitude-longitude texture; empty for a constant color.
   * The color still tints the texture. */
  std::string texture_path;
  /* The dome's world transform, which orients the texture. */
  TransformSnapshot light_to_world = TransformSnapshot::identity();
};

/* Pixel rectangle in the full render image, using a lower-left origin to match Cycles buffers. */
struct RenderRegionSnapshot {
  bool enabled = false;
  int x = 0;
  int y = 0;
  int width = 0;
  int height = 0;
};

/* Per-AOV overrides for the written EXR. An AOV with no entry inherits the render-wide
 * compression and the float pixel type, and appears only inside the main file.
 *
 * Bit depth and compression are not the same kind of setting in EXR: a pixel type is per
 * channel, but a compression codec is a property of an image *part*. Honouring both per AOV
 * therefore requires the main file to become multi-part, one part per AOV. That happens only
 * when at least one entry is present, so a render that asks for nothing keeps writing the
 * single flat-channel file it always wrote. */
struct AovOutputSnapshot {
  std::string aov;
  /* "half" or "float"; empty inherits "float". */
  std::string bit_depth;
  /* One of the render-wide compression tokens; empty inherits RenderSettingsSnapshot. */
  std::string compression;
  /* Additionally write this AOV alone to output_path. The AOV stays in the main file either
   * way: a separate layer is an extra deliverable, not a redirect. */
  bool separate_file = false;
  std::string output_path;
};

struct RenderSettingsSnapshot {
  std::string output_path;
  std::string exr_compression = "zip";
  int width = 64;
  int height = 64;
  int samples = 16;
  double time_limit = 0.0;
  bool use_adaptive_sampling = false;
  float adaptive_threshold = 0.01f;
  int adaptive_min_samples = 0;
  int max_bounces = 8;
  int max_diffuse_bounces = 4;
  int max_glossy_bounces = 4;
  int max_transmission_bounces = 8;
  int max_volume_bounces = 2;
  int transparent_max_bounces = 8;
  /* Cycles integrator socket defaults. A higher step rate takes fewer, longer steps through a
   * volume: faster and noisier. Max steps caps the steps along one ray. */
  float volume_step_rate = 1.0f;
  int volume_max_steps = 1024;
  bool use_denoise = false;
  float exposure = 1.0f;
  bool transparent_background = false;
  /* Cycles integrator/film socket defaults: direct clamp off, indirect clamp 10, box filter of
   * one pixel, seed 0, light tree on. */
  float sample_clamp_direct = 0.0f;
  float sample_clamp_indirect = 10.0f;
  std::string pixel_filter = "box";
  float pixel_filter_width = 1.0f;
  int seed = 0;
  bool use_light_tree = true;
  std::vector<std::string> aovs = {"combined"};
  /* Optional per-AOV output overrides. Every entry names an AOV that is also in `aovs`. */
  std::vector<AovOutputSnapshot> aov_outputs;
  /* The displayed IPR pass is selected from aovs; it never implicitly enables another pass. */
  std::string display_aov = "combined";
  /* Film mist range, matching Cycles' socket defaults: the pass ramps from mist_start over
   * mist_depth scene units. Validated and applied only when "mist" is an enabled AOV. */
  float mist_start = 0.0f;
  float mist_depth = 100.0f;
  float mist_falloff = 1.0f;
  RenderRegionSnapshot region;
  bool motion_blur = false;
  float shutter_open = -0.25f;
  float shutter_close = 0.25f;
  int motion_samples = 3;
  /* The scene's frame rate. Houdini velocity fields are in units per second, and Cycles
   * advects a volume across the shutter, so the velocity is scaled by shutter / fps. */
  float frames_per_second = 24.0f;
};

struct HoudiniSceneSnapshot {
  double frame = 1.0;
  std::vector<GeometrySnapshot> geometry;
  std::vector<ObjectSnapshot> objects;
  std::vector<MaterialSnapshot> materials;
  /* Assigned material paths that are not Cycles materials, or no longer exist, in first-seen
   * order. Their geometry renders with DIRECT_DEFAULT_MATERIAL_PATH instead. */
  std::vector<std::string> default_material_sources;
  /* One sentence per field a volume's material reads that the volume does not carry. The
   * field renders as zero, which is what the artist sees, so this is a notice, not an error. */
  std::vector<std::string> volume_field_notices;
  std::optional<CameraSnapshot> camera;
  std::vector<LightSnapshot> lights;
  std::optional<EnvironmentSnapshot> environment;
  RenderSettingsSnapshot render;

  void validate(bool allow_empty_geometry = false) const;
};

}  // namespace ccl::houdini
