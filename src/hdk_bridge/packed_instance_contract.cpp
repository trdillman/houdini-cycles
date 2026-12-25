/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0
 */

#include "houdini/packed_instance_contract.h"

#include <cmath>
#include <stdexcept>
#include <unordered_map>
#include <unordered_set>

namespace ccl::houdini {

namespace {

bool is_obj_path(const std::string &path)
{
  return path.rfind("/obj/", 0) == 0;
}

void require_finite_transform(const TransformSnapshot &transform, const char *role)
{
  for (const float value : transform.matrix) {
    if (!std::isfinite(value)) {
      throw std::invalid_argument(std::string("Direct Cycles packed ") + role +
                                  " transform must be finite");
    }
  }
}

std::string materialization_key(const PackedInstanceInput &input)
{
  std::string key = input.prototype_id + '\n' +
                    std::to_string(static_cast<int>(input.subdivision_scheme)) + ':' +
                    std::to_string(input.subdivision_level);
  for (const std::string &prototype_material_path : input.prototype_primitive_material_paths) {
    const std::string resolved_path = resolve_packed_material_path(
        input.material_override_path, prototype_material_path, input.material_fallback_path);
    key += '\n' + std::to_string(resolved_path.size()) + ':' + resolved_path;
  }
  return key;
}

}  // namespace

TransformSnapshot compose_houdini_transforms(const TransformSnapshot &local,
                                             const TransformSnapshot &parent)
{
  TransformSnapshot result;
  for (size_t row = 0; row < 4; ++row) {
    for (size_t column = 0; column < 4; ++column) {
      float value = 0.0f;
      for (size_t index = 0; index < 4; ++index) {
        value += local.matrix[row * 4 + index] * parent.matrix[index * 4 + column];
      }
      result.matrix[row * 4 + column] = value;
    }
  }
  return result;
}

std::string resolve_packed_material_path(const std::string &packed_material_override_path,
                                         const std::string &prototype_material_path,
                                         const std::string &fallback_material_path)
{
  if (!packed_material_override_path.empty()) {
    return packed_material_override_path;
  }
  if (!prototype_material_path.empty()) {
    return prototype_material_path;
  }
  if (!fallback_material_path.empty()) {
    return fallback_material_path;
  }
  throw std::invalid_argument(
      "Direct Cycles packed prototype primitive has no material and its packed/OBJ/ROP fallbacks are empty");
}

PackedInstancePlan plan_packed_instances(const std::vector<PackedInstanceInput> &inputs)
{
  if (inputs.empty()) {
    throw std::invalid_argument("Direct Cycles packed extraction requires at least one packed primitive");
  }

  PackedInstancePlan result;
  std::unordered_map<std::string, size_t> materialization_indices;
  std::unordered_set<std::string> source_identities;
  for (const PackedInstanceInput &input : inputs) {
    if (!is_obj_path(input.parent_source_path)) {
      throw std::invalid_argument("Direct Cycles packed primitive requires an /obj parent source");
    }
    if (input.prototype_id.empty()) {
      throw std::invalid_argument("Direct Cycles packed primitive has no stable prototype identity");
    }
    if (input.packed_primitive_index < 0) {
      throw std::invalid_argument("Direct Cycles packed primitive index must be non-negative");
    }
    if (input.pass_id < 0 || input.pass_id > 32767 || input.receiver_light_set > 63) {
      throw std::invalid_argument(
          "Direct Cycles packed object ID must be in [0, 32767] and receiver light set in [0, 63]");
    }
    if (input.subdivision_scheme != MeshSubdivisionScheme::None &&
        input.subdivision_scheme != MeshSubdivisionScheme::Bilinear &&
        input.subdivision_scheme != MeshSubdivisionScheme::CatmullClark)
    {
      throw std::invalid_argument("Direct Cycles packed subdivision scheme is unsupported");
    }
    if (input.subdivision_level < 1 || input.subdivision_level > 6) {
      throw std::invalid_argument("Direct Cycles packed subdivision level must be in [1, 6]");
    }
    if (input.prototype_primitive_material_paths.empty()) {
      throw std::invalid_argument(
          "Direct Cycles packed primitive has no discovered prototype mesh primitive materials");
    }
    require_finite_transform(input.parent_to_world, "parent");
    require_finite_transform(input.packed_to_parent, "primitive");

    const bool scoped_key = input.stable_id.rfind("id/", 0) == 0 ||
                            input.stable_id.rfind("prim/", 0) == 0;
    const std::string source_identity = input.parent_source_path + "/packed/" +
        (input.stable_id.empty() ? std::to_string(input.packed_primitive_index) :
         scoped_key ? input.stable_id : "id/" + input.stable_id);
    if (!source_identities.insert(source_identity).second) {
      throw std::invalid_argument("Direct Cycles packed extraction received duplicate packed source identity '" +
                                  source_identity + "'");
    }

    const auto [iterator, inserted] = materialization_indices.emplace(
        materialization_key(input), result.prototypes.size());
    if (inserted) {
      result.prototypes.push_back({input.prototype_id,
                                   "packed:" + input.prototype_id + ":material:" +
                                       std::to_string(result.prototypes.size()),
                                   input.parent_source_path,
                                   input.material_override_path,
                                   input.material_fallback_path,
                                   input.scene_ordinal,
                                   input.subdivision_scheme,
                                   input.subdivision_level});
    }

    result.instances.push_back(
        {source_identity,
         result.prototypes[iterator->second].geometry_id,
         compose_houdini_transforms(input.packed_to_parent, input.parent_to_world),
         input.motion,
         input.visibility,
         input.pass_id,
         input.receiver_light_set,
         input.asset_name.empty() ? input.parent_source_path : input.asset_name,
         input.scene_ordinal});
  }
  return result;
}

}  // namespace ccl::houdini
