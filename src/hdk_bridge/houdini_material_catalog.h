/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/scene_snapshot.h"

#include <string>
#include <vector>

namespace ccl::houdini {

enum class MaterialCatalogSocketDirection {
  Input,
  Output,
};

struct MaterialCatalogSocket {
  std::string raw_name;
  std::string authoring_name;
  std::string label;
  MaterialCatalogSocketDirection direction;
  std::string catalog_type;
  MaterialValueType value_type;
  bool authorable = false;
  std::string enum_json;
  bool linkable = false;
  bool connection_only = false;
};

struct MaterialCatalogNode {
  std::string operator_type;
  std::string runtime_type;
  std::string label;
  std::vector<MaterialCatalogSocket> sockets;
};

const MaterialCatalogNode &require_cycles_material_catalog_node(const std::string &operator_type);
const MaterialCatalogSocket &require_cycles_material_catalog_socket(
    const MaterialCatalogNode &node,
    const std::string &authoring_name,
    MaterialCatalogSocketDirection direction);
MaterialInputSnapshot make_catalog_material_input(const MaterialCatalogNode &node,
                                                  const std::string &authoring_name,
                                                  const MaterialValue &value);

}  // namespace ccl::houdini
