/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/scene_snapshot.h"
#include "houdini/volume_snapshot_openvdb.h"
#include "houdini/volume_snapshot_testing.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <filesystem>
#include <functional>
#include <map>
#include <set>
#include <stdexcept>
#include <unordered_map>
#include <unordered_set>

#ifdef _WIN32
#  ifndef NOMINMAX
#    define NOMINMAX
#  endif
#  include <windows.h>
#endif

namespace ccl::houdini {
namespace {

/* Mirrors the adapter's own extension test so a bad per-AOV path is refused while it is still
 * only a snapshot, rather than after the frame has been rendered. */
bool has_exr_suffix(const std::string &path)
{
  if (path.size() < 4) {
    return false;
  }
  std::string extension = path.substr(path.size() - 4);
  std::transform(extension.begin(), extension.end(), extension.begin(), [](const unsigned char c) {
    return static_cast<char>(std::tolower(c));
  });
  return extension == ".exr";
}

/* Output files usually do not exist yet. Compare lexical absolute names without querying file
 * identity, and keep the authored paths for the writer and diagnostics. This does not resolve
 * symlinks or hard links. */
std::string output_path_comparison_key(const std::string &path)
{
#ifdef _WIN32
  std::string ordinary = path;
  std::replace(ordinary.begin(), ordinary.end(), '/', '\\');
  if (ordinary.rfind("\\\\?\\", 0) == 0 || ordinary.rfind("\\\\.\\", 0) == 0) {
    throw std::invalid_argument("Direct Cycles output paths cannot use a Windows namespace prefix");
  }
  const std::wstring wide = std::filesystem::u8path(ordinary).wstring();
  const DWORD required = GetFullPathNameW(wide.c_str(), 0, nullptr, nullptr);
  if (required == 0) {
    throw std::invalid_argument("Direct Cycles cannot resolve an output path");
  }
  std::wstring full(required, L'\0');
  const DWORD written = GetFullPathNameW(wide.c_str(), required, full.data(), nullptr);
  if (written == 0 || written >= required) {
    throw std::invalid_argument("Direct Cycles cannot resolve an output path");
  }
  full.resize(written);
  const auto utf8 = std::filesystem::path(full).generic_u8string();
  return std::string(reinterpret_cast<const char *>(utf8.data()), utf8.size());
#else
  return std::filesystem::absolute(std::filesystem::path(path)).lexically_normal().generic_string();
#endif
}

bool output_paths_equal(const std::string &left, const std::string &right)
{
#ifdef _WIN32
  const std::wstring a = std::filesystem::u8path(left).wstring();
  const std::wstring b = std::filesystem::u8path(right).wstring();
  const int result = CompareStringOrdinal(a.c_str(), -1, b.c_str(), -1, TRUE);
  if (result == 0) {
    throw std::invalid_argument("Direct Cycles cannot compare output paths");
  }
  return result == CSTR_EQUAL;
#else
  return left == right;
#endif
}

}  // namespace

TransformSnapshot TransformSnapshot::identity()
{
  return {{1.0f,
           0.0f,
           0.0f,
           0.0f,
           0.0f,
           1.0f,
           0.0f,
           0.0f,
           0.0f,
           0.0f,
           1.0f,
           0.0f,
           0.0f,
           0.0f,
           0.0f,
           1.0f}};
}

std::array<float, 12> cycles_affine_transform(const TransformSnapshot &snapshot)
{
  const std::array<float, 16> &m = snapshot.matrix;
  /* Houdini UT_Matrix4 uses row-vector transforms. Cycles uses column-vector transforms, so
   * transpose the affine matrix and carry Houdini's last-row translation into the last column. */
  return {m[0], m[4], m[8], m[12], m[1], m[5], m[9], m[13], m[2], m[6], m[10], m[14]};
}

std::array<float, 12> cycles_camera_affine_transform(const TransformSnapshot &snapshot)
{
  std::array<float, 12> transform = cycles_affine_transform(snapshot);
  /* Houdini cameras look down local -Z, while Cycles cameras look down local +Z. */
  transform[2] *= -1.0f;
  transform[6] *= -1.0f;
  transform[10] *= -1.0f;
  return transform;
}

float perspective_fov_radians(const double focal_length_mm, const double aperture_mm)
{
  if (!std::isfinite(focal_length_mm) || !std::isfinite(aperture_mm) ||
      focal_length_mm <= 0.0 || aperture_mm <= 0.0)
  {
    throw std::invalid_argument(
        "Direct Cycles camera focal length and aperture must be finite and positive");
  }
  return static_cast<float>(2.0 * std::atan(aperture_mm / (2.0 * focal_length_mm)));
}

float cycles_vertical_fov_radians(const float horizontal_fov_radians,
                                  const int width,
                                  const int height)
{
  if (!std::isfinite(horizontal_fov_radians) || horizontal_fov_radians <= 0.0f ||
      horizontal_fov_radians >= 3.14159265359f)
  {
    throw std::invalid_argument("Direct Cycles camera horizontal field of view is invalid");
  }
  if (width <= 0 || height <= 0) {
    throw std::invalid_argument("Direct Cycles camera resolution must be positive");
  }
  /* Houdini's aperture is horizontal, so perspective_fov_radians() above returns a
   * horizontal angle. Cycles does not: Camera::compute_auto_viewplane() spans the
   * viewplane +-aspect horizontally and +-1 vertically when the image is wider than
   * it is tall, and projection_perspective() scales both axes by 1/tan(fov/2). The
   * fov Cycles receives is therefore the vertical one, and passing the horizontal
   * angle straight through widens the frame by exactly the aspect ratio. Convert,
   * so the perspective branch frames the same way the orthographic branch already
   * does with its horizontal width. */
  const double aspect = static_cast<double>(width) / static_cast<double>(height);
  const double half_tangent = std::tan(0.5 * static_cast<double>(horizontal_fov_radians));
  const double vertical = 2.0 * std::atan(half_tangent / std::max(aspect, 1.0));
  return static_cast<float>(vertical);
}

float camera_aperture_size_meters(const double focal_length_mm, const double f_stop)
{
  if (!std::isfinite(focal_length_mm) || !std::isfinite(f_stop) || focal_length_mm <= 0.0 ||
      f_stop <= 0.0)
  {
    throw std::invalid_argument(
        "Direct Cycles camera focal length and f-stop must be finite and positive");
  }
  return static_cast<float>((focal_length_mm * 0.001) / (2.0 * f_stop));
}

namespace {

bool has_prefix(const std::string &value, const char *prefix)
{
  return value.rfind(prefix, 0) == 0;
}

bool is_finite(const Float3 &value)
{
  return std::isfinite(value.x) && std::isfinite(value.y) && std::isfinite(value.z);
}

void require_finite_transform(const TransformSnapshot &transform, const char *family)
{
  for (const float value : transform.matrix) {
    if (!std::isfinite(value)) {
      throw std::invalid_argument(std::string("Direct Cycles ") + family +
                                  " transform must be finite");
    }
  }
}

void require_obj_source(const std::string &path, const char *family)
{
  if (has_prefix(path, "/stage")) {
    throw std::invalid_argument(std::string("Direct Cycles rejects /stage sources for ") + family);
  }
  if (!has_prefix(path, "/obj/")) {
    throw std::invalid_argument(std::string("Direct Cycles requires an /obj source for ") +
                                family);
  }
}

bool is_finite(const Float2 &value)
{
  return std::isfinite(value.x) && std::isfinite(value.y);
}

size_t attribute_domain_size(const MeshAttributeDomain domain, const MeshSnapshot &mesh)
{
  const bool subdivision = mesh.subdivision_scheme != MeshSubdivisionScheme::None;
  switch (domain) {
    case MeshAttributeDomain::Vertex:
      return mesh.points.size();
    case MeshAttributeDomain::Corner:
      return subdivision ? mesh.subdivision_face_corners.size() : mesh.triangles.size() * 3;
    case MeshAttributeDomain::Face:
      return subdivision ? mesh.subdivision_num_corners.size() : mesh.triangles.size();
  }
  throw std::invalid_argument("Direct Cycles mesh attribute domain is unsupported");
}

void validate_mesh_uv_attribute(const std::optional<MeshFloat2AttributeSnapshot> &attribute,
                                const MeshSnapshot &mesh)
{
  if (!attribute) {
    return;
  }
  if (attribute->domain != MeshAttributeDomain::Corner ||
      attribute->values.size() != attribute_domain_size(attribute->domain, mesh))
  {
    throw std::invalid_argument(
        "Direct Cycles mesh uv attribute must be corner-domain with one value per mesh corner");
  }
  for (const Float2 &value : attribute->values) {
    if (!is_finite(value)) {
      throw std::invalid_argument("Direct Cycles mesh uv attribute values must be finite");
    }
  }
}

const char *volume_grid_name(const VolumeGridSemantic semantic)
{
  switch (semantic) {
    case VolumeGridSemantic::Density:
      return "density";
    case VolumeGridSemantic::Color:
      return "color";
    case VolumeGridSemantic::Temperature:
      return "temperature";
    case VolumeGridSemantic::Flame:
      return "flame";
    case VolumeGridSemantic::Velocity:
      return "velocity";
    case VolumeGridSemantic::VelocityX:
      return "velocity_x";
    case VolumeGridSemantic::VelocityY:
      return "velocity_y";
    case VolumeGridSemantic::VelocityZ:
      return "velocity_z";
    case VolumeGridSemantic::Named:
      break;
  }
  throw std::invalid_argument("Direct Cycles volume grid semantic has no canonical name");
}

bool is_valid_volume_grid_type(const VolumeGridSemantic semantic,
                               const openvdb::GridBase &grid)
{
  switch (semantic) {
    case VolumeGridSemantic::Density:
    case VolumeGridSemantic::Temperature:
    case VolumeGridSemantic::Flame:
      return grid.isType<openvdb::FloatGrid>();
    case VolumeGridSemantic::Color:
    case VolumeGridSemantic::Velocity:
      return grid.isType<openvdb::Vec3fGrid>();
    case VolumeGridSemantic::VelocityX:
    case VolumeGridSemantic::VelocityY:
    case VolumeGridSemantic::VelocityZ:
      return grid.isType<openvdb::FloatGrid>();
    case VolumeGridSemantic::Named:
      return volume_grid_type_is_renderable(grid);
  }
  return false;
}

void validate_material_input(const MaterialInputSnapshot &input)
{
  if (input.socket.empty()) {
    throw std::invalid_argument("Direct Cycles material input socket is empty");
  }
  const bool type_matches =
      (input.type == MaterialValueType::Boolean && std::holds_alternative<bool>(input.value)) ||
      (input.type == MaterialValueType::Integer && std::holds_alternative<int>(input.value)) ||
      (input.type == MaterialValueType::UnsignedInteger && std::holds_alternative<std::uint32_t>(input.value)) ||
      (input.type == MaterialValueType::IntegerArray && std::holds_alternative<std::vector<int>>(input.value)) ||
      (input.type == MaterialValueType::Transform && std::holds_alternative<TransformSnapshot>(input.value)) ||
      (input.type == MaterialValueType::Float && std::holds_alternative<float>(input.value)) ||
      ((input.type == MaterialValueType::Color || input.type == MaterialValueType::Vector) &&
       std::holds_alternative<Float3>(input.value)) ||
      ((input.type == MaterialValueType::String || input.type == MaterialValueType::EnumToken) &&
       std::holds_alternative<std::string>(input.value)) ||
      (input.type == MaterialValueType::FloatArray &&
       std::holds_alternative<std::vector<float>>(input.value)) ||
      ((input.type == MaterialValueType::ColorArray || input.type == MaterialValueType::VectorArray) &&
       std::holds_alternative<std::vector<Float3>>(input.value));
  if (!type_matches) {
    throw std::invalid_argument("Direct Cycles material input value does not match its type");
  }
  if (const auto *matrix = std::get_if<TransformSnapshot>(&input.value)) {
    if (!std::all_of(matrix->matrix.begin(), matrix->matrix.end(), [](float v) { return std::isfinite(v); })) {
      throw std::invalid_argument("Direct Cycles material transform must contain finite values");
    }
  }
  if (const auto *values = std::get_if<std::vector<float>>(&input.value)) {
    if (values->size() != MATERIAL_RAMP_SAMPLES ||
        !std::all_of(values->begin(), values->end(), [](float v) { return std::isfinite(v); }))
    {
      throw std::invalid_argument("Direct Cycles material ramp '" + input.socket +
                                  "' must hold finite samples at the ramp table size");
    }
  }
  if (const auto *values = std::get_if<std::vector<Float3>>(&input.value)) {
    if (values->size() != MATERIAL_RAMP_SAMPLES ||
        !std::all_of(values->begin(), values->end(), [](const Float3 &v) { return is_finite(v); }))
    {
      throw std::invalid_argument("Direct Cycles material ramp '" + input.socket +
                                  "' must hold finite samples at the ramp table size");
    }
  }
  if (const float *value = std::get_if<float>(&input.value)) {
    if (!std::isfinite(*value)) {
      throw std::invalid_argument("Direct Cycles material float input must be finite");
    }
  }
  if (const Float3 *value = std::get_if<Float3>(&input.value)) {
    if (!is_finite(*value)) {
      throw std::invalid_argument("Direct Cycles material vector input must be finite");
    }
  }
  if (input.type == MaterialValueType::EnumToken &&
      std::get<std::string>(input.value).empty())
  {
    throw std::invalid_argument("Direct Cycles material enum token is empty");
  }
}

void validate_material_graph(const MaterialSnapshot &material)
{
  const MaterialGraphSnapshot &graph = *material.graph;
  if (graph.source_path != material.source_path || graph.catalog_hash.empty() ||
      graph.renderer_identity.empty() || graph.nodes.empty())
  {
    throw std::invalid_argument(
        "Direct Cycles material graph requires matching source and exact catalog/renderer identity");
  }

  std::unordered_map<std::string, size_t> node_indices;
  for (size_t index = 0; index < graph.nodes.size(); ++index) {
    const MaterialNodeSnapshot &node = graph.nodes[index];
    if (node.node_id.empty() || !node_indices.emplace(node.node_id, index).second ||
        !has_prefix(node.operator_type, "cycles::") || node.cycles_node_type.empty())
    {
      throw std::invalid_argument(
          "Direct Cycles material graph nodes require unique IDs and Cycles operator/runtime types");
    }
    std::unordered_set<std::string> input_sockets;
    for (const MaterialInputSnapshot &input : node.inputs) {
      validate_material_input(input);
      if (!input_sockets.insert(input.socket).second) {
        throw std::invalid_argument("Direct Cycles material node input socket is duplicated");
      }
    }
  }

  std::vector<std::vector<size_t>> adjacency(graph.nodes.size());
  for (const MaterialEdgeSnapshot &edge : graph.edges) {
    const auto source = node_indices.find(edge.source_node_id);
    const auto target = node_indices.find(edge.target_node_id);
    if (source == node_indices.end() || target == node_indices.end() ||
        edge.source_socket.empty() || edge.target_socket.empty())
    {
      throw std::invalid_argument(
          "Direct Cycles material edge references a missing node or socket");
    }
    adjacency[source->second].push_back(target->second);
  }

  std::vector<unsigned char> visit_state(graph.nodes.size(), 0);
  std::function<void(size_t)> visit = [&](const size_t node_index) {
    if (visit_state[node_index] == 1) {
      throw std::invalid_argument("Direct Cycles material graph contains a cycle");
    }
    if (visit_state[node_index] == 2) {
      return;
    }
    visit_state[node_index] = 1;
    for (const size_t target : adjacency[node_index]) {
      visit(target);
    }
    visit_state[node_index] = 2;
  };
  for (size_t index = 0; index < graph.nodes.size(); ++index) {
    visit(index);
  }

  const auto validate_terminal = [&](const std::optional<MaterialTerminalSnapshot> &terminal) {
    if (terminal &&
        (node_indices.find(terminal->node_id) == node_indices.end() || terminal->socket.empty()))
    {
      throw std::invalid_argument("Direct Cycles material terminal references a missing node or socket");
    }
  };
  validate_terminal(graph.surface);
  validate_terminal(graph.volume);
  validate_terminal(graph.displacement);
  if (!graph.surface && !graph.volume && !graph.displacement) {
    throw std::invalid_argument("Direct Cycles material graph requires at least one terminal");
  }
}

void validate_material_paths(const std::vector<std::string> &material_paths, const char *family)
{
  for (const std::string &material_path : material_paths) {
    if (!has_prefix(material_path, "/mat/")) {
      throw std::invalid_argument(std::string("Direct Cycles ") + family +
                                  " material paths must be under /mat");
    }
  }
}

void validate_material_indices(const std::vector<std::string> &material_paths,
                               const std::vector<int> &material_indices,
                               const size_t primitive_count,
                               const char *family)
{
  if (!material_indices.empty() && material_indices.size() != primitive_count) {
    throw std::invalid_argument(std::string("Direct Cycles ") + family +
                                " material indices must match emitted primitives");
  }
  for (const int material_index : material_indices) {
    if (material_index < 0 || static_cast<size_t>(material_index) >= material_paths.size()) {
      throw std::invalid_argument(std::string("Direct Cycles ") + family +
                                  " material index is out of range");
    }
  }
}

}  // namespace

PointsSnapshot merge_point_motion_samples(const std::vector<PointsSnapshot> &samples)
{
  if (samples.size() < 3 || (samples.size() % 2) == 0) {
    throw std::invalid_argument("Direct Cycles particle motion requires odd shutter samples");
  }
  const size_t center_step = samples.size() / 2;
  std::vector<std::unordered_map<int64_t, size_t>> sample_indices(samples.size());
  std::vector<int64_t> ordered_ids;
  std::unordered_set<int64_t> seen_ids;
  const auto index_sample = [&](const size_t step) {
    const PointsSnapshot &sample = samples[step];
    if (sample.ids.size() != sample.positions.size() ||
        sample.radii.size() != sample.positions.size() ||
        sample.point_material_indices.size() != sample.positions.size()) {
      throw std::invalid_argument(
          "Direct Cycles changing particle motion requires a unique integer point id and matching attributes at every shutter sample");
    }
    for (size_t index = 0; index < sample.ids.size(); ++index) {
      if (!sample_indices[step].emplace(sample.ids[index], index).second) {
        throw std::invalid_argument("Direct Cycles particle motion contains duplicate point ids");
      }
      if (seen_ids.insert(sample.ids[index]).second) ordered_ids.push_back(sample.ids[index]);
    }
  };
  index_sample(center_step);
  for (size_t step = 0; step < samples.size(); ++step) {
    if (step != center_step) index_sample(step);
  }

  PointsSnapshot merged;
  merged.ids = ordered_ids;
  std::unordered_map<std::string, size_t> material_indices;
  const auto nearest_present = [&](const int64_t id, const size_t target_step) {
    size_t nearest_step = samples.size();
    size_t distance = samples.size();
    for (size_t step = 0; step < samples.size(); ++step) {
      if (sample_indices[step].count(id)) {
        const size_t delta = step > target_step ? step - target_step : target_step - step;
        if (delta < distance) { nearest_step = step; distance = delta; }
      }
    }
    return nearest_step;
  };
  for (const int64_t id : ordered_ids) {
    std::string material;
    for (size_t step = 0; step < samples.size(); ++step) {
      const auto found = sample_indices[step].find(id);
      if (found == sample_indices[step].end()) continue;
      const PointsSnapshot &sample = samples[step];
      const int slot = sample.point_material_indices[found->second];
      if (slot < 0 || static_cast<size_t>(slot) >= sample.material_paths.size()) {
        throw std::invalid_argument("Direct Cycles particle motion material slot is invalid");
      }
      const std::string &candidate = sample.material_paths[slot];
      if (!material.empty() && candidate != material) {
        throw std::invalid_argument("Direct Cycles particle material changed across the shutter for one id");
      }
      material = candidate;
    }
    const auto [slot, inserted] = material_indices.emplace(material, merged.material_paths.size());
    if (inserted) merged.material_paths.push_back(material);
    merged.point_material_indices.push_back(slot->second);

    const size_t nearest = nearest_present(id, center_step);
    const size_t index = sample_indices[nearest].at(id);
    merged.positions.push_back(samples[nearest].positions[index]);
    merged.radii.push_back(sample_indices[center_step].count(id) ?
                               samples[center_step].radii[sample_indices[center_step].at(id)] : 0.0f);
  }
  for (size_t step = 0; step < samples.size(); ++step) {
    if (step == center_step) continue;
    std::vector<Float3> positions;
    std::vector<float> radii;
    positions.reserve(ordered_ids.size());
    radii.reserve(ordered_ids.size());
    for (const int64_t id : ordered_ids) {
      const size_t nearest = nearest_present(id, step);
      const size_t index = sample_indices[nearest].at(id);
      positions.push_back(samples[nearest].positions[index]);
      radii.push_back(sample_indices[step].count(id) ?
                          samples[step].radii[sample_indices[step].at(id)] : 0.0f);
    }
    merged.motion_positions.push_back(std::move(positions));
    merged.motion_radii.push_back(std::move(radii));
  }
  return merged;
}

void volume_snapshot_add_grid(VolumeSnapshot &volume,
                              const VolumeGridSemantic semantic,
                              const openvdb::GridBase::ConstPtr source_grid)
{
  if (!source_grid) {
    throw std::invalid_argument("Direct Cycles volume grid is null");
  }
  if (semantic == VolumeGridSemantic::Named) {
    throw std::invalid_argument("Direct Cycles named volume fields need their Houdini name");
  }
  openvdb::GridBase::Ptr copied_grid = source_grid->deepCopyGrid();
  const std::string name = volume_grid_name(semantic);
  copied_grid->setName(name);
  volume.grids.push_back(
      {semantic, std::static_pointer_cast<const void>(std::move(copied_grid)), name});
}

void volume_snapshot_add_named_grid(VolumeSnapshot &volume,
                                    const std::string &name,
                                    const openvdb::GridBase::ConstPtr source_grid)
{
  if (!source_grid) {
    throw std::invalid_argument("Direct Cycles volume grid is null");
  }
  openvdb::GridBase::Ptr copied_grid = source_grid->deepCopyGrid();
  copied_grid->setName(name);
  volume.grids.push_back({VolumeGridSemantic::Named,
                          std::static_pointer_cast<const void>(std::move(copied_grid)),
                          name});
}

bool volume_grid_type_is_renderable(const openvdb::GridBase &grid)
{
  /* The value types Cycles' VDB loader reads directly or converts to float/float3. */
  return grid.isType<openvdb::FloatGrid>() || grid.isType<openvdb::DoubleGrid>() ||
         grid.isType<openvdb::Int32Grid>() || grid.isType<openvdb::Int64Grid>() ||
         grid.isType<openvdb::BoolGrid>() || grid.isType<openvdb::Vec3fGrid>() ||
         grid.isType<openvdb::Vec3dGrid>() || grid.isType<openvdb::Vec3IGrid>();
}

std::optional<VolumeGridSemantic> volume_semantic_for_name(const std::string &name)
{
  if (name == "density") return VolumeGridSemantic::Density;
  if (name == "color") return VolumeGridSemantic::Color;
  if (name == "temperature") return VolumeGridSemantic::Temperature;
  if (name == "flame") return VolumeGridSemantic::Flame;
  /* Houdini names its velocity field "vel"; Cycles reads it for motion blur as "velocity". */
  if (name == "velocity" || name == "vel") return VolumeGridSemantic::Velocity;
  if (name == "vel.x" || name == "velocity_x") return VolumeGridSemantic::VelocityX;
  if (name == "vel.y" || name == "velocity_y") return VolumeGridSemantic::VelocityY;
  if (name == "vel.z" || name == "velocity_z") return VolumeGridSemantic::VelocityZ;
  return std::nullopt;
}

openvdb::GridBase::ConstPtr volume_snapshot_grid(const VolumeGridSnapshot &entry)
{
  return std::static_pointer_cast<const openvdb::GridBase>(entry.grid);
}

void volume_snapshot_replace_grid_for_testing(VolumeGridSnapshot &entry,
                                              openvdb::GridBase::Ptr replacement)
{
  entry.grid = std::static_pointer_cast<const void>(std::move(replacement));
}

VolumeSnapshot volume_snapshot_density_fixture_for_testing()
{
  VolumeSnapshot volume;
  openvdb::FloatGrid::Ptr density = openvdb::FloatGrid::create(0.0f);
  density->tree().setValue(openvdb::Coord(0, 0, 0), 1.0f);
  volume_snapshot_add_grid(volume, VolumeGridSemantic::Density, density);
  return volume;
}

std::vector<std::string> ordered_unique_object_sources(
    const std::vector<std::string> &configured_paths,
    const std::string &legacy_path)
{
  const std::vector<std::string> candidates = configured_paths.empty() ?
                                                  std::vector<std::string>{legacy_path} :
                                                  configured_paths;
  std::vector<std::string> result;
  std::unordered_set<std::string> seen;
  for (const std::string &path : candidates) {
    if (!has_prefix(path, "/obj/")) {
      throw std::invalid_argument(
          "Direct Cycles object sources must be non-empty paths under /obj");
    }
    if (seen.insert(path).second) {
      result.push_back(path);
    }
  }
  if (result.empty()) {
    throw std::invalid_argument("Direct Cycles requires at least one source OBJ path");
  }
  return result;
}

bool parse_cryptomatte_aov(const std::string &aov, CryptomatteAovLayer *parsed)
{
  static const std::string prefix = "cryptomatte_";
  if (aov.size() <= prefix.size() || aov.compare(0, prefix.size(), prefix) != 0) {
    return false;
  }
  std::string type = aov.substr(prefix.size());
  int layer = 0;
  const size_t size = type.size();
  /* Two digits exactly, and only when something is left in front of them to name the type. */
  if (size >= 3 && type[size - 1] >= '0' && type[size - 1] <= '9' && type[size - 2] >= '0' &&
      type[size - 2] <= '9')
  {
    layer = (type[size - 2] - '0') * 10 + (type[size - 1] - '0');
    type.resize(size - 2);
    if (layer == 0) {
      return false;
    }
  }
  if (type != "object" && type != "material" && type != "asset") {
    return false;
  }
  if (parsed) {
    parsed->type = std::move(type);
    parsed->layer = layer;
  }
  return true;
}

std::string cryptomatte_aov_token(const std::string &type, const int layer)
{
  std::string token = "cryptomatte_" + type;
  if (layer > 0) {
    token += static_cast<char>('0' + layer / 10);
    token += static_cast<char>('0' + layer % 10);
  }
  return token;
}

int cryptomatte_aov_depth(const std::vector<std::string> &aovs)
{
  int depth = 0;
  for (const std::string &aov : aovs) {
    CryptomatteAovLayer parsed;
    if (parse_cryptomatte_aov(aov, &parsed) && parsed.layer + 1 > depth) {
      depth = parsed.layer + 1;
    }
  }
  return depth;
}

void HoudiniSceneSnapshot::validate(const bool allow_empty_geometry) const
{
  if (!std::isfinite(frame)) {
    throw std::invalid_argument("Direct Cycles scene frame must be finite");
  }
  if (geometry.empty() && !allow_empty_geometry) {
    throw std::invalid_argument(
        "Direct Cycles requires at least one renderable /obj geometry source");
  }

  std::unordered_set<std::string> geometry_ids;
  for (const GeometrySnapshot &item : geometry) {
    require_obj_source(item.source_path, "geometry");
    require_finite_transform(item.object_to_world, "object");
    if (!objects.empty()) {
      if (item.geometry_id.empty() || !geometry_ids.insert(item.geometry_id).second) {
        throw std::invalid_argument(
            "Direct Cycles shared geometry IDs must be non-empty and unique");
      }
      if (!has_prefix(item.render_sop_path, "/obj/")) {
        throw std::invalid_argument(
            "Direct Cycles shared geometry requires an /obj render SOP path");
      }
      if (!item.display_sop_path.empty() && !has_prefix(item.display_sop_path, "/obj/")) {
        throw std::invalid_argument(
            "Direct Cycles shared geometry display SOP path must be under /obj");
      }
    }
    if (item.family == GeometryFamily::Mesh) {
      if (item.curves || item.points) {
        throw std::invalid_argument("Direct Cycles mesh geometry carries a non-mesh payload");
      }
      if (!item.mesh || item.mesh->points.empty()) {
        throw std::invalid_argument("Direct Cycles mesh requires points");
      }
      switch (item.mesh->subdivision_scheme) {
        case MeshSubdivisionScheme::None:
        case MeshSubdivisionScheme::Bilinear:
        case MeshSubdivisionScheme::CatmullClark:
          break;
        default:
          throw std::invalid_argument("Direct Cycles mesh subdivision scheme is unsupported");
      }
      const bool subdivision = item.mesh->subdivision_scheme != MeshSubdivisionScheme::None;
      if (item.mesh->subdivision_level < 1 || item.mesh->subdivision_level > 6) {
        throw std::invalid_argument("Direct Cycles subdivision level must be in [1, 6]");
      }
      if ((!subdivision && item.mesh->triangles.empty()) ||
          (subdivision && item.mesh->subdivision_num_corners.empty()))
      {
        throw std::invalid_argument("Direct Cycles mesh requires renderable topology");
      }
      for (const Float3 &point : item.mesh->points) {
        if (!std::isfinite(point.x) || !std::isfinite(point.y) || !std::isfinite(point.z)) {
          throw std::invalid_argument("Direct Cycles mesh points must be finite");
        }
      }
      for (const std::array<int, 3> &triangle : item.mesh->triangles) {
        for (const int index : triangle) {
          if (index < 0 || static_cast<size_t>(index) >= item.mesh->points.size()) {
            throw std::invalid_argument("Direct Cycles mesh triangle index is out of range");
          }
        }
      }
      if (subdivision) {
        const size_t face_count = item.mesh->subdivision_num_corners.size();
        if (item.mesh->subdivision_start_corners.size() != face_count ||
            item.mesh->subdivision_source_primitive_indices.size() != face_count ||
            item.mesh->subdivision_material_indices.size() != face_count ||
            !item.mesh->triangles.empty() || !item.mesh->source_primitive_indices.empty() ||
            !item.mesh->triangle_material_indices.empty())
        {
          throw std::invalid_argument("Direct Cycles subdivision mesh topology is inconsistent");
        }
        size_t corner_offset = 0;
        for (size_t face = 0; face < face_count; ++face) {
          const int num_corners = item.mesh->subdivision_num_corners[face];
          if (num_corners < 3 || item.mesh->subdivision_start_corners[face] !=
                                     static_cast<int>(corner_offset) ||
              corner_offset + static_cast<size_t>(num_corners) >
                  item.mesh->subdivision_face_corners.size())
          {
            throw std::invalid_argument("Direct Cycles subdivision face topology is invalid");
          }
          for (int corner = 0; corner < num_corners; ++corner) {
            const int index = item.mesh->subdivision_face_corners[corner_offset + corner];
            if (index < 0 || static_cast<size_t>(index) >= item.mesh->points.size()) {
              throw std::invalid_argument("Direct Cycles subdivision corner index is out of range");
            }
          }
          corner_offset += static_cast<size_t>(num_corners);
        }
        if (corner_offset != item.mesh->subdivision_face_corners.size()) {
          throw std::invalid_argument("Direct Cycles subdivision face corners are not fully consumed");
        }
      }
      if (item.mesh->normals && item.mesh->normals->domain != MeshAttributeDomain::Vertex &&
          item.mesh->normals->domain != MeshAttributeDomain::Corner)
      {
        throw std::invalid_argument(
            "Direct Cycles mesh normals must be vertex- or corner-domain");
      }
      if (item.mesh->normals) {
        if (subdivision) {
          throw std::invalid_argument(
              "Direct Cycles subdivision meshes compute normals natively");
        }
        const size_t expected = attribute_domain_size(item.mesh->normals->domain, *item.mesh);
        if (item.mesh->normals->values.size() != expected) {
          throw std::invalid_argument(
              "Direct Cycles mesh normal attribute has an invalid domain or length");
        }
        for (const Float3 &normal : item.mesh->normals->values) {
          if (!is_finite(normal)) {
            throw std::invalid_argument("Direct Cycles mesh normal attribute values must be finite");
          }
        }
      }
      validate_mesh_uv_attribute(item.mesh->uv, *item.mesh);
      if (item.mesh->color && item.mesh->color->domain != MeshAttributeDomain::Vertex &&
          item.mesh->color->domain != MeshAttributeDomain::Corner &&
          item.mesh->color->domain != MeshAttributeDomain::Face)
      {
        throw std::invalid_argument(
            "Direct Cycles mesh Cd attribute must be vertex-, corner-, or face-domain");
      }
      if (item.mesh->color) {
        const size_t expected = attribute_domain_size(item.mesh->color->domain, *item.mesh);
        if (item.mesh->color->values.size() != expected) {
          throw std::invalid_argument(
              "Direct Cycles mesh Cd attribute has an invalid domain or length");
        }
        for (const Float3 &color : item.mesh->color->values) {
          if (!is_finite(color)) {
            throw std::invalid_argument("Direct Cycles mesh Cd attribute values must be finite");
          }
        }
      }
      if (!item.mesh->source_primitive_indices.empty() &&
          item.mesh->source_primitive_indices.size() != item.mesh->triangles.size())
      {
        throw std::invalid_argument(
            "Direct Cycles mesh source primitive indices must match emitted triangles");
      }
      if (!item.mesh->triangle_material_indices.empty() &&
          item.mesh->triangle_material_indices.size() != item.mesh->triangles.size())
      {
        throw std::invalid_argument(
            "Direct Cycles mesh material indices must match emitted triangles");
      }
      validate_material_paths(item.mesh->material_paths, "mesh");
      if (subdivision) {
        validate_material_indices(item.mesh->material_paths,
                                  item.mesh->subdivision_material_indices,
                                  item.mesh->subdivision_num_corners.size(),
                                  "subdivision mesh");
      }
      else {
        validate_material_indices(item.mesh->material_paths,
                                  item.mesh->triangle_material_indices,
                                  item.mesh->triangles.size(),
                                  "mesh");
      }
    }
    else if (item.family == GeometryFamily::Curves) {
      if (item.mesh || item.points || !item.curves) {
        throw std::invalid_argument("Direct Cycles curves geometry requires only a curves payload");
      }
      const CurvesSnapshot &curves = *item.curves;
      if (curves.basis != CurveBasis::Linear) {
        throw std::invalid_argument("Direct Cycles curves support only the Linear basis");
      }
      if (curves.wrap != CurveWrap::NonPeriodic) {
        throw std::invalid_argument("Direct Cycles curves support only non-periodic topology");
      }
      if (curves.keys.size() < 2 || curves.radii.size() != curves.keys.size() ||
          curves.first_key.empty() || curves.first_key.front() != 0)
      {
        throw std::invalid_argument(
            "Direct Cycles curves require keys, matching radii, and a first key at zero");
      }
      for (const Float3 &key : curves.keys) {
        if (!is_finite(key)) {
          throw std::invalid_argument("Direct Cycles curve keys must be finite");
        }
      }
      for (const float radius : curves.radii) {
        if (!std::isfinite(radius) || radius < 0.0f) {
          throw std::invalid_argument("Direct Cycles curve radii must be finite and non-negative");
        }
      }
      for (size_t curve = 0; curve < curves.first_key.size(); ++curve) {
        const int first_key = curves.first_key[curve];
        const int next_key = curve + 1 < curves.first_key.size() ? curves.first_key[curve + 1] :
                                                                    int(curves.keys.size());
        if (first_key < 0 || next_key > int(curves.keys.size()) || next_key - first_key < 2) {
          throw std::invalid_argument(
              "Direct Cycles curve first-key topology must define non-overlapping two-key curves");
        }
      }
      validate_material_paths(curves.material_paths, "curves");
      validate_material_indices(curves.material_paths,
                                curves.curve_material_indices,
                                curves.first_key.size(),
                                "curve");
    }
    else if (item.family == GeometryFamily::Points) {
      if (item.mesh || item.curves || !item.points) {
        throw std::invalid_argument("Direct Cycles points geometry requires only a points payload");
      }
      const PointsSnapshot &points = *item.points;
      if (points.positions.empty() || points.radii.size() != points.positions.size()) {
        throw std::invalid_argument("Direct Cycles points require positions and matching radii");
      }
      for (const Float3 &position : points.positions) {
        if (!is_finite(position)) {
          throw std::invalid_argument("Direct Cycles point positions must be finite");
        }
      }
      for (const float radius : points.radii) {
        if (!std::isfinite(radius) || radius < 0.0f) {
          throw std::invalid_argument("Direct Cycles point radii must be finite and non-negative");
        }
      }
      if (!points.ids.empty()) {
        if (points.ids.size() != points.positions.size() ||
            std::unordered_set<int64_t>(points.ids.begin(), points.ids.end()).size() !=
                points.ids.size()) {
          throw std::invalid_argument("Direct Cycles point ids must be unique and match positions");
        }
      }
      if (points.motion_positions.size() != points.motion_radii.size() ||
          (!points.motion_positions.empty() &&
           (points.ids.size() != points.positions.size() ||
            points.motion_positions.size() + 1 != static_cast<size_t>(render.motion_samples)))) {
        throw std::invalid_argument("Direct Cycles particle motion sample count or ids are invalid");
      }
      for (size_t step = 0; step < points.motion_positions.size(); ++step) {
        if (points.motion_positions[step].size() != points.positions.size() ||
            points.motion_radii[step].size() != points.positions.size()) {
          throw std::invalid_argument("Direct Cycles particle motion arrays must match point count");
        }
        for (size_t index = 0; index < points.positions.size(); ++index) {
          if (!is_finite(points.motion_positions[step][index]) ||
              !std::isfinite(points.motion_radii[step][index]) ||
              points.motion_radii[step][index] < 0.0f) {
            throw std::invalid_argument("Direct Cycles particle motion contains an invalid position or radius");
          }
        }
      }
      validate_material_paths(points.material_paths, "points");
      validate_material_indices(points.material_paths,
                                points.point_material_indices,
                                points.positions.size(),
                                "point");
    }
    else if (item.family == GeometryFamily::Volume) {
      if (item.mesh || item.curves || item.points || !item.volume) {
        throw std::invalid_argument("Direct Cycles volume geometry requires only a VDB payload");
      }
      if (item.material_slot.empty() || !has_prefix(item.material_slot, "/mat/")) {
        throw std::invalid_argument(
            "Direct Cycles volume requires an explicit /mat material with a volume terminal");
      }

      const VolumeSnapshot &volume = *item.volume;
      if (volume.grids.empty()) {
        throw std::invalid_argument("Direct Cycles volume requires at least one VDB field");
      }
      /* Fields may have their own voxel size and placement -- a Pyro sim's velocity is usually
       * coarser than its density -- because Cycles samples every field through its own
       * transform. */
      std::unordered_set<VolumeGridSemantic> semantics;
      std::unordered_set<std::string> names;
      for (const VolumeGridSnapshot &entry : volume.grids) {
        const openvdb::GridBase::ConstPtr grid = volume_snapshot_grid(entry);
        if (!grid) {
          throw std::invalid_argument("Direct Cycles volume contains a null VDB grid");
        }
        if (entry.semantic != VolumeGridSemantic::Named &&
            !semantics.insert(entry.semantic).second)
        {
          throw std::invalid_argument("Direct Cycles volume contains duplicate VDB semantics");
        }
        if (entry.name.empty() || !names.insert(entry.name).second) {
          throw std::invalid_argument("Direct Cycles volume field '" + entry.name +
                                      "' is empty or appears more than once");
        }
        if (entry.semantic == VolumeGridSemantic::Named) {
          if (volume_semantic_for_name(entry.name)) {
            throw std::invalid_argument("Direct Cycles named volume field '" + entry.name +
                                        "' shadows a standard field");
          }
        }
        else if (entry.name != volume_grid_name(entry.semantic)) {
          throw std::invalid_argument("Direct Cycles volume grid name is not a supported canonical name");
        }
        if (grid->getName() != entry.name) {
          throw std::invalid_argument("Direct Cycles volume grid name does not match its field");
        }
        if (!is_valid_volume_grid_type(entry.semantic, *grid)) {
          throw std::invalid_argument("Direct Cycles volume field '" + entry.name +
                                      "' has a value type Cycles cannot render");
        }
        if (!grid->transform().isLinear()) {
          throw std::invalid_argument(
              "Direct Cycles volume rejects non-affine or frustum VDB transforms");
        }
      }
      const int velocity_components =
          int(semantics.count(VolumeGridSemantic::VelocityX)) +
          int(semantics.count(VolumeGridSemantic::VelocityY)) +
          int(semantics.count(VolumeGridSemantic::VelocityZ));
      if (velocity_components != 0 && velocity_components != 3) {
        throw std::invalid_argument(
            "Direct Cycles volume requires all three velocity_x/y/z scalar grids");
      }
      if (velocity_components && semantics.count(VolumeGridSemantic::Velocity)) {
        throw std::invalid_argument(
            "Direct Cycles volume cannot mix vector and split scalar velocity grids");
      }
    }
    else {
      throw std::invalid_argument(
          "Direct Cycles snapshot supports mesh, curves, points, and volumes only");
    }
  }
  for (const ObjectSnapshot &object : objects) {
    require_obj_source(object.source_path, "object instance");
    if (geometry_ids.find(object.geometry_id) == geometry_ids.end()) {
      throw std::invalid_argument(
          "Direct Cycles object instance references missing shared geometry: " +
          object.geometry_id);
    }
    require_finite_transform(object.object_to_world, "object instance");
    for (const TransformSnapshot &motion_transform : object.motion) {
      require_finite_transform(motion_transform, "object motion");
    }
    if (object.pass_id < 0 || object.pass_id > 32767 || object.receiver_light_set > 63) {
      throw std::invalid_argument(
          "Direct Cycles object pass ID must be in [0, 32767] and receiver light set in [0, 63]");
    }
  }
  if (render.motion_blur) {
    if (!std::isfinite(render.shutter_open) || !std::isfinite(render.shutter_close) ||
        render.motion_samples < 3 || render.motion_samples > 9 ||
        (render.motion_samples % 2) == 0)
    {
      throw std::invalid_argument(
          "Direct Cycles motion samples must be an odd integer from 3 through 9 with finite shutters");
    }
    if (render.shutter_close <= render.shutter_open) {
      throw std::invalid_argument("Direct Cycles motion blur shutter close must be after shutter open");
    }
  }
  for (const MaterialSnapshot &material : materials) {
    if (!has_prefix(material.source_path, "/mat/") || material.output_node_type.empty()) {
      throw std::invalid_argument(
          "Direct Cycles materials require a /mat source and output node type");
    }
    if (!is_finite(material.base_color) || !std::isfinite(material.metallic) ||
        !std::isfinite(material.roughness) || material.metallic < 0.0f ||
        material.metallic > 1.0f || material.roughness < 0.0f || material.roughness > 1.0f)
    {
      throw std::invalid_argument("Direct Cycles material values must be finite and normalized");
    }
    if (material.graph) {
      validate_material_graph(material);
    }
  }
  for (const GeometrySnapshot &item : geometry) {
    if (item.family != GeometryFamily::Volume) {
      continue;
    }
    const auto material = std::find_if(materials.begin(),
                                       materials.end(),
                                       [&item](const MaterialSnapshot &candidate) {
                                         return candidate.source_path == item.material_slot;
                                       });
    if (material == materials.end() || !material->graph || !material->graph->volume) {
      throw std::invalid_argument(
          "Volume " + item.source_path + " uses material " + item.material_slot +
          ", which has no volume shader connected to its Cycles output.");
    }
  }
  if (camera) {
    require_obj_source(camera->source_path, "camera");
    require_finite_transform(camera->camera_to_world, "camera");
    if (camera->projection == CameraProjection::Perspective) {
      if (!std::isfinite(camera->fov_radians) || camera->fov_radians <= 0.0f ||
          camera->fov_radians >= 3.14159265359f)
      {
        throw std::invalid_argument("Direct Cycles camera field of view is invalid");
      }
    }
    else if (camera->projection == CameraProjection::Orthographic) {
      if (!std::isfinite(camera->orthographic_width) || camera->orthographic_width <= 0.0f) {
        throw std::invalid_argument("Direct Cycles orthographic camera width is invalid");
      }
    }
    else {
      throw std::invalid_argument("Direct Cycles camera projection is unsupported");
    }
    if (!std::isfinite(camera->near_clip) || !std::isfinite(camera->far_clip) ||
        camera->near_clip <= 0.0f || camera->far_clip <= camera->near_clip)
    {
      throw std::invalid_argument("Direct Cycles camera clipping range is invalid");
    }
    if (!std::isfinite(camera->focal_distance) || camera->focal_distance <= 0.0f ||
        !std::isfinite(camera->aperture_size) || camera->aperture_size < 0.0f)
    {
      throw std::invalid_argument("Direct Cycles camera depth-of-field settings are invalid");
    }
    for (const TransformSnapshot &motion_transform : camera->motion) {
      require_finite_transform(motion_transform, "camera motion");
    }
    if (render.motion_blur && !camera->motion.empty() &&
        camera->motion.size() != static_cast<size_t>(render.motion_samples))
    {
      throw std::invalid_argument(
          "Direct Cycles camera motion samples must match the enabled motion sample count");
    }
  }
  for (const LightSnapshot &light : lights) {
    require_obj_source(light.source_path, "light");
    require_finite_transform(light.light_to_world, "light");
    if (!is_finite(light.color) || !std::isfinite(light.intensity) || light.intensity < 0.0f ||
        !std::isfinite(light.radius) || light.radius < 0.0f || !std::isfinite(light.size_u) ||
        !std::isfinite(light.size_v) || !std::isfinite(light.angle) ||
        !std::isfinite(light.smooth))
    {
      throw std::invalid_argument("Direct Cycles light values are invalid");
    }
    if (light.light_set > 63 || light.pass_id < 0 || light.pass_id > 32767) {
      throw std::invalid_argument(
          "Direct Cycles light pass ID must be in [0, 32767] and light link set in [0, 63]");
    }
    switch (light.family) {
      case LightFamily::Point:
        break;
      case LightFamily::Sun:
        if (light.angle < 0.0f || light.angle >= 3.14159265359f) {
          throw std::invalid_argument("Direct Cycles sun angle is invalid");
        }
        break;
      case LightFamily::Area:
        if (light.size_u <= 0.0f || light.size_v <= 0.0f) {
          throw std::invalid_argument("Direct Cycles area light dimensions must be positive");
        }
        break;
      case LightFamily::Spot:
        if (light.angle <= 0.0f || light.angle >= 3.14159265359f || light.smooth < 0.0f ||
            light.smooth > 1.0f)
        {
          throw std::invalid_argument("Direct Cycles spot light cone controls are invalid");
        }
        break;
    }
  }
  if (environment) {
    require_obj_source(environment->source_path, "environment");
    if (!is_finite(environment->color) || !std::isfinite(environment->strength) ||
        environment->strength < 0.0f)
    {
      throw std::invalid_argument("Direct Cycles environment values are invalid");
    }
  }
  if (render.width <= 0 || render.height <= 0 || render.samples <= 0) {
    throw std::invalid_argument("Direct Cycles render dimensions and samples must be positive");
  }
  if (!std::isfinite(render.time_limit) || render.time_limit < 0.0) {
    throw std::invalid_argument("Direct Cycles time limit must be finite and non-negative");
  }
  if (!std::isfinite(render.adaptive_threshold) || render.adaptive_threshold < 0.0f ||
      render.adaptive_threshold > 1.0f ||
      (render.use_adaptive_sampling && render.adaptive_threshold <= 0.0f))
  {
    throw std::invalid_argument(
        "Direct Cycles adaptive threshold must be finite in (0, 1] when enabled");
  }
  if (render.adaptive_min_samples < 0) {
    throw std::invalid_argument("Direct Cycles adaptive minimum samples must be non-negative");
  }
  if (render.max_bounces < 0 || render.max_diffuse_bounces < 0 ||
      render.max_glossy_bounces < 0 || render.max_transmission_bounces < 0 ||
      render.max_volume_bounces < 0 || render.transparent_max_bounces < 0)
  {
    throw std::invalid_argument("Direct Cycles light-path bounce limits must be non-negative");
  }
  if (!std::isfinite(render.frames_per_second) || render.frames_per_second <= 0.0f) {
    throw std::invalid_argument("Direct Cycles frame rate must be finite and positive");
  }
  if (!std::isfinite(render.volume_step_rate) || render.volume_step_rate < 0.01f ||
      render.volume_step_rate > 100.0f || render.volume_max_steps < 2 ||
      render.volume_max_steps > 65536)
  {
    throw std::invalid_argument(
        "Direct Cycles volume step rate must be in [0.01, 100] and max steps in [2, 65536]");
  }
  if (!std::isfinite(render.exposure) || render.exposure <= 0.0f || render.exposure > 65536.0f) {
    throw std::invalid_argument("Direct Cycles exposure multiplier must be finite in (0, 65536]");
  }
  if (!std::isfinite(render.sample_clamp_direct) || render.sample_clamp_direct < 0.0f ||
      !std::isfinite(render.sample_clamp_indirect) || render.sample_clamp_indirect < 0.0f)
  {
    throw std::invalid_argument(
        "Direct Cycles sample clamps must be finite and non-negative (0 disables)");
  }
  static const std::unordered_set<std::string> supported_pixel_filters = {
      "box", "gaussian", "blackman_harris"};
  if (supported_pixel_filters.find(render.pixel_filter) == supported_pixel_filters.end()) {
    throw std::invalid_argument("Direct Cycles pixel filter is unsupported: " +
                                render.pixel_filter);
  }
  if (!std::isfinite(render.pixel_filter_width) || render.pixel_filter_width < 0.01f ||
      render.pixel_filter_width > 10.0f)
  {
    throw std::invalid_argument("Direct Cycles pixel filter width must be in [0.01, 10] pixels");
  }
  if (render.seed < 0) {
    throw std::invalid_argument("Direct Cycles sampling seed must be non-negative");
  }
  static const std::unordered_set<std::string> supported_exr_compressions = {
      "zip", "piz", "dwab", "none"};
  if (supported_exr_compressions.find(render.exr_compression) ==
      supported_exr_compressions.end())
  {
    throw std::invalid_argument("Direct Cycles EXR compression is unsupported: " +
                                render.exr_compression);
  }
  static const std::unordered_set<std::string> supported_aovs = {
      "combined",
      "depth",
      "normal",
      "position",
      "object_id",
      "uv",
      "motion",
      "mist",
      "diffuse_color",
      "diffuse_direct",
      "diffuse_indirect",
      "glossy_direct",
      "glossy_indirect",
      "transmission_direct",
      "transmission_indirect",
      "emission",
      "background",
      "volume_direct",
      "volume_indirect",
      "denoising_normal",
      "denoising_albedo",
      "denoising_depth",
      "sample_count"};
  std::unordered_set<std::string> unique_aovs;
  if (render.aovs.empty()) {
    throw std::invalid_argument("Direct Cycles requires at least one render AOV");
  }
  for (const std::string &aov : render.aovs) {
    /* Cryptomatte is a grammar rather than a list, so the set above does not carry its tokens:
     * listing them by hand is exactly what used to cap the depth at whatever someone had
     * typed out. */
    CryptomatteAovLayer cryptomatte;
    if (parse_cryptomatte_aov(aov, &cryptomatte)) {
      if (cryptomatte.layer >= kMaxCryptomatteDepth) {
        throw std::invalid_argument("Direct Cycles Cryptomatte layer is past the maximum depth "
                                    "of " +
                                    std::to_string(kMaxCryptomatteDepth) + ": " + aov);
      }
    }
    else if (supported_aovs.find(aov) == supported_aovs.end()) {
      throw std::invalid_argument("Direct Cycles render AOV is unsupported: " + aov);
    }
    if (!unique_aovs.insert(aov).second) {
      throw std::invalid_argument("Direct Cycles render AOV is duplicated: " + aov);
    }
  }
  if (unique_aovs.find(render.display_aov) == unique_aovs.end()) {
    throw std::invalid_argument(
        "Direct Cycles display AOV must be one of the explicitly enabled render AOVs");
  }
  if (unique_aovs.find("mist") != unique_aovs.end()) {
    /* A non-positive depth zeroes Film's mist_inv_depth and a non-positive falloff exponent makes
     * powf() constant; either renders a uniform pass that carries no depth information. */
    if (!std::isfinite(render.mist_start) || !std::isfinite(render.mist_depth) ||
        !std::isfinite(render.mist_falloff) || render.mist_start < 0.0f ||
        render.mist_depth <= 0.0f || render.mist_falloff <= 0.0f)
    {
      throw std::invalid_argument(
          "Direct Cycles mist range requires a finite start at or past zero with a positive depth "
          "and falloff");
    }
  }
  /* Cryptomatte depth is not a setting of its own: it is the set of layer tokens enabled
   * here. Cycles holds one `Film::cryptomatte_depth` for all the enabled types and its kernel
   * steps `depth * 4` floats per type when writing them, so the layers must run contiguously
   * from the first and be equal in number across the types. A ragged set would leave the pass
   * offsets Cycles hands out pointing at layers that were never created.
   *
   * The old rule here demanded exactly two layers per type. That was guarding a real hazard --
   * the depth was hardcoded to 2 below, so any other count made the snapshot and Film
   * disagree -- and deriving the depth from these same tokens removes the hazard by
   * construction. Depth one is legal now; there was never a principle that accepted two and
   * refused one. */
  std::map<std::string, std::set<int>> cryptomatte_layers;
  for (const std::string &aov : unique_aovs) {
    CryptomatteAovLayer parsed;
    if (parse_cryptomatte_aov(aov, &parsed)) {
      cryptomatte_layers[parsed.type].insert(parsed.layer);
    }
  }
  for (const auto &entry : cryptomatte_layers) {
    for (int layer = 0; layer < static_cast<int>(entry.second.size()); ++layer) {
      if (entry.second.find(layer) == entry.second.end()) {
        throw std::invalid_argument("Direct Cycles Cryptomatte layers must run from '" +
                                    cryptomatte_aov_token(entry.first, 0) +
                                    "' upwards without gaps, but '" +
                                    cryptomatte_aov_token(entry.first, layer) + "' is missing");
      }
    }
    if (entry.second.size() != cryptomatte_layers.begin()->second.size()) {
      throw std::invalid_argument(
          "Direct Cycles Cryptomatte depth is one setting shared by every type, so '" +
          cryptomatte_aov_token(entry.first, 0) + "' must enable as many layers as '" +
          cryptomatte_aov_token(cryptomatte_layers.begin()->first, 0) + "'");
    }
  }
  if (render.region.enabled) {
    if (render.region.x < 0 || render.region.y < 0 || render.region.width <= 0 ||
        render.region.height <= 0 || render.region.x > render.width - render.region.width ||
        render.region.y > render.height - render.region.height)
    {
      throw std::invalid_argument(
          "Direct Cycles render region must be a positive rectangle within the render image");
    }
  }
  if (unique_aovs.find("combined") == unique_aovs.end()) {
    throw std::invalid_argument("Direct Cycles final output requires the combined AOV");
  }
  static const std::unordered_set<std::string> supported_bit_depths = {"half", "float"};
  std::unordered_set<std::string> overridden_aovs;
  std::vector<std::string> separate_paths;
  for (const AovOutputSnapshot &output : render.aov_outputs) {
    if (unique_aovs.find(output.aov) == unique_aovs.end()) {
      throw std::invalid_argument(
          "Direct Cycles per-AOV output names an AOV that is not enabled: " + output.aov);
    }
    if (!overridden_aovs.insert(output.aov).second) {
      throw std::invalid_argument("Direct Cycles per-AOV output is duplicated: " + output.aov);
    }
    if (!output.bit_depth.empty() &&
        supported_bit_depths.find(output.bit_depth) == supported_bit_depths.end())
    {
      throw std::invalid_argument("Direct Cycles per-AOV bit depth is unsupported: " +
                                  output.bit_depth);
    }
    if (!output.compression.empty() &&
        supported_exr_compressions.find(output.compression) == supported_exr_compressions.end())
    {
      throw std::invalid_argument("Direct Cycles per-AOV EXR compression is unsupported: " +
                                  output.compression);
    }
    if (!output.separate_file) {
      if (!output.output_path.empty()) {
        throw std::invalid_argument(
            "Direct Cycles per-AOV output path is set without enabling the separate layer: " +
            output.aov);
      }
      continue;
    }
    /* A separate layer is a file the renderer must be able to name before it renders. An empty
     * or non-EXR path would only fail once the pixels already exist. */
    if (!has_exr_suffix(output.output_path)) {
      throw std::invalid_argument(
          "Direct Cycles per-AOV separate layer requires an explicit .exr output path: " +
          output.aov);
    }
    const std::string separate_path_key = output_path_comparison_key(output.output_path);
    if (output_paths_equal(separate_path_key, output_path_comparison_key(render.output_path))) {
      throw std::invalid_argument(
          "Direct Cycles per-AOV separate layer must not overwrite the main output: " +
          output.aov);
    }
    if (std::any_of(separate_paths.begin(), separate_paths.end(), [&](const std::string &previous) {
          return output_paths_equal(separate_path_key, previous);
        })) {
      throw std::invalid_argument("Direct Cycles per-AOV separate layers share an output path: " +
                                  output.output_path);
    }
    separate_paths.push_back(separate_path_key);
  }
}


namespace {

const MaterialInputSnapshot *find_material_input(const MaterialNodeSnapshot &node,
                                                 const char *socket)
{
  for (const MaterialInputSnapshot &input : node.inputs) {
    if (input.socket == socket) {
      return &input;
    }
  }
  return nullptr;
}

float material_float_input(const MaterialNodeSnapshot &node, const char *socket, float fallback)
{
  const MaterialInputSnapshot *input = find_material_input(node, socket);
  const float *value = input ? std::get_if<float>(&input->value) : nullptr;
  return value ? *value : fallback;
}

std::string material_string_input(const MaterialNodeSnapshot &node,
                                  const char *socket,
                                  const char *fallback)
{
  const MaterialInputSnapshot *input = find_material_input(node, socket);
  const std::string *value = input ? std::get_if<std::string>(&input->value) : nullptr;
  return value ? *value : std::string(fallback);
}

}  // namespace

std::vector<std::string> volume_fields_read_by_material(const MaterialSnapshot &material)
{
  std::vector<std::string> fields;
  if (!material.graph) {
    return fields;
  }
  const auto add = [&fields](const std::string &name) {
    if (!name.empty() && std::find(fields.begin(), fields.end(), name) == fields.end()) {
      fields.push_back(name);
    }
  };
  const MaterialGraphSnapshot &graph = *material.graph;
  const auto linked_input = [&graph](const MaterialNodeSnapshot &node, const char *label) {
    return std::any_of(graph.edges.begin(), graph.edges.end(), [&](const MaterialEdgeSnapshot &e) {
      return e.target_node_id == node.node_id && e.target_socket == label;
    });
  };
  for (const MaterialNodeSnapshot &node : graph.nodes) {
    if (node.cycles_node_type == "principled_volume") {
      /* Defaults match PrincipledVolumeNode's constructor and socket defaults. */
      if (linked_input(node, "Density") || material_float_input(node, "density", 1.0f) > 0.0f) {
        add(material_string_input(node, "density_attribute", "density"));
        add(material_string_input(node, "color_attribute", ""));
      }
      if (linked_input(node, "Blackbody Intensity") ||
          material_float_input(node, "blackbody_intensity", 0.0f) > 0.0f)
      {
        add(material_string_input(node, "temperature_attribute", "temperature"));
      }
    }
    else if (node.cycles_node_type == "attribute") {
      const bool used = std::any_of(
          graph.edges.begin(), graph.edges.end(), [&node](const MaterialEdgeSnapshot &e) {
            return e.source_node_id == node.node_id;
          });
      if (used) {
        add(material_string_input(node, "attribute", ""));
      }
    }
    else if (node.cycles_node_type == "volume_info") {
      static const std::pair<const char *, const char *> outputs[] = {
          {"Color", "color"}, {"Density", "density"}, {"Flame", "flame"},
          {"Temperature", "temperature"}};
      for (const auto &[label, field] : outputs) {
        const bool used = std::any_of(
            graph.edges.begin(), graph.edges.end(), [&](const MaterialEdgeSnapshot &e) {
              return e.source_node_id == node.node_id && e.source_socket == label;
            });
        if (used) {
          add(field);
        }
      }
    }
  }
  return fields;
}

std::vector<std::string> missing_volume_field_notices(const std::string &source_path,
                                                      const VolumeSnapshot &volume,
                                                      const MaterialSnapshot &material)
{
  std::vector<std::string> notices;
  for (const std::string &field : volume_fields_read_by_material(material)) {
    const std::optional<VolumeGridSemantic> semantic = volume_semantic_for_name(field);
    const bool present = std::any_of(
        volume.grids.begin(), volume.grids.end(), [&](const VolumeGridSnapshot &grid) {
          return grid.name == field || (semantic && grid.semantic == *semantic);
        });
    if (!present) {
      notices.push_back(source_path + " has no '" + field + "' field that material " +
                        material.source_path + " reads; it renders as zero");
    }
  }
  return notices;
}

}  // namespace ccl::houdini
