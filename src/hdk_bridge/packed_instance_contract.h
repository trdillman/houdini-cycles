/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0
 */

#pragma once

#include "houdini/scene_snapshot.h"

#include <string>
#include <vector>

namespace ccl::houdini {

/** A packed primitive after HDK-specific discovery but before prototype extraction. */
struct PackedInstanceInput {
  std::string parent_source_path;
  std::string prototype_id;
  int packed_primitive_index = -1;
  /* Artist id, scoped by parent_source_path; required for packed transform motion. */
  std::string stable_id;
  bool motion_identity_stable = true;
  /** Explicit outer packed shop_materialpath. Overrides every prototype primitive material. */
  std::string material_override_path;
  /** OBJ/ROP fallback used only when there is no explicit packed override. */
  std::string material_fallback_path;
  /** Ordered prototype primitive shop_materialpath values; empty values use the fallback. */
  std::vector<std::string> prototype_primitive_material_paths;
  TransformSnapshot parent_to_world = TransformSnapshot::identity();
  TransformSnapshot packed_to_parent = TransformSnapshot::identity();
  std::vector<TransformSnapshot> motion;
  unsigned int visibility = ~0u;
  int pass_id = 0;
  unsigned int receiver_light_set = 0;
  std::string asset_name;
  size_t scene_ordinal = 0;
  MeshSubdivisionScheme subdivision_scheme = MeshSubdivisionScheme::None;
  int subdivision_level = 2;
};

/** One reusable GeometrySnapshot to create for a native packed-detail identity. */
struct PackedPrototypePlan {
  std::string prototype_id;
  std::string geometry_id;
  std::string source_path;
  std::string material_override_path;
  std::string material_fallback_path;
  size_t first_scene_ordinal = 0;
  MeshSubdivisionScheme subdivision_scheme = MeshSubdivisionScheme::None;
  int subdivision_level = 2;
};

/** One ObjectSnapshot to create for a packed primitive. */
struct PackedObjectPlan {
  std::string source_path;
  std::string geometry_id;
  TransformSnapshot object_to_world = TransformSnapshot::identity();
  std::vector<TransformSnapshot> motion;
  unsigned int visibility = ~0u;
  int pass_id = 0;
  unsigned int receiver_light_set = 0;
  std::string asset_name;
  size_t scene_ordinal = 0;
};

struct PackedInstancePlan {
  std::vector<PackedPrototypePlan> prototypes;
  std::vector<PackedObjectPlan> instances;
};

/** Compose Houdini row-vector transforms, applying local before parent. */
TransformSnapshot compose_houdini_transforms(const TransformSnapshot &local,
                                             const TransformSnapshot &parent);

/** Resolve the material selected for a prototype primitive in one packed instance. */
std::string resolve_packed_material_path(const std::string &packed_material_override_path,
                                         const std::string &prototype_material_path,
                                         const std::string &fallback_material_path);

/**
 * Deduplicate packed materializations in source order without expanding geometry per instance.
 * An explicit outer packed material overrides prototype primitive materials. Different explicit
 * overrides (or fallback paths without an override) receive distinct materializations.
 */
PackedInstancePlan plan_packed_instances(const std::vector<PackedInstanceInput> &inputs);

}  // namespace ccl::houdini
