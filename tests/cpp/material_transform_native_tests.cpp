/* SPDX-License-Identifier: Apache-2.0 */
#include "node_util.h"
#include "catalog_socket_defaults.h"
#include "houdini/material_graph_translator.h"
#include "houdini/houdini_material_catalog.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "util/transform.h"
#include "device/device.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "scene/svm.h"
#include "kernel/svm/node_types.h"
#include "util/profiling.h"
#include "util/progress.h"
#include "util/stats.h"
#include <pxr/base/gf/matrix4d.h>
#include <pxr/base/js/json.h>
#include <cmath>
#include <cstring>
#include <iostream>
#include <limits>
#include <stdexcept>

PXR_NAMESPACE_USING_DIRECTIVE
using namespace HdCycles;
using namespace ccl;
using namespace ccl::houdini;

namespace {
void RequirePoint(float3 actual, float3 expected)
{
  if (std::abs(actual.x - expected.x) > 1e-6f || std::abs(actual.y - expected.y) > 1e-6f ||
      std::abs(actual.z - expected.z) > 1e-6f) {
    throw std::runtime_error("Native texture-coordinate transform changed matrix convention");
  }
}

void CheckCompiledObjectCoordinates(Scene &scene, const Transform &authored, float3 expected)
{
  for (const bool enabled : {true, false}) {
    auto graph = make_unique<ShaderGraph>();
    auto *coordinates = graph->create_node<TextureCoordinateNode>();
    coordinates->set_ob_tfm(authored);
    coordinates->set_use_transform(enabled);
    auto *emission = graph->create_node<EmissionNode>();
    graph->connect(coordinates->output("Object"), emission->input("Color"));
    graph->connect(emission->output("Emission"), graph->output()->input("Surface"));
    graph->finalize(&scene);
    auto *shader = scene.create_node<Shader>();
    shader->set_graph(std::move(graph));
    shader->reference();
    shader->tag_update(&scene);
    Progress progress;
    SVMCompiler compiler(&scene, progress);
    array<int> bytecode;
    compiler.compile(shader, bytecode, 0);
    if (progress.get_error()) throw std::runtime_error(progress.get_error_message());
    size_t matches = 0;
    for (size_t offset = 0; offset + 1 + sizeof(SVMNodeTexCoord) / sizeof(int) <= bytecode.size(); ++offset) {
      if (bytecode[offset] != NODE_TEX_COORD) continue;
      SVMNodeTexCoord instruction;
      std::memcpy(&instruction, bytecode.data() + offset + 1, sizeof(instruction));
      if (instruction.texco_type != (enabled ? NODE_TEXCO_OBJECT_WITH_TRANSFORM : NODE_TEXCO_OBJECT)) continue;
      ++matches;
      if (enabled) {
        const size_t payload = offset + 1 + sizeof(instruction) / sizeof(int);
        if (payload + sizeof(PackedTransform) / sizeof(int) > bytecode.size()) {
          throw std::runtime_error("Compiled object coordinate matrix is truncated");
        }
        PackedTransform packed;
        std::memcpy(&packed, bytecode.data() + payload, sizeof(packed));
        const Transform inverse = make_transform(packed);
        // This checks the actual compiler payload against explicit analytic
        // world-to-object points, rather than calling transform_inverse here.
        RequirePoint(transform_point(&inverse, make_float3(2, 1, -1)), expected);
      }
    }
    if (matches != 1) throw std::runtime_error("SVM did not compile exactly one expected object coordinate instruction");
  }
}
}

int main()
{
  try {
    (void)TextureCoordinateNode::get_node_type();
    const auto &catalog = require_cycles_material_catalog_node("cycles::texture_coordinate::1.0");
    const auto &input = require_cycles_material_catalog_socket(catalog, "ob_tfm", MaterialCatalogSocketDirection::Input);
    if (!input.authorable || input.value_type != MaterialValueType::Transform) {
      throw std::runtime_error("Classic catalog omitted native transform socket");
    }
    // Exercise the exact helper used by native Sdr discovery, including nonidentity defaults.
    auto defaults = hdcycles::CatalogTransformDefault(JsParseString("[[0,-1,0,3],[1,0,0,4],[0,0,1,5]]"));
    auto defaults_graph = make_unique<ShaderGraph>();
    auto *defaults_node = defaults_graph->create_node<TextureCoordinateNode>();
    const auto &defaults_socket = *defaults_node->type->find_input(ustring("ob_tfm"));
    std::string diagnostic;
    if (!TrySetNodeValue(defaults_node, defaults_socket, defaults, &diagnostic)) throw std::runtime_error(diagnostic);
    const auto defaults_transform = defaults_node->get_transform(defaults_socket);
    RequirePoint(transform_point(&defaults_transform, make_float3(2, 1, -1)), make_float3(2, 6, 4));
    TransformSnapshot translated = TransformSnapshot::identity();
    translated.matrix[12] = 3; translated.matrix[13] = 4; translated.matrix[14] = 5;
    const TransformSnapshot rotated{{0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1}};
    TransformSnapshot combined = rotated;
    combined.matrix[12] = 3; combined.matrix[13] = 4; combined.matrix[14] = 5;
    const TransformSnapshot cases[] = {TransformSnapshot::identity(), translated, rotated, combined};
    const float3 expected[] = {make_float3(2, 1, -1), make_float3(5, 5, 4),
                              make_float3(-1, 2, -1), make_float3(2, 6, 4)};
    const float3 inverse_expected[] = {make_float3(2, 1, -1), make_float3(-1, -3, -6),
                                      make_float3(1, -2, -1), make_float3(-3, 1, -6)};
    Stats statistics;
    Profiler profiler;
    const auto devices = Device::available_devices(DEVICE_MASK_CPU);
    if (devices.empty()) throw std::runtime_error("Native coordinate compiler requires a CPU device");
    auto device = Device::create(devices.front(), statistics, profiler, true);
    if (!device || device->info.type != DEVICE_CPU) throw std::runtime_error("Coordinate compiler selected a non-CPU device");
    SceneParams parameters;
    parameters.shadingsystem = SHADINGSYSTEM_SVM;
    Scene scene(parameters, device.get());
    for (size_t index = 0; index < 4; ++index) {
      MaterialSnapshot source;
      source.graph.emplace();
      source.graph->nodes.push_back({"/coords", "cycles::texture_coordinate::1.0", "texture_coordinate",
          {make_catalog_material_input(catalog, "ob_tfm", cases[index])}});
      auto classic = build_native_material_graph(source);
      ShaderNode *node = nullptr;
      for (ShaderNode *candidate : classic->nodes) {
        if (candidate->type == TextureCoordinateNode::get_node_type()) node = candidate;
      }
      if (!node) throw std::runtime_error("Classic transform node was not constructed");
      const auto &socket = *node->type->find_input(ustring("ob_tfm"));
      const auto &native = node->get_transform(socket);
      RequirePoint(transform_point(&native, make_float3(2, 1, -1)), expected[index]);

      GfMatrix4d matrix(1.0);
      for (size_t row = 0; row < 4; ++row) {
        for (size_t column = 0; column < 4; ++column) matrix[row][column] = cases[index].matrix[row * 4 + column];
      }
      auto hydra_graph = make_unique<ShaderGraph>();
      auto *hydra = hydra_graph->create_node<TextureCoordinateNode>();
      std::string diagnostic;
      if (!TrySetNodeValue(hydra, socket, VtValue(matrix), &diagnostic)) throw std::runtime_error(diagnostic);
      const auto &usd = hydra->get_transform(socket);
      RequirePoint(transform_point(&usd, make_float3(2, 1, -1)), expected[index]);
      CheckCompiledObjectCoordinates(scene, native, inverse_expected[index]);
      CheckCompiledObjectCoordinates(scene, usd, inverse_expected[index]);
    }
    auto invalid = combined;
    invalid.matrix[12] = std::numeric_limits<float>::quiet_NaN();
    bool rejected = false;
    try { (void)make_catalog_material_input(catalog, "ob_tfm", invalid); }
    catch (const std::invalid_argument &) { rejected = true; }
    if (!rejected) throw std::runtime_error("Nonfinite transform was accepted");
    std::cout << "Actual classic/Hydra matrix storage and compiled SVM inverse coordinate sampling passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
