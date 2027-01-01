/* SPDX-License-Identifier: Apache-2.0 */
#include "node_util.h"
#include "uint_socket_value.h"
#include "catalog_socket_defaults.h"
#include "houdini/material_graph_translator.h"
#include "houdini/houdini_material_catalog.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include <pxr/base/tf/token.h>
#include <iostream>
#include <stdexcept>

PXR_NAMESPACE_USING_DIRECTIVE
using namespace HdCycles;
using namespace ccl;

int main()
{
  try {
    (void)AmbientOcclusionNode::get_node_type();
    for (const char *name : {"ambient_occlusion", "bevel", "raycast"}) {
      const NodeType *type = NodeType::find(ustring(name));
      if (!type) throw std::runtime_error("Missing native unsigned shader node");
      const SocketType *socket = type->find_input(ustring("trace_set_mask"));
      if (!socket || socket->type != SocketType::UINT) throw std::runtime_error("Missing native UINT input");
      const auto &catalog = houdini::require_cycles_material_catalog_node(std::string("cycles::") + name + "::1.0");
      for (const std::uint32_t mask : {0u, 0x80000000u, 0xffffffffu}) {
        auto graph = make_unique<ShaderGraph>();
        ShaderNode *node = graph->create_node(type);
        std::string diagnostic;
        if (!TrySetNodeValue(node, *socket, hdcycles::CatalogUnsignedDefault(std::to_string(mask).c_str()), &diagnostic) ||
            node->get_uint(*socket) != mask) throw std::runtime_error("Discovery unsigned default lost bits");
        if (!TrySetNodeValue(node, *socket, VtValue(std::to_string(mask)), &diagnostic) || node->get_uint(*socket) != mask) {
          throw std::runtime_error("Hydra unsigned string input lost bits: " + diagnostic);
        }
        if (!TrySetNodeValue(node, *socket, VtValue(TfToken("0xFFFFFFFF")), &diagnostic) || node->get_uint(*socket) != 0xffffffffu) {
          throw std::runtime_error("Hydra unsigned hexadecimal input lost bits");
        }
        if (!TrySetNodeValue(node, *socket, VtValue(mask), &diagnostic) || node->get_uint(*socket) != mask) {
          throw std::runtime_error("Native USD unsigned input lost bits");
        }
        if (TrySetNodeValue(node, *socket, VtValue(std::string("4294967296")), &diagnostic)) {
          throw std::runtime_error("Hydra unsigned overflow was accepted");
        }
        houdini::MaterialSnapshot source;
        source.graph.emplace();
        auto input = houdini::make_catalog_material_input(catalog, "trace_set_mask", mask);
        if (input.type != houdini::MaterialValueType::UnsignedInteger) throw std::runtime_error("Catalog lost unsigned input type");
        source.graph->nodes.push_back({"/test", std::string("cycles::") + name + "::1.0", name, {input}});
        auto classic = houdini::build_native_material_graph(source);
        bool found = false;
        for (const ShaderNode *item : classic->nodes) {
          if (item->type == type) {
            found = true;
            if (item->get_uint(*socket) != mask) throw std::runtime_error("Classic unsigned input lost bits");
          }
        }
        if (!found) throw std::runtime_error("Classic unsigned shader node not constructed");
      }
    }
    std::cout << "Native Hydra/catalog/classic unsigned socket masks passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
