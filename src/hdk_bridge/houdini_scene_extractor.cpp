/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/houdini_scene_extractor.h"

#include "houdini/houdini_material_extractor.h"
#include "houdini/houdini_scene_extraction_contract.h"
#include "houdini/material_graph_contract.h"
#include "houdini/packed_instance_contract.h"
#include "houdini/volume_snapshot_openvdb.h"

#include <filesystem>

#include <CH/CH_Manager.h>
#include <GA/GA_Handle.h>
#include <GA/GA_Iterator.h>
#include <GA/GA_Primitive.h>
#include <GEO/GEO_Convex.h>
#include <GEO/GEO_Curve.h>
#include <GEO/GEO_PrimNURBCurve.h>
#include <GEO/GEO_PrimPoly.h>
#include <GEO/GEO_PrimRBezCurve.h>
#include <GEO/GEO_PrimVDB.h>
#include <GEO/GEO_PrimVolume.h>
#include <GU/GU_Detail.h>
#include <GU/GU_DetailHandle.h>
#include <GU/GU_PrimPacked.h>
#include <GU/GU_PrimVDB.h>
#include <OBJ/OBJ_Camera.h>
#include <OBJ/OBJ_Light.h>
#include <OBJ/OBJ_Node.h>
#include <OP/OP_Context.h>
#include <OP/OP_Director.h>
#include <OP/OP_Operator.h>
#include <SOP/SOP_Node.h>
#include <UT/UT_Interrupt.h>
#include <UT/UT_Matrix4.h>

#include <openvdb/tools/GridTransformer.h>

#include <array>
#include <cmath>
#include <algorithm>
#include <optional>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>

namespace ccl::houdini {
namespace {

void reject_stage_path(const std::string &path, const char *role)
{
  if (path == "/stage" || path.rfind("/stage/", 0) == 0) {
    throw std::invalid_argument(std::string("Direct Cycles ") + role +
                                " must not reference /stage");
  }
}

OP_Node *find_required_node(const std::string &path, const char *role)
{
  if (path.empty()) {
    throw std::invalid_argument(std::string("Direct Cycles ") + role + " path is empty");
  }
  reject_stage_path(path, role);
  OP_Node *node = OPgetDirector()->findNode(path.c_str());
  if (!node) {
    throw std::invalid_argument(std::string("Direct Cycles could not find ") + role + " at " +
                                path);
  }
  return node;
}

OP_Node *find_optional_node(const std::string &path, const char *role)
{
  /* Tolerant twin of find_required_node(). Re-extraction after the artist deleted a node
   * must read "no longer in the scene" rather than fail: a dangling reference is the
   * normal shape of a deletion, because the ROP's light/environment parms are whitespace
   * strings that deleting a node never edits. A malformed reference still fails closed. */
  if (path.empty()) {
    return nullptr;
  }
  reject_stage_path(path, role);
  return OPgetDirector()->findNode(path.c_str());
}

TransformSnapshot snapshot_transform(OBJ_Node &object, OP_Context &context)
{
  UT_DMatrix4 matrix;
  if (!object.getLocalToWorldTransform(context, matrix)) {
    throw std::runtime_error("Direct Cycles could not evaluate the OBJ hierarchy transform");
  }

  TransformSnapshot result;
  for (unsigned row = 0; row < 4; ++row) {
    for (unsigned column = 0; column < 4; ++column) {
      const double value = matrix(row, column);
      if (!std::isfinite(value)) {
        throw std::runtime_error("Direct Cycles OBJ hierarchy transform is not finite");
      }
      result.matrix[row * 4 + column] = static_cast<float>(value);
    }
  }
  return result;
}

TransformSnapshot snapshot_packed_transform(const GU_PrimPacked &primitive)
{
  UT_DMatrix4 matrix;
  primitive.getFullTransform4(matrix);

  TransformSnapshot result;
  for (unsigned row = 0; row < 4; ++row) {
    for (unsigned column = 0; column < 4; ++column) {
      const double value = matrix(row, column);
      if (!std::isfinite(value)) {
        throw std::runtime_error("Direct Cycles packed primitive full transform is not finite");
      }
      result.matrix[row * 4 + column] = static_cast<float>(value);
    }
  }
  return result;
}

struct PackedPrototypeDetail {
  GU_ConstDetailHandle handle;
  std::string display_sop_path;
  std::string render_sop_path;
  std::vector<std::string> primitive_material_paths;
};

std::vector<std::string> packed_prototype_primitive_material_paths(const GU_Detail &detail)
{
  std::vector<std::string> material_paths;
  const GA_ROHandleS primitive_material = detail.findMaterialAttribute(GA_ATTRIB_PRIMITIVE);
  material_paths.reserve(detail.getNumPrimitives());
  for (GA_Iterator it(detail.getPrimitiveRange()); !it.atEnd(); ++it) {
    if (!dynamic_cast<const GEO_PrimPoly *>(detail.getPrimitive(*it))) {
      throw std::invalid_argument(
          "Direct Cycles packed prototype must contain only supported polygon mesh primitives");
    }
    material_paths.push_back(
        primitive_material.isValid() ? primitive_material.get(*it).toStdString() : "");
  }
  if (material_paths.empty()) {
    throw std::invalid_argument(
        "Direct Cycles packed primitive prototype has no mesh primitive material signature");
  }
  return material_paths;
}

std::string object_material_path(OBJ_Node &object, const double time_seconds)
{
  UT_String value;
  object.evalString(value, "shop_materialpath", 0, time_seconds);
  return value.toStdString();
}

int optional_int_parameter(OP_Node &node,
                           const char *name,
                           const double time_seconds,
                           const int default_value,
                           const int minimum,
                           const int maximum,
                           const char *label)
{
  if (!node.getParmPtr(name)) {
    return default_value;
  }
  const int value = node.evalInt(name, 0, time_seconds);
  if (value < minimum || value > maximum) {
    throw std::invalid_argument(std::string("Direct Cycles ") + label + " must be in [" +
                                std::to_string(minimum) + ", " + std::to_string(maximum) + "]");
  }
  return value;
}

std::string optional_string_parameter(OP_Node &node,
                                      const char *name,
                                      const double time_seconds)
{
  if (!node.getParmPtr(name)) {
    return {};
  }
  UT_String value;
  node.evalString(value, name, 0, time_seconds);
  return value.toStdString();
}

struct ObjectSubdivisionSettings {
  MeshSubdivisionScheme scheme = MeshSubdivisionScheme::None;
  int level = 2;
};

bool operator==(const ObjectSubdivisionSettings &left, const ObjectSubdivisionSettings &right)
{
  return left.scheme == right.scheme && left.level == right.level;
}

ObjectSubdivisionSettings object_subdivision_settings(OP_Node &node, const double time_seconds)
{
  const std::string scheme = optional_string_parameter(node, "cycles_subdivision_scheme", time_seconds);
  ObjectSubdivisionSettings result;
  result.level = optional_int_parameter(
      node, "cycles_subdivision_level", time_seconds, 2, 1, 6, "subdivision level");
  if (scheme.empty() || scheme == "none") {
    return result;
  }
  if (scheme == "catmullClark") {
    result.scheme = MeshSubdivisionScheme::CatmullClark;
    return result;
  }
  if (scheme == "bilinear") {
    result.scheme = MeshSubdivisionScheme::Bilinear;
    return result;
  }
  throw std::invalid_argument(
      "Direct Cycles subdivision scheme must be none, catmullClark, or bilinear");
}

int material_slot(std::vector<std::string> &material_paths,
                  std::unordered_map<std::string, int> &indices_by_path,
                  const std::string &material_path)
{
  const auto existing = indices_by_path.find(material_path);
  if (existing != indices_by_path.end()) {
    return existing->second;
  }
  const int index = static_cast<int>(material_paths.size());
  material_paths.push_back(material_path);
  indices_by_path.emplace(material_path, index);
  return index;
}

std::string assigned_material_path(const GA_ROHandleS &material_attribute,
                                  const GA_Offset element_offset,
                                  const std::string &fallback_material_path,
                                  const char *element_name)
{
  std::string material_path = fallback_material_path;
  if (material_attribute.isValid()) {
    const std::string assigned_path = material_attribute.get(element_offset).toStdString();
    if (!assigned_path.empty()) {
      material_path = assigned_path;
    }
  }
  if (material_path.empty()) {
    throw std::invalid_argument("Direct Cycles " + std::string(element_name) +
                                " has no shop_materialpath and its OBJ/ROP has no material fallback");
  }
  return material_path;
}

std::optional<float> point_attribute_value(const GA_ROHandleR &attribute,
                                           const GA_Offset point_offset)
{
  if (!attribute.isValid()) {
    return std::nullopt;
  }
  return static_cast<float>(attribute.get(point_offset));
}

LightFamily snapshot_light_family(OBJ_Light &light, const fpreal time_seconds)
{
  if (light.CONELIGHT(time_seconds)) {
    return LightFamily::Spot;
  }

  UT_String type;
  light.evalString(type, "light_type", 0, time_seconds);
  const std::string token = type.toStdString();
  if (token == "point" || token == "sphere") {
    return LightFamily::Point;
  }
  if (token == "distant" || token == "sun") {
    return LightFamily::Sun;
  }
  if (token == "grid") {
    return LightFamily::Area;
  }
  if (token == "line" || token == "disk" || token == "tube" || token == "geo")
  {
    throw std::invalid_argument(
        "Direct Cycles supports only rectangular grid area lights; Houdini light type '" +
        token + "' is unsupported");
  }
  throw std::invalid_argument("Direct Cycles does not support standard OBJ light type '" +
                              token + "'");
}

OP_Node &resolve_direct_light_source(OP_Node &reference,
                                     const bool environment_role,
                                     const fpreal time_seconds)
{
  const std::string operator_type = reference.getOperator()->getName().toStdString();
  const std::string child_name = resolve_direct_light_facade_child(
      operator_type,
      optional_string_parameter(reference, "light_mode", time_seconds),
      environment_role);
  if (child_name.empty()) {
    return reference;
  }
  for (int index = 0; index < reference.getNchildren(); ++index) {
    OP_Node *child = reference.getChild(index);
    if (child && child->getName().toStdString() == child_name) {
      return *child;
    }
  }
  throw std::invalid_argument("Direct Cycles Light facade " + reference.getFullPath().toStdString() +
                              " is missing internal renderer source '" + child_name + "'");
}

bool direct_light_is_renderable(OP_Node &reference,
                                OBJ_Node &source,
                                const fpreal time_seconds,
                                const bool respect_display_visibility)
{
  const bool source_visible = source.isObjectRenderable(time_seconds) &&
                              (!respect_display_visibility ||
                               source.getObjectDisplay(time_seconds));
  if (&reference == &source) {
    return source_visible;
  }
  OBJ_Node *facade = reference.castToOBJNode();
  if (!facade) {
    throw std::invalid_argument("Direct Cycles Light facade is not an OBJ node: " +
                                reference.getFullPath().toStdString());
  }
  /* A Cycles Light facade is a subnet with no geometry of its own, so Houdini never
   * reports it as renderable; requiring that silently disabled every dome. The
   * internal source carries the facade's Enabled toggle, so only the facade's display
   * state is consulted here. */
  return source_visible &&
         (!respect_display_visibility || facade->getObjectDisplay(time_seconds));
}

LightSnapshot snapshot_light(const std::string &light_path,
                             const fpreal time_seconds,
                             OP_Context &context,
                             const bool respect_display_visibility)
{
  OP_Node *light_reference = find_required_node(light_path, "light");
  OP_Node &light_node = resolve_direct_light_source(*light_reference, false, time_seconds);
  OBJ_Node *light_object = light_node.castToOBJNode();
  OBJ_Light *light = light_object ? light_object->castToOBJLight() : nullptr;
  if (!light) {
    throw std::invalid_argument(
        "Direct Cycles light path does not resolve to a standard OBJ light: " + light_path);
  }

  LightSnapshot result{light_path};
  result.enabled = direct_light_is_renderable(
      *light_reference, *light_object, time_seconds, respect_display_visibility);
  result.family = snapshot_light_family(*light, time_seconds);
  result.light_to_world = snapshot_transform(*light, context);
  fpreal red = 1.0, green = 1.0, blue = 1.0;
  light->getLightColor(red, green, blue, time_seconds);
  result.color = {static_cast<float>(red), static_cast<float>(green), static_cast<float>(blue)};
  const double intensity = light->evalFloat("light_intensity", 0, time_seconds) *
                           std::exp2(light->evalFloat("light_exposure", 0, time_seconds));
  result.intensity = static_cast<float>(intensity);
  result.normalize = optional_int_parameter(
      light_node, "normalizearea", time_seconds, 1, 0, 1, "light normalization") != 0;
  result.radius = static_cast<float>(light->AREASIZE(time_seconds));
  result.light_group = optional_string_parameter(
      light_node, "cycles_light_group", time_seconds);
  result.light_set = static_cast<unsigned int>(optional_int_parameter(
      light_node, "cycles_light_set", time_seconds, 0, 0, 63, "light link set"));
  result.pass_id = optional_int_parameter(light_node,
                                          "cycles_light_object_id",
                                          time_seconds,
                                          0,
                                          0,
                                          32767,
                                          "light object pass ID");
  if (result.family == LightFamily::Area) {
    result.size_u = static_cast<float>(light->evalFloat("areasize", 0, time_seconds));
    result.size_v = static_cast<float>(light->evalFloat("areasize", 1, time_seconds));
    if (!std::isfinite(result.size_u) || !std::isfinite(result.size_v) || result.size_u <= 0.0f ||
        result.size_v <= 0.0f)
    {
      throw std::invalid_argument(
          "Direct Cycles rectangular grid light requires finite positive Houdini areasize U and V");
    }
  }
  else if (result.family == LightFamily::Sun) {
    const float sun_angle_degrees = static_cast<float>(
        light->evalFloat("vm_envangle", 0, time_seconds));
    result.angle = sun_angle_degrees * 0.01745329251994329577f;
    if (!std::isfinite(result.angle) || result.angle < 0.0f || result.angle >= 3.14159265359f) {
      throw std::invalid_argument(
          "Direct Cycles distant/sun light requires a Houdini vm_envangle in [0, 180) degrees");
    }
  }
  else if (result.family == LightFamily::Spot) {
    const float cone_angle_degrees = static_cast<float>(light->CONEANGLE(time_seconds));
    result.angle = cone_angle_degrees * 0.01745329251994329577f;
    result.smooth = cone_angle_degrees > 0.0f ?
                        std::clamp(static_cast<float>(light->CONEDELTA(time_seconds)) /
                                       cone_angle_degrees,
                                   0.0f,
                                   1.0f) :
                        0.0f;
  }
  return result;
}

GeometryFamily classify_detail_geometry(const GU_Detail &detail)
{
  if (detail.getNumPrimitives() == 0) {
    if (detail.getNumPoints() == 0) {
      throw std::invalid_argument("Direct Cycles point-only render SOP produced no points");
    }
    return GeometryFamily::Points;
  }

  bool has_closed_polygons = false;
  bool has_open_polygons = false;
  bool has_volume = false;
  for (GA_Iterator it(detail.getPrimitiveRange()); !it.atEnd(); ++it) {
    const GA_Primitive *primitive = detail.getPrimitive(*it);
    if (dynamic_cast<const GEO_PrimVDB *>(primitive) ||
        dynamic_cast<const GEO_PrimVolume *>(primitive)) {
      has_volume = true;
      continue;
    }
    if (has_volume) {
      throw std::invalid_argument(
          "Direct Cycles does not support mixed volume and non-volume primitives in one render SOP");
    }
    if (dynamic_cast<const GEO_PrimNURBCurve *>(primitive)) {
      throw std::invalid_argument(
          "Direct Cycles does not support NURBS curves; convert them to linear open polygons");
    }
    if (dynamic_cast<const GEO_PrimRBezCurve *>(primitive)) {
      throw std::invalid_argument(
          "Direct Cycles does not support Bezier curves; convert them to linear open polygons");
    }
    if (const auto *curve = dynamic_cast<const GEO_Curve *>(primitive)) {
      throw std::invalid_argument(
          curve->isClosed() ?
              "Direct Cycles does not support periodic curves; convert them to linear open polygons" :
              "Direct Cycles does not support nonlinear curves; convert them to linear open polygons");
    }
    const auto *polygon = dynamic_cast<const GEO_PrimPoly *>(primitive);
    if (!polygon) {
      throw std::invalid_argument(
          "Direct Cycles supports only polygon meshes, linear open polygon curves, or point-only details");
    }
    if (polygon->isClosed()) {
      if (polygon->getVertexCount() < 3) {
        throw std::invalid_argument("Direct Cycles mesh polygons require at least 3 vertices");
      }
      has_closed_polygons = true;
    }
    else {
      if (polygon->getVertexCount() < 2) {
        throw std::invalid_argument("Direct Cycles linear curves require at least 2 vertices");
      }
      has_open_polygons = true;
    }
  }
  if (has_volume) {
    if (has_closed_polygons || has_open_polygons) {
      throw std::invalid_argument(
          "Direct Cycles does not support mixed volume and non-volume primitives in one render SOP");
    }
    return GeometryFamily::Volume;
  }
  if (has_closed_polygons && has_open_polygons) {
    throw std::invalid_argument(
        "Direct Cycles does not support mixed mesh and curve primitive families in one render SOP");
  }
  return has_open_polygons ? GeometryFamily::Curves : GeometryFamily::Mesh;
}

struct MotionDetailSignature {
  GeometryFamily family;
  std::vector<Float3> positions;
  std::vector<std::vector<GA_Index>> topology;
  std::vector<std::string> primitive_materials;
  std::vector<std::string> point_materials;
  std::vector<std::string> vertex_materials;
  std::vector<unsigned char> primitive_visibility;
};

bool equal_float3(const Float3 &left, const Float3 &right)
{
  return left.x == right.x && left.y == right.y && left.z == right.z;
}

bool operator==(const MotionDetailSignature &left, const MotionDetailSignature &right)
{
  if (left.family != right.family || left.topology != right.topology ||
      left.primitive_materials != right.primitive_materials ||
      left.point_materials != right.point_materials ||
      left.vertex_materials != right.vertex_materials ||
      left.primitive_visibility != right.primitive_visibility ||
      left.positions.size() != right.positions.size())
  {
    return false;
  }
  for (size_t index = 0; index < left.positions.size(); ++index) {
    if (!equal_float3(left.positions[index], right.positions[index])) {
      return false;
    }
  }
  return true;
}

MotionDetailSignature motion_detail_signature(const GU_Detail &detail)
{
  MotionDetailSignature result;
  if (GU_PrimPacked::hasPackedPrimitives(detail)) {
    throw std::invalid_argument(
        "Direct Cycles transform motion does not support packed-local motion");
  }
  result.family = classify_detail_geometry(detail);
  if (result.family == GeometryFamily::Volume) {
    throw std::invalid_argument(
        "Direct Cycles transform motion does not support animated VDB render SOPs");
  }

  const GA_ROHandleS primitive_material = detail.findMaterialAttribute(GA_ATTRIB_PRIMITIVE);
  const GA_ROHandleS point_material = detail.findMaterialAttribute(GA_ATTRIB_POINT);
  const GA_ROHandleS vertex_material = detail.findMaterialAttribute(GA_ATTRIB_VERTEX);
  for (GA_Iterator it(detail.getPointRange()); !it.atEnd(); ++it) {
    const UT_Vector3 position = detail.getPos3(*it);
    if (!std::isfinite(position.x()) || !std::isfinite(position.y()) ||
        !std::isfinite(position.z()))
    {
      throw std::invalid_argument(
          "Direct Cycles transform motion render SOP contains a non-finite point");
    }
    result.positions.push_back({static_cast<float>(position.x()),
                                static_cast<float>(position.y()),
                                static_cast<float>(position.z())});
    result.point_materials.push_back(
        point_material.isValid() ? point_material.get(*it).toStdString() : "");
  }
  for (GA_Iterator it(detail.getPrimitiveRange()); !it.atEnd(); ++it) {
    const GA_Primitive *primitive = detail.getPrimitive(*it);
    std::vector<GA_Index> primitive_topology;
    primitive_topology.reserve(primitive->getVertexCount());
    for (GA_Size corner = 0; corner < primitive->getVertexCount(); ++corner) {
      const GA_Offset vertex_offset = primitive->getVertexOffset(corner);
      primitive_topology.push_back(detail.pointIndex(primitive->getPointOffset(corner)));
      result.vertex_materials.push_back(
          vertex_material.isValid() ? vertex_material.get(vertex_offset).toStdString() : "");
    }
    result.topology.push_back(std::move(primitive_topology));
    result.primitive_materials.push_back(
        primitive_material.isValid() ? primitive_material.get(*it).toStdString() : "");
    result.primitive_visibility.push_back(primitive->isVisible() == 0 ? 0u : 1u);
  }
  return result;
}

void validate_motion_request(const HoudiniSceneExtractionRequest &request)
{
  if (!request.motion_blur) {
    return;
  }
  if (!std::isfinite(request.shutter_open) || !std::isfinite(request.shutter_close) ||
      request.shutter_close <= request.shutter_open || request.motion_samples < 3 ||
      request.motion_samples > 9 || (request.motion_samples % 2) == 0)
  {
    throw std::invalid_argument(
        "Direct Cycles transform motion requires finite shutters and an odd motion sample count from 3 through 9");
  }
  if (std::fabs(request.shutter_open + request.shutter_close) > 1.0e-6) {
    throw std::invalid_argument(
        "Direct Cycles transform motion currently requires shutters symmetric about the center frame");
  }
}

std::vector<TransformSnapshot> snapshot_transform_motion(OBJ_Node &object,
                                                          const double center_frame,
                                                          const HoudiniSceneExtractionRequest &request,
                                                          const TransformSnapshot &center_transform)
{
  std::vector<TransformSnapshot> result;
  if (!request.motion_blur) {
    return result;
  }
  result.reserve(request.motion_samples);
  const int center_sample = request.motion_samples / 2;
  for (int sample = 0; sample < request.motion_samples; ++sample) {
    if (sample == center_sample) {
      result.push_back(center_transform);
      continue;
    }
    const double ratio = static_cast<double>(sample) /
                         static_cast<double>(request.motion_samples - 1);
    const double sample_frame = center_frame + request.shutter_open +
                                (request.shutter_close - request.shutter_open) * ratio;
    OP_Context sample_context(CHgetTimeFromFrame(sample_frame));
    result.push_back(snapshot_transform(object, sample_context));
  }
  return result;
}

std::string resolved_object_material_fallback(OBJ_Node &object,
                                              const double time_seconds,
                                              const std::string &rop_fallback)
{
  std::string fallback = object_material_path(object, time_seconds);
  if (fallback.empty()) {
    fallback = rop_fallback;
  }
  return fallback;
}

struct ExtractedVolume {
  VolumeSnapshot volume;
  std::string material_path;
};

ExtractedVolume snapshot_volume(const GU_Detail &detail,
                                const std::string &fallback_material_path,
                                UT_Interrupt *interrupt)
{
  ExtractedVolume result;
  const GA_ROHandleS primitive_material = detail.findMaterialAttribute(GA_ATTRIB_PRIMITIVE);
  const GA_ROHandleS primitive_name(detail.findPrimitiveAttribute("name"));
  GU_Detail converted_volumes;
  std::array<openvdb::FloatGrid::ConstPtr, 3> split_velocity;
  const exint primitive_count = detail.getNumPrimitives();
  exint primitive_index = 0;
  for (GA_Iterator it(detail.getPrimitiveRange()); !it.atEnd(); ++it, ++primitive_index) {
    if (interrupt && interrupt->opInterrupt(
                         primitive_count > 0 ? int(50 * primitive_index / primitive_count) : 0)) {
      throw std::runtime_error("Direct Cycles VDB snapshot was cancelled");
    }
    const GA_Primitive *primitive = detail.getPrimitive(*it);
    const auto *vdb = dynamic_cast<const GEO_PrimVDB *>(primitive);
    const auto *native_volume = dynamic_cast<const GEO_PrimVolume *>(primitive);
    if (!vdb && !native_volume) {
      throw std::invalid_argument(
          "Direct Cycles does not support mixed volume and non-volume primitives in one render SOP");
    }
    const std::string material_path =
        assigned_material_path(primitive_material, *it, fallback_material_path, "VDB primitive");
    if (result.material_path.empty()) result.material_path = material_path;
    if (result.material_path != material_path) {
      throw std::invalid_argument(
          "Direct Cycles VDB primitives in one render SOP must use one volume material");
    }
    if (native_volume) {
      const std::string native_name =
          primitive_name.isValid() ? primitive_name.get(*it).toStdString() : "";
      if (native_name.empty()) {
        throw std::invalid_argument("Direct Cycles native Houdini Volume requires a name attribute");
      }
      vdb = GU_PrimVDB::buildFromPrimVolume(
          converted_volumes, *native_volume, native_name.c_str());
      if (!vdb) {
        throw std::runtime_error("Direct Cycles could not convert native Houdini Volume to VDB");
      }
    }
    const openvdb::GridBase::ConstPtr grid = vdb->getGridPtr();
    const std::string grid_name = grid ? grid->getName() : "";
    if (grid_name.empty()) {
      throw std::invalid_argument(
          "Direct Cycles volume field has no name; name every VDB primitive (Name SOP)");
    }
    const std::optional<VolumeGridSemantic> semantic = volume_semantic_for_name(grid_name);
    if (!semantic) {
      /* Any other field is kept under its own name for shaders that read it. A value type
       * Cycles cannot sample (points, strings) is left out: no shader can read it either. */
      if (volume_grid_type_is_renderable(*grid)) {
        if (std::any_of(result.volume.grids.begin(), result.volume.grids.end(),
                        [&grid_name](const VolumeGridSnapshot &entry) {
                          return entry.name == grid_name;
                        }))
        {
          throw std::invalid_argument("Direct Cycles volume has two fields named '" + grid_name +
                                      "'");
        }
        volume_snapshot_add_named_grid(result.volume, grid_name, grid);
      }
      continue;
    }
    if (*semantic == VolumeGridSemantic::VelocityX ||
        *semantic == VolumeGridSemantic::VelocityY ||
        *semantic == VolumeGridSemantic::VelocityZ) {
      if (!grid || !grid->isType<openvdb::FloatGrid>()) {
        throw std::invalid_argument("Direct Cycles split velocity grid must be scalar float");
      }
      const size_t component = static_cast<size_t>(*semantic) -
                               static_cast<size_t>(VolumeGridSemantic::VelocityX);
      if (split_velocity[component]) {
        throw std::invalid_argument("Direct Cycles volume contains duplicate split velocity grids");
      }
      split_velocity[component] = openvdb::gridConstPtrCast<openvdb::FloatGrid>(grid);
    }
    else {
      volume_snapshot_add_grid(result.volume, *semantic, grid);
    }
  }
  const auto density = std::find_if(result.volume.grids.begin(), result.volume.grids.end(),
                                    [](const VolumeGridSnapshot &entry) {
                                      return entry.semantic == VolumeGridSemantic::Density;
                                    });
  const openvdb::GridBase::ConstPtr density_grid =
      density == result.volume.grids.end() ? nullptr : volume_snapshot_grid(*density);
  for (size_t component = 0; component < split_velocity.size(); ++component) {
    const openvdb::FloatGrid::ConstPtr &source = split_velocity[component];
    if (!source) continue;
    if (!density_grid) {
      throw std::invalid_argument("Direct Cycles split velocity requires a density grid");
    }
    openvdb::FloatGrid::ConstPtr aligned = source;
    if (source->transform() != density_grid->transform()) {
      auto resampled = openvdb::FloatGrid::create(source->background());
      resampled->setTransform(density_grid->transform().copy());
      openvdb::tools::resampleToMatch<openvdb::tools::BoxSampler>(*source, *resampled);
      aligned = resampled;
    }
    const VolumeGridSemantic semantic = static_cast<VolumeGridSemantic>(
        static_cast<size_t>(VolumeGridSemantic::VelocityX) + component);
    volume_snapshot_add_grid(result.volume, semantic, aligned);
  }
  return result;
}

MeshSnapshot snapshot_mesh(const GU_Detail &detail,
                           const std::string &fallback_material_path,
                           UT_Interrupt *interrupt,
                           const std::optional<std::string> &material_override_path = std::nullopt,
                           const ObjectSubdivisionSettings subdivision = {})
{
  MeshSnapshot mesh;
  mesh.subdivision_scheme = subdivision.scheme;
  mesh.subdivision_level = subdivision.level;
  const bool preserve_coarse_topology = subdivision.scheme != MeshSubdivisionScheme::None;
  std::unordered_map<std::string, int> material_indices;
  const GA_ROHandleS primitive_material = detail.findMaterialAttribute(GA_ATTRIB_PRIMITIVE);
  const GA_ROHandleV3 vertex_normal(detail.findVertexAttribute("N"));
  const GA_ROHandleV3 point_normal(detail.findPointAttribute("N"));
  const GA_ROHandleV3 vertex_uv(detail.findVertexAttribute("uv"));
  const GA_ROHandleV3 point_uv(detail.findPointAttribute("uv"));
  const GA_ROHandleV3 vertex_color(detail.findVertexAttribute("Cd"));
  const GA_ROHandleV3 point_color(detail.findPointAttribute("Cd"));
  const GA_ROHandleV3 primitive_color(detail.findPrimitiveAttribute("Cd"));
  const auto require_vector_attribute = [](const GA_Attribute *attribute,
                                           const GA_ROHandleV3 &handle,
                                           const char *name) {
    if (attribute && !handle.isValid()) {
      throw std::invalid_argument(std::string("Direct Cycles mesh ") + name +
                                  " must be a float3 Houdini attribute");
    }
  };
  require_vector_attribute(detail.findVertexAttribute("N"), vertex_normal, "vertex N");
  require_vector_attribute(detail.findPointAttribute("N"), point_normal, "point N");
  require_vector_attribute(detail.findVertexAttribute("uv"), vertex_uv, "vertex uv");
  require_vector_attribute(detail.findPointAttribute("uv"), point_uv, "point uv");
  require_vector_attribute(detail.findVertexAttribute("Cd"), vertex_color, "vertex Cd");
  require_vector_attribute(detail.findPointAttribute("Cd"), point_color, "point Cd");
  require_vector_attribute(detail.findPrimitiveAttribute("Cd"), primitive_color, "primitive Cd");

  if (!preserve_coarse_topology && vertex_normal.isValid()) {
    mesh.normals = MeshFloat3AttributeSnapshot{MeshAttributeDomain::Corner, {}};
  }
  else if (!preserve_coarse_topology && point_normal.isValid()) {
    mesh.normals = MeshFloat3AttributeSnapshot{MeshAttributeDomain::Vertex, {}};
  }
  if (vertex_uv.isValid() || point_uv.isValid()) {
    /* Cycles standard UV is corner-domain, so point uv is deliberately promoted
     * to each emitted corner. */
    mesh.uv = MeshFloat2AttributeSnapshot{MeshAttributeDomain::Corner, {}};
  }
  if (vertex_color.isValid()) {
    mesh.color = MeshFloat3AttributeSnapshot{MeshAttributeDomain::Corner, {}};
  }
  else if (point_color.isValid()) {
    mesh.color = MeshFloat3AttributeSnapshot{MeshAttributeDomain::Vertex, {}};
  }
  else if (primitive_color.isValid()) {
    mesh.color = MeshFloat3AttributeSnapshot{MeshAttributeDomain::Face, {}};
  }
  const auto snapshot_float3 = [](const UT_Vector3 &value, const char *name) {
    if (!std::isfinite(value.x()) || !std::isfinite(value.y()) || !std::isfinite(value.z())) {
      throw std::invalid_argument(std::string("Direct Cycles mesh ") + name +
                                  " attribute contains a non-finite value");
    }
    return Float3{static_cast<float>(value.x()),
                  static_cast<float>(value.y()),
                  static_cast<float>(value.z())};
  };
  const auto snapshot_position = [](const UT_Vector3 &position) {
    if (!std::isfinite(position.x()) || !std::isfinite(position.y()) ||
        !std::isfinite(position.z()))
    {
      throw std::invalid_argument("Direct Cycles mesh contains a non-finite point");
    }
    return Float3{static_cast<float>(position.x()),
                  static_cast<float>(position.y()),
                  static_cast<float>(position.z())};
  };
  const exint primitive_count = detail.getNumPrimitives();
  exint primitive_index = 0;
  std::unordered_map<GA_Offset, int> subdivision_point_indices;
  std::vector<Float3> polygon_points;
  UT_Array<GEO_TriOrQuad> polygon_triangles;

  for (GA_Iterator it(detail.getPrimitiveRange()); !it.atEnd(); ++it, ++primitive_index) {
    if (interrupt && interrupt->opInterrupt(
                         primitive_count > 0 ? int(50 * primitive_index / primitive_count) : 0))
    {
      throw std::runtime_error("Direct Cycles geometry extraction was cancelled");
    }

    const GA_Primitive *primitive = detail.getPrimitive(*it);
    const auto *polygon = dynamic_cast<const GEO_PrimPoly *>(primitive);
    if (!polygon || polygon->getVertexCount() < 3) {
      throw std::invalid_argument(
          "Direct Cycles supports only polygon mesh primitives with at least 3 vertices; "
          "curves, points, packed primitives, and volumes are not supported");
    }

    const std::string material_path = material_override_path ?
                                          resolve_packed_material_path(
                                              *material_override_path,
                                              primitive_material.isValid() ?
                                                  primitive_material.get(*it).toStdString() :
                                                  "",
                                              fallback_material_path) :
                                          assigned_material_path(
                                              primitive_material, *it, fallback_material_path, "polygon");
    const int triangle_material_index = material_slot(
        mesh.material_paths, material_indices, material_path);
    const GA_Size corner_count = polygon->getVertexCount();

    if (preserve_coarse_topology) {
      const int start_corner = static_cast<int>(mesh.subdivision_face_corners.size());
      mesh.subdivision_start_corners.push_back(start_corner);
      mesh.subdivision_num_corners.push_back(static_cast<int>(corner_count));
      mesh.subdivision_source_primitive_indices.push_back(static_cast<int>(primitive_index));
      mesh.subdivision_material_indices.push_back(triangle_material_index);
      /* Houdini winds front faces clockwise and Cycles counter-clockwise: keep the
       * first corner and walk the rest backwards, so every face-varying value
       * (uv, Cd) stays on its own corner. */
      for (GA_Size order = 0; order < corner_count; ++order) {
        const GA_Size polygon_corner = order == 0 ? 0 : corner_count - order;
        const GA_Offset point_offset = polygon->getPointOffset(polygon_corner);
        const GA_Offset vertex_offset = polygon->getVertexOffset(polygon_corner);
        const auto [point, inserted] = subdivision_point_indices.emplace(
            point_offset, static_cast<int>(mesh.points.size()));
        if (inserted) {
          mesh.points.push_back(snapshot_position(polygon->getPos3(polygon_corner)));
          if (mesh.color && mesh.color->domain == MeshAttributeDomain::Vertex) {
            mesh.color->values.push_back(snapshot_float3(point_color.get(point_offset), "Cd"));
          }
        }
        mesh.subdivision_face_corners.push_back(point->second);
        if (mesh.uv) {
          const Float3 uv = snapshot_float3(
              vertex_uv.isValid() ? vertex_uv.get(vertex_offset) : point_uv.get(point_offset), "uv");
          mesh.uv->values.push_back({uv.x, uv.y});
        }
        if (mesh.color && mesh.color->domain == MeshAttributeDomain::Corner) {
          mesh.color->values.push_back(snapshot_float3(vertex_color.get(vertex_offset), "Cd"));
        }
      }
      if (mesh.color && mesh.color->domain == MeshAttributeDomain::Face) {
        mesh.color->values.push_back(snapshot_float3(primitive_color.get(*it), "Cd"));
      }
      continue;
    }

    polygon_points.clear();
    polygon_points.reserve(corner_count);
    for (GA_Size corner = 0; corner < corner_count; ++corner) {
      polygon_points.push_back(snapshot_position(polygon->getPos3(corner)));
    }
    if (corner_count == 3) {
      polygon_triangles.setSize(1);
      polygon_triangles(0) = GEO_TriOrQuad(0, 1, 2);
    }
    else {
      /* Houdini's triangulator returns the original corner indices without modifying the SOP
       * geometry, so new triangles can read the exact source vertex and point attributes. */
      GEOtriangulatePoly(*polygon, polygon_triangles);
      if (interrupt && corner_count > 256 && interrupt->opInterrupt()) {
        throw std::runtime_error("Direct Cycles geometry extraction was cancelled");
      }
      if (polygon_triangles.size() == 0) {
        throw std::invalid_argument("Direct Cycles could not triangulate a mesh polygon");
      }
    }

    /* Houdini winds its front faces clockwise and Cycles uses counter-clockwise winding. */
    for (const GEO_TriOrQuad &polygon_triangle : polygon_triangles) {
      const GA_Size *corners = polygon_triangle.vertices;
      const GA_Size polygon_corners[3] = {corners[0], corners[2], corners[1]};
      std::array<int, 3> triangle;
      for (int triangle_corner = 0; triangle_corner < 3; ++triangle_corner) {
        const GA_Size polygon_corner = polygon_corners[triangle_corner];
        triangle[triangle_corner] = static_cast<int>(mesh.points.size());
        mesh.points.push_back(polygon_points[polygon_corner]);
        const GA_Offset point_offset = polygon->getPointOffset(polygon_corner);
        const GA_Offset vertex_offset = polygon->getVertexOffset(polygon_corner);
        if (mesh.normals) {
          mesh.normals->values.push_back(snapshot_float3(
              vertex_normal.isValid() ? vertex_normal.get(vertex_offset) : point_normal.get(point_offset),
              "N"));
        }
        if (mesh.uv) {
          const Float3 uv = snapshot_float3(
              vertex_uv.isValid() ? vertex_uv.get(vertex_offset) : point_uv.get(point_offset), "uv");
          mesh.uv->values.push_back({uv.x, uv.y});
        }
        if (mesh.color && mesh.color->domain != MeshAttributeDomain::Face) {
          mesh.color->values.push_back(snapshot_float3(
              vertex_color.isValid() ? vertex_color.get(vertex_offset) : point_color.get(point_offset),
              "Cd"));
        }
      }
      mesh.triangles.push_back(triangle);
      mesh.source_primitive_indices.push_back(static_cast<int>(primitive_index));
      mesh.triangle_material_indices.push_back(triangle_material_index);
      if (mesh.color && mesh.color->domain == MeshAttributeDomain::Face) {
        mesh.color->values.push_back(snapshot_float3(primitive_color.get(*it), "Cd"));
      }
    }
  }

  if ((!preserve_coarse_topology && mesh.triangles.empty()) ||
      (preserve_coarse_topology && mesh.subdivision_num_corners.empty()))
  {
    throw std::invalid_argument("Direct Cycles render SOP produced no renderable mesh topology");
  }
  return mesh;
}

struct PackedDetailExtractionSource {
  const GU_Detail *detail = nullptr;
  std::string source_path;
  std::string display_sop_path;
  std::string render_sop_path;
  std::string material_fallback_path;
  TransformSnapshot parent_to_world = TransformSnapshot::identity();
  unsigned int visibility = ~0u;
  int pass_id = 0;
  unsigned int receiver_light_set = 0;
  std::string asset_name;
  ObjectSubdivisionSettings subdivision;
  std::string nested_identity_prefix;
  std::string inherited_material_override;
  bool stable_parent_ids = true;
  int nesting_depth = 0;
};

struct PackedDetailExtractionState {
  std::vector<PackedInstanceInput> inputs;
  std::unordered_map<std::string, PackedPrototypeDetail> prototype_details;
};

struct PackedSnapshotExtraction {
  std::vector<GeometrySnapshot> geometry;
  std::vector<size_t> geometry_ordinals;
  std::vector<ObjectSnapshot> objects;
  std::vector<size_t> object_ordinals;
};

void discover_packed_detail_instances(const PackedDetailExtractionSource &source,
                                      PackedDetailExtractionState &state,
                                      size_t &next_scene_ordinal)
{
  if (!source.detail) {
    throw std::invalid_argument("Direct Cycles packed extraction received no render detail");
  }
  if (!GU_PrimPacked::hasPackedPrimitives(*source.detail)) {
    throw std::invalid_argument(
        "Direct Cycles packed extraction requires a render detail containing packed primitives");
  }

  const GA_ROHandleS packed_material = source.detail->findMaterialAttribute(GA_ATTRIB_PRIMITIVE);
  const GA_Attribute *primitive_id_attribute = source.detail->findPrimitiveAttribute("id");
  const GA_Attribute *point_id_attribute = source.detail->findPointAttribute("id");
  const GA_ROHandleID primitive_id64(primitive_id_attribute);
  const GA_ROHandleI primitive_id32(primitive_id_attribute);
  const GA_ROHandleID point_id64(point_id_attribute);
  const GA_ROHandleI point_id32(point_id_attribute);
  if ((primitive_id_attribute && !primitive_id64.isValid() && !primitive_id32.isValid()) ||
      (point_id_attribute && !point_id64.isValid() && !point_id32.isValid())) {
    throw std::invalid_argument("Direct Cycles packed id must be an integer primitive or point attribute");
  }
  for (GA_Iterator it(source.detail->getPrimitiveRange()); !it.atEnd(); ++it) {
    const GA_Primitive *primitive = source.detail->getPrimitive(*it);
    const auto *packed = dynamic_cast<const GU_PrimPacked *>(primitive);
    if (!packed) {
      throw std::invalid_argument(
          "Direct Cycles does not support mixing packed and unpacked primitives in one render SOP");
    }
    const int primitive_index = source.detail->primitiveIndex(*it);
    std::string local_id;
    if (primitive_id64.isValid()) local_id = std::to_string(primitive_id64.get(*it));
    else if (primitive_id32.isValid()) local_id = std::to_string(primitive_id32.get(*it));
    else if (packed->getVertexCount() > 0) {
      const GA_Offset point = packed->getPointOffset(0);
      if (point_id64.isValid()) local_id = std::to_string(point_id64.get(point));
      else if (point_id32.isValid()) local_id = std::to_string(point_id32.get(point));
    }
    const std::string local_key = local_id.empty() ?
                                      "prim/" + std::to_string(primitive_index) :
                                      "id/" + local_id;
    const bool stable_motion_key = !local_id.empty() ||
                                   (!source.nested_identity_prefix.empty() &&
                                    source.detail->getNumPrimitives() == 1);
    const std::string packed_override = packed_material.isValid() ?
                                            packed_material.get(*it).toStdString() : "";
    GU_ConstDetailHandle prototype_handle = packed->getPackedDetail();
    const GU_Detail *prototype_detail = prototype_handle.gdp();
    if (!prototype_detail) {
      throw std::invalid_argument(
          "Direct Cycles packed primitive has no readable prototype detail; unpack it before rendering");
    }
    if (prototype_detail->getNumPrimitives() == 0 || prototype_detail->getNumPoints() == 0) {
      throw std::invalid_argument(
          "Direct Cycles packed primitive prototype is empty; remove it or supply a polygon mesh");
    }
    if (GU_PrimPacked::hasPackedPrimitives(*prototype_detail)) {
      if (source.nesting_depth >= 8) {
        throw std::invalid_argument("Direct Cycles packed nesting exceeds eight levels");
      }
      PackedDetailExtractionSource nested = source;
      nested.detail = prototype_detail;
      nested.parent_to_world = compose_houdini_transforms(
          snapshot_packed_transform(*packed), source.parent_to_world);
      nested.visibility = primitive->isVisible() == 0 ? 0u : source.visibility;
      nested.nested_identity_prefix = source.nested_identity_prefix.empty() ?
                                          local_key : source.nested_identity_prefix + "/" + local_key;
      nested.stable_parent_ids = source.stable_parent_ids && stable_motion_key;
      if (nested.inherited_material_override.empty()) {
        nested.inherited_material_override = packed_override;
      }
      ++nested.nesting_depth;
      discover_packed_detail_instances(nested, state, next_scene_ordinal);
      continue;
    }
    if (classify_detail_geometry(*prototype_detail) != GeometryFamily::Mesh) {
      throw std::invalid_argument(
          "Direct Cycles packed primitive prototype must contain only supported polygon mesh geometry");
    }
    const exint prototype_unique_id = prototype_detail->getUniqueId();
    if (prototype_unique_id < 0) {
      throw std::runtime_error(
          "Direct Cycles packed primitive prototype does not expose a stable detail identity");
    }
    const std::string prototype_id = std::to_string(prototype_unique_id);
    const auto detail_it = state.prototype_details.emplace(
        prototype_id,
        PackedPrototypeDetail{prototype_handle,
                              source.display_sop_path,
                              source.render_sop_path,
                              packed_prototype_primitive_material_paths(*prototype_detail)})
                               .first;

    PackedInstanceInput input;
    input.parent_source_path = source.source_path;
    input.prototype_id = prototype_id;
    input.packed_primitive_index = primitive_index;
    input.stable_id = source.nested_identity_prefix.empty() ? local_id :
                          source.nested_identity_prefix + "/" + local_key;
    input.motion_identity_stable = source.stable_parent_ids && stable_motion_key;
    input.material_override_path = source.inherited_material_override.empty() ?
                                       packed_override : source.inherited_material_override;
    input.material_fallback_path = source.material_fallback_path;
    input.prototype_primitive_material_paths = detail_it->second.primitive_material_paths;
    input.parent_to_world = source.parent_to_world;
    input.packed_to_parent = snapshot_packed_transform(*packed);
    input.visibility = primitive->isVisible() == 0 ? 0u : source.visibility;
    input.pass_id = source.pass_id;
    input.receiver_light_set = source.receiver_light_set;
    input.asset_name = source.asset_name;
    input.subdivision_scheme = source.subdivision.scheme;
    input.subdivision_level = source.subdivision.level;
    input.scene_ordinal = next_scene_ordinal++;
    state.inputs.push_back(std::move(input));
  }
}

PackedSnapshotExtraction materialize_packed_instances(const PackedDetailExtractionState &state,
                                                       UT_Interrupt *interrupt)
{
  PackedSnapshotExtraction result;
  const PackedInstancePlan packed_plan = plan_packed_instances(state.inputs);
  for (const PackedPrototypePlan &prototype : packed_plan.prototypes) {
    const auto detail_it = state.prototype_details.find(prototype.prototype_id);
    if (detail_it == state.prototype_details.end() || !detail_it->second.handle.gdp()) {
      throw std::runtime_error(
          "Direct Cycles lost a packed prototype detail while extracting the render SOP");
    }
    const std::string material_slot = resolve_packed_material_path(
        prototype.material_override_path,
        detail_it->second.primitive_material_paths.front(),
        prototype.material_fallback_path);
    GeometrySnapshot geometry{prototype.source_path, GeometryFamily::Mesh, material_slot};
    geometry.geometry_id = prototype.geometry_id;
    geometry.display_sop_path = detail_it->second.display_sop_path;
    geometry.render_sop_path = detail_it->second.render_sop_path;
    geometry.mesh = snapshot_mesh(*detail_it->second.handle.gdp(),
                                  prototype.material_fallback_path,
                                  interrupt,
                                  prototype.material_override_path.empty() ? std::nullopt :
                                                                            std::optional<std::string>(
                                                                                prototype.material_override_path),
                                  {prototype.subdivision_scheme, prototype.subdivision_level});
    result.geometry_ordinals.push_back(prototype.first_scene_ordinal);
    result.geometry.push_back(std::move(geometry));
  }
  for (const PackedObjectPlan &packed_object : packed_plan.instances) {
    ObjectSnapshot object;
    object.source_path = packed_object.source_path;
    object.geometry_id = packed_object.geometry_id;
    object.object_to_world = packed_object.object_to_world;
    object.motion = packed_object.motion;
    object.visibility = packed_object.visibility;
    object.pass_id = packed_object.pass_id;
    object.receiver_light_set = packed_object.receiver_light_set;
    object.asset_name = packed_object.asset_name;
    result.object_ordinals.push_back(packed_object.scene_ordinal);
    result.objects.push_back(std::move(object));
  }

  return result;
}

CurvesSnapshot snapshot_linear_curves(const GU_Detail &detail,
                                      const std::string &fallback_material_path,
                                      UT_Interrupt *interrupt)
{
  CurvesSnapshot curves;
  std::unordered_map<std::string, int> material_indices;
  const GA_ROHandleS primitive_material = detail.findMaterialAttribute(GA_ATTRIB_PRIMITIVE);
  const GA_ROHandleR pscale(detail.findPointAttribute("pscale"));
  const GA_ROHandleR width(detail.findPointAttribute("width"));
  const exint primitive_count = detail.getNumPrimitives();
  exint primitive_index = 0;

  for (GA_Iterator it(detail.getPrimitiveRange()); !it.atEnd(); ++it, ++primitive_index) {
    if (interrupt && interrupt->opInterrupt(
                         primitive_count > 0 ? int(50 * primitive_index / primitive_count) : 0))
    {
      throw std::runtime_error("Direct Cycles geometry extraction was cancelled");
    }
    const auto *polygon = dynamic_cast<const GEO_PrimPoly *>(detail.getPrimitive(*it));
    if (!polygon || polygon->isClosed() || polygon->getVertexCount() < 2) {
      throw std::invalid_argument(
          "Direct Cycles curves require only linear open polygon primitives with at least 2 vertices");
    }
    const std::string material_path = assigned_material_path(
        primitive_material, *it, fallback_material_path, "curve");
    curves.curve_material_indices.push_back(
        material_slot(curves.material_paths, material_indices, material_path));
    curves.first_key.push_back(static_cast<int>(curves.keys.size()));
    for (GA_Size corner = 0; corner < polygon->getVertexCount(); ++corner) {
      const UT_Vector3 position = polygon->getPos3(corner);
      if (!std::isfinite(position.x()) || !std::isfinite(position.y()) ||
          !std::isfinite(position.z()))
      {
        throw std::invalid_argument("Direct Cycles curve contains a non-finite point");
      }
      const GA_Offset point_offset = polygon->getPointOffset(corner);
      curves.keys.push_back({static_cast<float>(position.x()),
                             static_cast<float>(position.y()),
                             static_cast<float>(position.z())});
      curves.radii.push_back(resolve_houdini_point_radius(
          point_attribute_value(pscale, point_offset), point_attribute_value(width, point_offset)));
    }
  }
  return curves;
}

PointsSnapshot snapshot_points(const GU_Detail &detail,
                               const std::string &fallback_material_path,
                               UT_Interrupt *interrupt)
{
  PointsSnapshot points;
  std::unordered_map<std::string, int> material_indices;
  const GA_ROHandleS point_material = detail.findMaterialAttribute(GA_ATTRIB_POINT);
  const GA_ROHandleR pscale(detail.findPointAttribute("pscale"));
  const GA_ROHandleR width(detail.findPointAttribute("width"));
  const GA_Attribute *id_attribute = detail.findPointAttribute("id");
  const GA_ROHandleID id64(id_attribute);
  const GA_ROHandleI id32(id_attribute);
  if (id_attribute && !id64.isValid() && !id32.isValid()) {
    throw std::invalid_argument("Direct Cycles particle id must be an integer point attribute");
  }
  const exint point_count = detail.getNumPoints();
  exint point_index = 0;

  for (GA_Iterator it(detail.getPointRange()); !it.atEnd(); ++it, ++point_index) {
    if (interrupt && interrupt->opInterrupt(
                         point_count > 0 ? int(50 * point_index / point_count) : 0))
    {
      throw std::runtime_error("Direct Cycles geometry extraction was cancelled");
    }
    const UT_Vector3 position = detail.getPos3(*it);
    if (!std::isfinite(position.x()) || !std::isfinite(position.y()) ||
        !std::isfinite(position.z()))
    {
      throw std::invalid_argument("Direct Cycles point contains a non-finite P value");
    }
    const std::string material_path = assigned_material_path(
        point_material, *it, fallback_material_path, "point");
    points.positions.push_back({static_cast<float>(position.x()),
                                static_cast<float>(position.y()),
                                static_cast<float>(position.z())});
    points.radii.push_back(resolve_houdini_point_radius(
        point_attribute_value(pscale, *it), point_attribute_value(width, *it)));
    if (id64.isValid()) points.ids.push_back(id64.get(*it));
    else if (id32.isValid()) points.ids.push_back(id32.get(*it));
    points.point_material_indices.push_back(
        material_slot(points.material_paths, material_indices, material_path));
  }
  return points;
}

void collect_principled_surface_nodes(OP_Node &node, std::vector<OP_Node *> &result)
{
  if (node.getOperator() &&
      is_supported_principled_surface_node_type(node.getOperator()->getName().toStdString()))
  {
    result.push_back(&node);
  }
  for (int index = 0; index < node.getNchildren(); ++index) {
    if (OP_Node *child = node.getChild(index)) {
      collect_principled_surface_nodes(*child, result);
    }
  }
}

bool has_connected_inputs(const OP_Node &node)
{
  for (unsigned index = 0; index < node.nInputs(); ++index) {
    if (node.getInput(index) != nullptr) {
      return true;
    }
  }
  return false;
}

bool contains_cycles_node(const OP_Node &node)
{
  if (node.getOperator() &&
      is_cycles_operator_type(node.getOperator()->getName().toStdString()))
  {
    return true;
  }
  for (int index = 0; index < node.getNchildren(); ++index) {
    const OP_Node *child = node.getChild(index);
    if (child && contains_cycles_node(*child)) {
      return true;
    }
  }
  return false;
}

/* Returns the path the geometry should render with. A material holding no Cycles node at all
 * -- a Houdini Principled Shader, a MaterialX or Karma builder, a path to nothing -- is not
 * the artist's Cycles work, so it renders with the default grey and is named in the snapshot,
 * as other renderers do with materials they cannot read. A Cycles material that is malformed
 * still fails, because rendering it grey would hide a mistake the artist can fix. */
std::string resolve_bounded_material(HoudiniSceneSnapshot &snapshot,
                                     std::unordered_map<std::string, std::string> &resolved_paths,
                                     const std::string &material_path,
                                     const double time_seconds)
{
  const auto resolved = resolved_paths.find(material_path);
  if (resolved != resolved_paths.end()) {
    return resolved->second;
  }
  OP_Node *material_node = find_optional_node(material_path, "material");
  if (!material_node || !contains_cycles_node(*material_node)) {
    snapshot.default_material_sources.push_back(material_path);
    resolved_paths.emplace(material_path, DIRECT_DEFAULT_MATERIAL_PATH);
    if (resolved_paths.emplace(DIRECT_DEFAULT_MATERIAL_PATH, DIRECT_DEFAULT_MATERIAL_PATH).second) {
      snapshot.materials.push_back(make_direct_default_material());
    }
    return DIRECT_DEFAULT_MATERIAL_PATH;
  }
  resolved_paths.emplace(material_path, material_path);
  if (has_houdini_cycles_material_output(*material_node)) {
    snapshot.materials.push_back(
        extract_houdini_material_graph(*material_node, material_path, time_seconds));
    return material_path;
  }
  std::vector<OP_Node *> principled_nodes;
  collect_principled_surface_nodes(*material_node, principled_nodes);
  if (principled_nodes.size() != 1) {
    throw std::invalid_argument("Cycles material " + material_path +
                                " has no Cycles Material Output. Add one and connect the "
                                "surface shader to it.");
  }
  OP_Node &principled = *principled_nodes.front();
  snapshot.materials.push_back(make_bounded_principled_material(
      material_path,
      principled.getOperator()->getName().toStdString(),
      has_connected_inputs(principled),
      {static_cast<float>(principled.evalFloat("base_color", 0, time_seconds)),
       static_cast<float>(principled.evalFloat("base_color", 1, time_seconds)),
       static_cast<float>(principled.evalFloat("base_color", 2, time_seconds))},
      static_cast<float>(principled.evalFloat("metallic", 0, time_seconds)),
      static_cast<float>(principled.evalFloat("roughness", 0, time_seconds))));
  return material_path;
}

std::optional<EnvironmentSnapshot> snapshot_environment(
    const HoudiniSceneExtractionRequest &request, const fpreal time_seconds)
{
  if (request.environment_path.empty()) {
    /* The Setup's Environment is optional. A scene lit only by its own lights renders
     * against a black world, as it does in Karma or Redshift and as deleting the
     * environment light already does in a live session. */
    return std::nullopt;
  }
  OP_Node *environment_reference = request.allow_missing_source_objects ?
                                       find_optional_node(request.environment_path,
                                                          "environment") :
                                       find_required_node(request.environment_path,
                                                          "environment");
  if (!environment_reference) {
    /* Tolerant re-extraction only. The snapshot carries no environment, and
     * configure_environment() turns the background shader off, which is exactly what
     * deleting the environment light should look like. */
    return std::nullopt;
  }
  OP_Node &environment_node = resolve_direct_light_source(
      *environment_reference, true, time_seconds);
  const std::string environment_operator_type =
      environment_node.getOperator()->getName().toStdString();
  if (!is_standard_environment_light_node_type(environment_operator_type)) {
    throw std::invalid_argument(
        "Direct Cycles environment must be a standard OBJ envlight node, not '" +
        environment_operator_type + "'");
  }
  OBJ_Node *environment_object = environment_node.castToOBJNode();
  OBJ_Light *environment_light = environment_object ? environment_object->castToOBJLight() :
                                                      nullptr;
  if (!environment_light) {
    throw std::invalid_argument("Direct Cycles environment path is not a standard OBJ light");
  }
  fpreal environment_red = 1.0;
  fpreal environment_green = 1.0;
  fpreal environment_blue = 1.0;
  environment_light->getLightColor(
      environment_red, environment_green, environment_blue, time_seconds);
  EnvironmentSnapshot environment = make_environment_from_obj_light(
      request.environment_path,
      {static_cast<float>(environment_red),
       static_cast<float>(environment_green),
       static_cast<float>(environment_blue)},
      static_cast<float>(environment_light->evalFloat("light_intensity", 0, time_seconds)),
      static_cast<float>(environment_light->evalFloat("light_exposure", 0, time_seconds)));
  environment.enabled = direct_light_is_renderable(*environment_reference,
                                                   *environment_object,
                                                   time_seconds,
                                                   request.respect_display_visibility);
  environment.texture_path = optional_string_parameter(environment_node, "env_map", time_seconds);
  if (!environment.texture_path.empty() &&
      !std::filesystem::is_regular_file(std::filesystem::u8path(environment.texture_path)))
  {
    throw std::invalid_argument("Direct Cycles dome texture was not found: " +
                                environment.texture_path + " (set on " +
                                request.environment_path + ")");
  }
  OP_Context context(time_seconds);
  environment.light_to_world = snapshot_transform(*environment_object, context);
  return environment;
}

}  // namespace

HoudiniSceneSnapshot extract_houdini_scene(const HoudiniSceneExtractionRequest &request,
                                           const double time_seconds,
                                           UT_Interrupt *interrupt)
{
  if (interrupt && interrupt->opInterrupt(0)) {
    throw std::runtime_error("Direct Cycles scene extraction was cancelled");
  }

  validate_motion_request(request);

  OP_Context context(time_seconds);
  HoudiniSceneSnapshot snapshot;
  snapshot.frame = CHgetFrameFromTime(time_seconds);
  std::unordered_map<std::string, std::string> material_paths;
  PackedDetailExtractionState packed_state;
  std::unordered_map<std::string, size_t> geometry_ordinals;
  std::unordered_map<std::string, size_t> object_ordinals;
  size_t next_scene_ordinal = 0;
  for (const std::string &source_path : ordered_unique_object_sources(
           request.source_object_paths, request.source_object_path)) {
    OP_Node *source_node = OPgetDirector()->findNode(source_path.c_str());
    if (!source_node && request.allow_missing_source_objects) {
      continue;
    }
    if (!source_node) {
      source_node = find_required_node(source_path, "source OBJ");
    }
    OBJ_Node *source_object = source_node->castToOBJNode();
    if (!source_object) {
      throw std::invalid_argument("Direct Cycles source '" + source_path + "' must be an OBJ node");
    }
    SOP_Node *render_sop = source_object->getRenderSopPtr();
    if (!render_sop && request.allow_missing_source_objects) {
      continue;
    }
    if (!render_sop) {
      throw std::invalid_argument("Direct Cycles source OBJ '" + source_path + "' has no render SOP");
    }
    SOP_Node *display_sop = source_object->getDisplaySopPtr();
    GU_DetailHandle geometry_handle = render_sop->getCookedGeoHandle(context);
    GU_DetailHandleAutoReadLock geometry_lock(geometry_handle);
    const GU_Detail *detail = geometry_lock.getGdp();
    if (!detail) {
      throw std::runtime_error("Direct Cycles could not cook render SOP for source OBJ '" + source_path + "'");
    }
    if (request.allow_missing_source_objects && detail->getNumPrimitives() == 0 &&
        detail->getNumPoints() == 0)
    {
      /* A disconnected or disabled live SOP is removal, not an invalid point cloud. Final
       * extraction remains fail-closed and reaches classify_detail_geometry() below. */
      continue;
    }

    const std::string fallback_material_path =
        resolved_object_material_fallback(*source_object, time_seconds, request.material_path);
    const TransformSnapshot parent_to_world = snapshot_transform(*source_object, context);
    const auto object_visibility = [&](const double time) {
      return resolve_houdini_object_visibility(
          source_object->isObjectRenderable(time) &&
              (!request.respect_display_visibility || source_object->getObjectDisplay(time)),
          optional_string_parameter(*source_node, "cycles_geometry_visibility", time));
    };
    const unsigned int parent_visibility = object_visibility(time_seconds);
    const int parent_pass_id = optional_int_parameter(*source_node,
                                                      "cycles_object_id",
                                                      time_seconds,
                                                      0,
                                                      0,
                                                      32767,
                                                      "object pass ID");
    const unsigned int parent_receiver_light_set = static_cast<unsigned int>(
        optional_int_parameter(*source_node,
                               "cycles_receiver_light_set",
                               time_seconds,
                               0,
                               0,
                               63,
                               "receiver light set"));
    std::string parent_asset_name = optional_string_parameter(
        *source_node, "cycles_cryptomatte_asset", time_seconds);
    if (parent_asset_name.empty()) {
      parent_asset_name = source_path;
    }
    const ObjectSubdivisionSettings parent_subdivision =
        object_subdivision_settings(*source_node, time_seconds);
    std::vector<TransformSnapshot> object_motion;
    std::optional<PointsSnapshot> point_motion;
    const bool object_motion_enabled = optional_int_parameter(
        *source_node, "cycles_motion_blur", time_seconds, 1, 0, 1, "object motion blur") != 0;
    if (request.motion_blur && object_motion_enabled) {
      const auto validate_endpoint_properties = [&](const double endpoint_time) {
        const unsigned int endpoint_visibility = object_visibility(endpoint_time);
        const std::string endpoint_material_fallback = resolved_object_material_fallback(
            *source_object, endpoint_time, request.material_path);
        require_static_transform_motion_endpoint_properties(parent_visibility,
                                                            endpoint_visibility,
                                                            fallback_material_path,
                                                            endpoint_material_fallback);
        if (!(object_subdivision_settings(*source_node, endpoint_time) == parent_subdivision)) {
          throw std::invalid_argument(
              "Direct Cycles transform motion rejects time-varying object subdivision settings");
        }
      };
      const bool packed = GU_PrimPacked::hasPackedPrimitives(*detail);
      if (packed) {
        /* Packed-local transforms are sampled by stable id after center discovery below. */
      }
      else if (classify_detail_geometry(*detail) == GeometryFamily::Volume) {
        /* Cycles samples the OBJ transform, while the density grid is held at the
         * center frame. A changing Pyro cache must not disable motion blur for
         * every other object in the render. */
        validate_endpoint_properties(CHgetTimeFromFrame(snapshot.frame + request.shutter_open));
        validate_endpoint_properties(CHgetTimeFromFrame(snapshot.frame + request.shutter_close));
      }
      else if (classify_detail_geometry(*detail) == GeometryFamily::Points) {
        std::vector<PointsSnapshot> samples(request.motion_samples);
        const int center_step = request.motion_samples / 2;
        samples[center_step] = snapshot_points(*detail, fallback_material_path, interrupt);
        for (int step = 0; step < request.motion_samples; ++step) {
          if (step == center_step) continue;
          const double ratio = static_cast<double>(step) /
                               static_cast<double>(request.motion_samples - 1);
          const double sample_frame = snapshot.frame + request.shutter_open +
                                      (request.shutter_close - request.shutter_open) * ratio;
          const double sample_time = CHgetTimeFromFrame(sample_frame);
          OP_Context sample_context(sample_time);
          GU_DetailHandle sample_handle = render_sop->getCookedGeoHandle(sample_context);
          GU_DetailHandleAutoReadLock sample_lock(sample_handle);
          const GU_Detail *sample_detail = sample_lock.getGdp();
          if (!sample_detail || sample_detail->getNumPrimitives() != 0) {
            throw std::invalid_argument(
                "Direct Cycles particle shutter sample must be point-only geometry");
          }
          validate_endpoint_properties(sample_time);
          if (sample_detail->getNumPoints() != 0) {
            samples[step] = snapshot_points(*sample_detail, fallback_material_path, interrupt);
          }
        }
        bool changed = false;
        for (int step = 0; step < request.motion_samples; ++step) {
          if (step == center_step) continue;
          if (samples[step].ids != samples[center_step].ids ||
              samples[step].positions.size() != samples[center_step].positions.size() ||
              samples[step].material_paths != samples[center_step].material_paths ||
              samples[step].point_material_indices !=
                  samples[center_step].point_material_indices) {
            changed = true;
            break;
          }
          for (size_t index = 0; index < samples[step].positions.size(); ++index) {
            if (!equal_float3(samples[step].positions[index],
                              samples[center_step].positions[index]) ||
                samples[step].radii[index] != samples[center_step].radii[index]) {
              changed = true;
              break;
            }
          }
        }
        if (changed) point_motion = merge_point_motion_samples(samples);
      }
      else {
        const MotionDetailSignature center_signature = motion_detail_signature(*detail);
        const auto require_static_render_sop = [&](const double shutter_offset) {
          const double endpoint_time = CHgetTimeFromFrame(snapshot.frame + shutter_offset);
          OP_Context sample_context(endpoint_time);
          GU_DetailHandle sample_handle = render_sop->getCookedGeoHandle(sample_context);
          GU_DetailHandleAutoReadLock sample_lock(sample_handle);
          const GU_Detail *sample_detail = sample_lock.getGdp();
          if (!sample_detail) {
            throw std::runtime_error(
                "Direct Cycles could not cook an endpoint render SOP for transform motion");
          }
          if (!(motion_detail_signature(*sample_detail) == center_signature)) {
            throw std::invalid_argument(
                "Direct Cycles transform motion rejects time-varying render-SOP topology, positions, material layout, or visibility");
          }
          validate_endpoint_properties(endpoint_time);
        };
        require_static_render_sop(request.shutter_open);
        require_static_render_sop(request.shutter_close);
      }

      object_motion = snapshot_transform_motion(
          *source_object, snapshot.frame, request, parent_to_world);
    }
    if (GU_PrimPacked::hasPackedPrimitives(*detail)) {
      const size_t packed_start = packed_state.inputs.size();
      discover_packed_detail_instances({detail,
                                        source_path,
                                        display_sop ? display_sop->getFullPath().toStdString() : "",
                                        render_sop->getFullPath().toStdString(),
                                        fallback_material_path,
                                        parent_to_world,
                                        parent_visibility,
                                        parent_pass_id,
                                        parent_receiver_light_set,
                                        parent_asset_name,
                                        parent_subdivision},
                                        packed_state,
                                        next_scene_ordinal);
      if (request.motion_blur && object_motion_enabled) {
        const size_t count = packed_state.inputs.size() - packed_start;
        const int center_step = request.motion_samples / 2;
        std::unordered_map<std::string, size_t> center_ids;
        std::vector<std::vector<std::optional<TransformSnapshot>>> sampled(
            count, std::vector<std::optional<TransformSnapshot>>(request.motion_samples));
        for (size_t index = 0; index < count; ++index) {
          const PackedInstanceInput &input = packed_state.inputs[packed_start + index];
          if (input.stable_id.empty() || !input.motion_identity_stable) {
            throw std::invalid_argument(
                "Direct Cycles packed motion requires a stable integer primitive or point id");
          }
          if (!center_ids.emplace(input.stable_id, index).second) {
            throw std::invalid_argument("Direct Cycles packed motion contains duplicate ids");
          }
          sampled[index][center_step] = compose_houdini_transforms(
              input.packed_to_parent, input.parent_to_world);
        }
        for (int step = 0; step < request.motion_samples; ++step) {
          if (step == center_step) continue;
          const double ratio = static_cast<double>(step) /
                               static_cast<double>(request.motion_samples - 1);
          const double sample_frame = snapshot.frame + request.shutter_open +
                                      (request.shutter_close - request.shutter_open) * ratio;
          const double sample_time = CHgetTimeFromFrame(sample_frame);
          OP_Context sample_context(sample_time);
          GU_DetailHandle sample_handle = render_sop->getCookedGeoHandle(sample_context);
          GU_DetailHandleAutoReadLock sample_lock(sample_handle);
          const GU_Detail *sample_detail = sample_lock.getGdp();
          if (!sample_detail) {
            throw std::runtime_error("Direct Cycles could not cook packed motion shutter sample");
          }
          const unsigned int sample_visibility = object_visibility(sample_time);
          const std::string sample_fallback = resolved_object_material_fallback(
              *source_object, sample_time, request.material_path);
          require_static_transform_motion_endpoint_properties(
              parent_visibility, sample_visibility, fallback_material_path, sample_fallback);
          if (!(object_subdivision_settings(*source_node, sample_time) == parent_subdivision)) {
            throw std::invalid_argument(
                "Direct Cycles packed motion rejects changing subdivision settings");
          }
          if (sample_detail->getNumPrimitives() == 0) continue;
          if (!GU_PrimPacked::hasPackedPrimitives(*sample_detail)) {
            throw std::invalid_argument("Direct Cycles packed shutter sample changed geometry family");
          }
          PackedDetailExtractionState sample_state;
          size_t sample_ordinal = 0;
          discover_packed_detail_instances({sample_detail,
                                            source_path,
                                            "",
                                            render_sop->getFullPath().toStdString(),
                                            sample_fallback,
                                            snapshot_transform(*source_object, sample_context),
                                            sample_visibility,
                                            parent_pass_id,
                                            parent_receiver_light_set,
                                            parent_asset_name,
                                            parent_subdivision},
                                           sample_state,
                                           sample_ordinal);
          std::unordered_set<std::string> seen_sample_ids;
          for (const PackedInstanceInput &sample_input : sample_state.inputs) {
            if (sample_input.stable_id.empty() || !sample_input.motion_identity_stable ||
                !seen_sample_ids.insert(sample_input.stable_id).second) {
              throw std::invalid_argument(
                  "Direct Cycles packed motion shutter sample requires unique stable ids");
            }
            const auto found = center_ids.find(sample_input.stable_id);
            if (found == center_ids.end()) continue;
            const PackedInstanceInput &center = packed_state.inputs[packed_start + found->second];
            if (sample_input.prototype_id != center.prototype_id) {
              const auto center_prototype = packed_state.prototype_details.find(center.prototype_id);
              const auto sample_prototype = sample_state.prototype_details.find(sample_input.prototype_id);
              if (center_prototype == packed_state.prototype_details.end() ||
                  sample_prototype == sample_state.prototype_details.end() ||
                  !center_prototype->second.handle.gdp() ||
                  !sample_prototype->second.handle.gdp() ||
                  !(motion_detail_signature(*center_prototype->second.handle.gdp()) ==
                    motion_detail_signature(*sample_prototype->second.handle.gdp()))) {
                throw std::invalid_argument(
                    "Direct Cycles packed prototype geometry changed across the shutter for one id");
              }
            }
            if (sample_input.material_override_path != center.material_override_path ||
                sample_input.prototype_primitive_material_paths !=
                    center.prototype_primitive_material_paths ||
                sample_input.visibility != center.visibility) {
              throw std::invalid_argument(
                  "Direct Cycles packed material or visibility changed across the shutter for one id");
            }
            sampled[found->second][step] = compose_houdini_transforms(
                sample_input.packed_to_parent, sample_input.parent_to_world);
          }
        }
        for (size_t index = 0; index < count; ++index) {
          bool persistent = true;
          for (const auto &transform : sampled[index]) persistent &= transform.has_value();
          if (!persistent) continue;  // A born/dying instance is sharp at the center frame.
          auto &motion = packed_state.inputs[packed_start + index].motion;
          for (const auto &transform : sampled[index]) motion.push_back(*transform);
        }
      }
      continue;
    }
    const GeometryFamily family = classify_detail_geometry(*detail);
    const size_t scene_ordinal = next_scene_ordinal++;
    GeometrySnapshot geometry{source_path, family, fallback_material_path};
    geometry.geometry_id = "geometry" + source_path;
    geometry.display_sop_path = display_sop ? display_sop->getFullPath().toStdString() : "";
    geometry.render_sop_path = render_sop->getFullPath().toStdString();
    geometry.object_to_world = parent_to_world;
    if (family == GeometryFamily::Mesh) {
      geometry.mesh = snapshot_mesh(
          *detail, fallback_material_path, interrupt, std::nullopt, parent_subdivision);
      for (std::string &material_path : geometry.mesh->material_paths) {
        material_path = resolve_bounded_material(
            snapshot, material_paths, material_path, time_seconds);
      }
    }
    else if (family == GeometryFamily::Curves) {
      geometry.curves = snapshot_linear_curves(*detail, fallback_material_path, interrupt);
      for (std::string &material_path : geometry.curves->material_paths) {
        material_path = resolve_bounded_material(
            snapshot, material_paths, material_path, time_seconds);
      }
    }
    else if (family == GeometryFamily::Points) {
      geometry.points = point_motion ? std::move(*point_motion) :
                                       snapshot_points(*detail, fallback_material_path, interrupt);
      for (std::string &material_path : geometry.points->material_paths) {
        material_path = resolve_bounded_material(
            snapshot, material_paths, material_path, time_seconds);
      }
    }
    else if (family == GeometryFamily::Volume) {
      ExtractedVolume extracted = snapshot_volume(*detail, fallback_material_path, interrupt);
      extracted.volume.velocity_motion_enabled = request.motion_blur && object_motion_enabled;
      geometry.material_slot = extracted.material_path;
      geometry.volume = std::move(extracted.volume);
      geometry.material_slot = resolve_bounded_material(
          snapshot, material_paths, geometry.material_slot, time_seconds);
      /* The default grey is a surface; it cannot stand in for a volume shader. Name the
       * material the artist assigned, not the stand-in it was resolved to. */
      if (geometry.material_slot == DIRECT_DEFAULT_MATERIAL_PATH) {
        throw std::invalid_argument("Volume " + source_path + " uses material " +
                                    (extracted.material_path.empty() ? std::string("(none)") :
                                                                       extracted.material_path) +
                                    ", which is not a Cycles material with a Volume output. "
                                    "Assign a Cycles material whose output has a volume shader "
                                    "connected.");
      }
      const auto material = std::find_if(
          snapshot.materials.begin(), snapshot.materials.end(),
          [&geometry](const MaterialSnapshot &item) {
            return item.source_path == geometry.material_slot;
          });
      if (material != snapshot.materials.end()) {
        for (std::string &notice :
             missing_volume_field_notices(source_path, *geometry.volume, *material))
        {
          if (std::find(snapshot.volume_field_notices.begin(),
                        snapshot.volume_field_notices.end(),
                        notice) == snapshot.volume_field_notices.end())
          {
            snapshot.volume_field_notices.push_back(std::move(notice));
          }
        }
      }
    }
    else {
      throw std::logic_error("Direct Cycles geometry classification returned an unsupported family");
    }
    /* Mesh, curve and point materials were resolved per primitive above. Keep the object's own
     * slot in step with them, so a non-Cycles object material names the stand-in, never a path
     * the adapter has no shader for. Only an already-resolved path is rewritten: resolving an
     * unused fallback here would list a material as swapped that nothing renders with. */
    if (family != GeometryFamily::Volume && !geometry.material_slot.empty()) {
      const auto resolved = material_paths.find(geometry.material_slot);
      if (resolved != material_paths.end()) {
        geometry.material_slot = resolved->second;
      }
    }
    geometry_ordinals.emplace(geometry.geometry_id, scene_ordinal);
    snapshot.geometry.push_back(std::move(geometry));

    ObjectSnapshot object;
    object.source_path = source_path;
    object.geometry_id = snapshot.geometry.back().geometry_id;
    object.object_to_world = snapshot.geometry.back().object_to_world;
    object.motion = std::move(object_motion);
    object.visibility = parent_visibility;
    object.pass_id = parent_pass_id;
    object.receiver_light_set = parent_receiver_light_set;
    object.asset_name = parent_asset_name;
    object_ordinals.emplace(object.source_path, scene_ordinal);
    snapshot.objects.push_back(std::move(object));
  }

  if (!packed_state.inputs.empty()) {
    PackedSnapshotExtraction packed_snapshot = materialize_packed_instances(packed_state, interrupt);
    for (size_t index = 0; index < packed_snapshot.geometry.size(); ++index) {
      GeometrySnapshot &geometry = packed_snapshot.geometry[index];
      for (std::string &material_path : geometry.mesh->material_paths) {
        material_path = resolve_bounded_material(
            snapshot, material_paths, material_path, time_seconds);
      }
      geometry_ordinals.emplace(geometry.geometry_id, packed_snapshot.geometry_ordinals[index]);
      snapshot.geometry.push_back(std::move(geometry));
    }
    for (size_t index = 0; index < packed_snapshot.objects.size(); ++index) {
      ObjectSnapshot &object = packed_snapshot.objects[index];
      object_ordinals.emplace(object.source_path, packed_snapshot.object_ordinals[index]);
      snapshot.objects.push_back(std::move(object));
    }
  }

  std::stable_sort(snapshot.geometry.begin(),
                   snapshot.geometry.end(),
                   [&geometry_ordinals](const GeometrySnapshot &left, const GeometrySnapshot &right) {
                     return geometry_ordinals.at(left.geometry_id) <
                            geometry_ordinals.at(right.geometry_id);
                   });
  std::stable_sort(snapshot.objects.begin(),
                   snapshot.objects.end(),
                   [&object_ordinals](const ObjectSnapshot &left, const ObjectSnapshot &right) {
                     return object_ordinals.at(left.source_path) < object_ordinals.at(right.source_path);
                   });

  OP_Node *camera_node = find_required_node(request.camera_path, "camera");
  OBJ_Node *camera_object = camera_node->castToOBJNode();
  OBJ_Camera *camera = camera_object ? camera_object->castToOBJCamera() : nullptr;
  if (!camera) {
    throw std::invalid_argument("Direct Cycles camera path is not a standard OBJ camera");
  }
  CameraSnapshot camera_snapshot{request.camera_path};
  camera_snapshot.camera_to_world = snapshot_transform(*camera, context);
  camera_snapshot.motion = snapshot_transform_motion(
      *camera, snapshot.frame, request, camera_snapshot.camera_to_world);
  const int projection = camera->PROJECTION(time_seconds);
  const double focal_mm = camera->FOCAL(time_seconds);
  camera_snapshot.near_clip = static_cast<float>(camera->getNEAR(time_seconds));
  camera_snapshot.far_clip = static_cast<float>(camera->getFAR(time_seconds));
  camera_snapshot.focal_distance = static_cast<float>(camera->FOCUS(time_seconds));
  camera_snapshot.aperture_size =
      request.use_depth_of_field ?
          camera_aperture_size_meters(focal_mm, camera->FSTOP(time_seconds)) :
          0.0f;
  if (projection == 0) {
    const double aperture_mm = camera->APERTURE(time_seconds);
    camera_snapshot.projection = CameraProjection::Perspective;
    camera_snapshot.fov_radians = perspective_fov_radians(focal_mm, aperture_mm);
  }
  else if (projection == 1) {
    camera_snapshot.projection = CameraProjection::Orthographic;
    camera_snapshot.orthographic_width = static_cast<float>(camera->ORTHOW(time_seconds));
  }
  else {
    throw std::invalid_argument(
        "Direct Cycles camera supports Perspective and Orthographic projection only");
  }
  snapshot.camera = camera_snapshot;

  std::vector<std::string> light_paths = request.light_paths;
  if (light_paths.empty() && !request.light_path.empty()) {
    light_paths.push_back(request.light_path);
  }
  if (light_paths.empty() && !request.allow_missing_source_objects) {
    throw std::invalid_argument("Direct Cycles requires at least one standard OBJ light");
  }
  for (const std::string &light_path : light_paths) {
    if (request.allow_missing_source_objects &&
        !find_optional_node(light_path, "light"))
    {
      /* The artist deleted this light. Dropping it from the snapshot is the update:
       * rebuild_scene_lights() sees the count change and repopulates the scene without
       * it. Throwing here instead would abandon the whole re-extraction, which is why
       * deleting a light used to leave the viewport lit by a light that was gone. */
      continue;
    }
    snapshot.lights.push_back(
        snapshot_light(light_path, time_seconds, context, request.respect_display_visibility));
  }

  snapshot.environment = snapshot_environment(request, time_seconds);
  snapshot.render.output_path = request.output_path;
  snapshot.render.exr_compression = request.exr_compression;
  snapshot.render.width = request.width;
  snapshot.render.height = request.height;
  snapshot.render.samples = request.samples;
  snapshot.render.time_limit = request.time_limit;
  snapshot.render.use_adaptive_sampling = request.use_adaptive_sampling;
  snapshot.render.adaptive_threshold = request.adaptive_threshold;
  snapshot.render.adaptive_min_samples = request.adaptive_min_samples;
  snapshot.render.max_bounces = request.max_bounces;
  snapshot.render.max_diffuse_bounces = request.max_diffuse_bounces;
  snapshot.render.max_glossy_bounces = request.max_glossy_bounces;
  snapshot.render.max_transmission_bounces = request.max_transmission_bounces;
  snapshot.render.max_volume_bounces = request.max_volume_bounces;
  snapshot.render.volume_step_rate = request.volume_step_rate;
  snapshot.render.volume_max_steps = request.volume_max_steps;
  snapshot.render.transparent_max_bounces = request.transparent_max_bounces;
  snapshot.render.use_denoise = request.use_denoise;
  snapshot.render.exposure = request.exposure;
  snapshot.render.transparent_background = request.transparent_background;
  snapshot.render.sample_clamp_direct = request.sample_clamp_direct;
  snapshot.render.sample_clamp_indirect = request.sample_clamp_indirect;
  snapshot.render.pixel_filter = request.pixel_filter;
  snapshot.render.pixel_filter_width = request.pixel_filter_width;
  snapshot.render.seed = request.seed;
  snapshot.render.use_light_tree = request.use_light_tree;
  snapshot.render.aovs = request.aovs;
  snapshot.render.aov_outputs = request.aov_outputs;
  snapshot.render.mist_start = request.mist_start;
  snapshot.render.mist_depth = request.mist_depth;
  snapshot.render.mist_falloff = request.mist_falloff;
  snapshot.render.motion_blur = request.motion_blur;
  snapshot.render.shutter_open = static_cast<float>(request.shutter_open);
  snapshot.render.shutter_close = static_cast<float>(request.shutter_close);
  snapshot.render.frames_per_second = static_cast<float>(CHgetManager()->getSamplesPerSec());
  snapshot.render.motion_samples = request.motion_samples;
  snapshot.validate(request.allow_missing_source_objects);

  if (interrupt && interrupt->opInterrupt(50)) {
    throw std::runtime_error("Direct Cycles scene extraction was cancelled");
  }
  return snapshot;
}

#if defined(CYCLES_HOUDINI_TESTING)
namespace testing {

HoudiniSceneSnapshot extract_packed_details_for_testing(
    const std::vector<PackedDetailExtractionRequest> &requests)
{
  PackedDetailExtractionState state;
  size_t next_scene_ordinal = 0;
  for (const PackedDetailExtractionRequest &request : requests) {
    discover_packed_detail_instances({request.detail,
                                      request.source_path,
                                      request.display_sop_path,
                                      request.render_sop_path,
                                      request.material_fallback_path,
                                      request.parent_to_world,
                                      request.visibility},
                                     state,
                                     next_scene_ordinal);
  }

  PackedSnapshotExtraction packed_snapshot = materialize_packed_instances(state, nullptr);
  HoudiniSceneSnapshot snapshot;
  snapshot.geometry = std::move(packed_snapshot.geometry);
  snapshot.objects = std::move(packed_snapshot.objects);
  return snapshot;
}

std::vector<bool> packed_motion_identity_stability_for_testing(
    const PackedDetailExtractionRequest &request)
{
  PackedDetailExtractionState state;
  size_t ordinal = 0;
  discover_packed_detail_instances({request.detail,
                                    request.source_path,
                                    request.display_sop_path,
                                    request.render_sop_path,
                                    request.material_fallback_path,
                                    request.parent_to_world,
                                    request.visibility},
                                   state,
                                   ordinal);
  std::vector<bool> result;
  for (const PackedInstanceInput &input : state.inputs) {
    result.push_back(input.motion_identity_stable && !input.stable_id.empty());
  }
  return result;
}

MeshSnapshot extract_mesh_detail_for_testing(const GU_Detail *detail,
                                             const std::string &material_fallback_path)
{
  if (!detail) {
    throw std::invalid_argument("Direct Cycles mesh extraction test seam received no detail");
  }
  return snapshot_mesh(*detail, material_fallback_path, nullptr);
}

VolumeSnapshot extract_volume_detail_for_testing(const GU_Detail *detail,
                                                 const std::string &material_fallback_path)
{
  if (!detail) {
    throw std::invalid_argument("Direct Cycles volume extraction test seam received no detail");
  }
  return snapshot_volume(*detail, material_fallback_path, nullptr).volume;
}

PointsSnapshot extract_point_detail_for_testing(const GU_Detail *detail,
                                                const std::string &material_fallback_path)
{
  if (!detail) {
    throw std::invalid_argument("Direct Cycles point extraction test seam received no detail");
  }
  return snapshot_points(*detail, material_fallback_path, nullptr);
}

}  // namespace testing
#endif

}  // namespace ccl::houdini
