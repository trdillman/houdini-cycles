/* SPDX-FileCopyrightText: 2026 hdCycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "kernel/device/cpu/compat.h"
#include "kernel/device/cpu/globals.h"
#include "kernel/svm/node_types.h"
#include "kernel/svm/mx_pattern.h"

#include <cmath>
#include <iostream>
#include <stdexcept>

#ifdef HDCYCLES_TEST_OSL_RUNTIME
#  include <OSL/oslexec.h>
#  include <OSL/rendererservices.h>
#  include <OSL/shaderglobals.h>
#endif

namespace {
using namespace ccl;
void Require(const bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}
SVMInputFloat Scalar(const float value) { return {__float_as_uint(value)}; }
SVMInputFloat3 Vector(const float3 value)
{
  return {Scalar(value.x), Scalar(value.y), Scalar(value.z)};
}
float Error(const float3 a, const float3 b)
{
  return max(fabsf(a.x - b.x), max(fabsf(a.y - b.y), fabsf(a.z - b.z)));
}
SVMNodeMxNoise Noise(const NodeMxNoiseType type, const uint dimensions)
{
  SVMNodeMxNoise node{};
  node.noise_type = type;
  node.dimensions = dimensions;
  node.octaves = Scalar(3);
  node.lacunarity = Scalar(2);
  node.diminish = Scalar(.5f);
  node.jitter = Scalar(1);
  node.value_offset = 16;
  node.vector_offset = 17;
  return node;
}
float3 Evaluate(SVMNodeMxNoise node, const float3 p, float *value = nullptr)
{
  float stack[SVM_STACK_SIZE] = {};
  node.position = Vector(p);
  svm_node_mx_noise(stack, node);
  if (value) *value = stack[16];
  return stack_load_float3(stack, 17);
}

void NoiseCausality()
{
  for (const uint dimensions : {2u, 3u}) {
    auto perlin = Noise(NODE_MX_NOISE_PERLIN, dimensions);
    auto fractal = Noise(NODE_MX_NOISE_FRACTAL, dimensions);
    const float3 p = make_float3(.234f, -.783f, 1.239f);
    const float3 first = Evaluate(perlin, p);
    float scalar;
    const float3 repeated = Evaluate(perlin, p, &scalar);
    Require(Error(first, repeated) == 0 && scalar == first.x, "Perlin float/vector contract failed");
    Require(Error(first, Evaluate(perlin, p + make_float3(.12f))) > .01f,
            "Perlin position did not affect native output");
    fractal.octaves = Scalar(1);
    Require(Error(first, Evaluate(fractal, p)) < 1e-6f, "One-octave fractal differs from Perlin");
    fractal.octaves = Scalar(5);
    Require(Error(first, Evaluate(fractal, p)) > .01f, "Octaves did not affect native fractal");
    fractal.diminish = Scalar(0);
    Require(Error(first, Evaluate(fractal, p)) < 1e-6f, "Zero diminish did not remove higher octaves");
    if (dimensions == 2) {
      Require(Error(first, Evaluate(perlin, p + make_float3(0, 0, 6))) == 0,
              "2D Perlin incorrectly depends on Z");
    }
  }
}

void CellAndWorley()
{
  for (const uint dimensions : {2u, 3u}) {
    auto cell = Noise(NODE_MX_NOISE_CELL, dimensions);
    const float3 p = make_float3(-1.7f, 2.1f, .2f);
    const float3 first = Evaluate(cell, p);
    Require(Error(first, Evaluate(cell, p + make_float3(.01f))) == 0,
            "Cell noise varies within an integer cell");
    Require(Error(first, Evaluate(cell, p + make_float3(1, 0, 0))) > .01f,
            "Cell index did not change actual noise");
    auto worley = Noise(NODE_MX_NOISE_WORLEY, dimensions);
    const float3 distance = Evaluate(worley, p);
    Require(distance.x >= 0 && distance.x <= distance.y && distance.y <= distance.z,
            "Worley F1/F2/F3 are not sorted finite distances");
    worley.jitter = Scalar(0);
    Require(Error(distance, Evaluate(worley, p)) > .01f, "Worley jitter did not affect native output");
    worley.style = 1;
    Require(Error(distance, Evaluate(worley, p)) > .01f, "Worley solid style did not select cell noise");
  }
}

void FlakeCoverage()
{
  SVMNodeMxFlake node{};
  node.size = Scalar(.1f); node.roughness = Scalar(.2f);
  node.normal = Vector(make_float3(0, 0, 1)); node.tangent = Vector(make_float3(1, 0, 0));
  node.bitangent = Vector(zero_float3());
  node.id_offset = 0; node.rand_offset = 1; node.presence_offset = 2; node.normal_offset = 3;
  int present = 0, varied_normals = 0;
  for (int i = 0; i < 64; ++i) {
    node.position = Vector(make_float3(i * .037f, .173f, -.29f));
    float stack[SVM_STACK_SIZE] = {};
    node.coverage = Scalar(0);
    svm_node_mx_flake(stack, node);
    Require(stack[2] == 0 && Error(stack_load_float3(stack, 3), make_float3(0, 0, 1)) == 0,
            "Zero coverage still produced a flake");
    node.coverage = Scalar(1);
    svm_node_mx_flake(stack, node);
    present += stack[2] > 0;
    const float3 normal = stack_load_float3(stack, 3);
    Require(std::isfinite(len(normal)) && fabsf(len(normal) - 1) < 1e-5f,
            "Flake normal is not finite and normalized");
    varied_normals += Error(normal, make_float3(0, 0, 1)) > .01f;
  }
  Require(present > 16 && varied_normals > 16, "Coverage/roughness did not produce real flakes");
}

SVMNodeMxHextile Hex(const NodeMxHextileMode mode)
{
  SVMNodeMxHextile node{};
  node.mode = mode;
  node.rotation = Scalar(1); node.rotation_range = Vector(make_float3(0, 360, 0));
  node.rand_rotation = Scalar(.5f); node.scale = Scalar(1);
  node.scale_range = Vector(make_float3(.5f, 2, 0)); node.rand_scale = Scalar(.3f);
  node.offset = Scalar(1); node.offset_range = Vector(make_float3(0, 1, 0));
  node.seed = Scalar(4); node.direction_angle = Scalar(.2f); node.luminance = Vector(one_float3());
  node.falloff = Scalar(.5f); node.falloff_contrast = Scalar(.5f); node.exponent = Scalar(7);
  node.coord1_offset = 16; node.coord2_offset = 25; node.coord3_offset = 34;
  node.weights_offset = 43; node.rotations_offset = 52; node.blend_offset = 61; node.hex_weights_offset = 70;
  return node;
}

void HexCoordinatesAndDerivatives()
{
  for (const auto mode : {NODE_MX_HEXTILE_MATERIALX, NODE_MX_HEXTILE_KARMA}) {
    auto node = Hex(mode);
    const float3 p = make_float3(.321f, -.417f, 0);
    node.vector = Vector(p);
    float plain[SVM_STACK_SIZE] = {}, dual[SVM_STACK_SIZE] = {};
    svm_node_mx_hextile<float3>(plain, node);
    const float3 weights = stack_load_float3(plain, node.weights_offset);
    const float3 blend = stack_load_float3(plain, node.blend_offset);
    Require(fabsf(weights.x + weights.y + weights.z - 1) < 1e-5f &&
            fabsf(blend.x + blend.y + blend.z - 1) < 1e-5f, "Hex weights do not form a partition");
    node.vector.x.bits = SVM_INPUT_STACK_OFFSET_MASK | 0;
    const float3 dx = make_float3(.001f, 0, 0), dy = make_float3(0, .001f, 0);
    stack_store(dual, 0, dual3(p, dx, dy));
    svm_node_mx_hextile<dual3>(dual, node);
    const dual3 coords = stack_load<dual3>(dual, node.coord1_offset);
    Require(Error(coords.val, stack_load_float3(plain, node.coord1_offset)) < 1e-6f,
            "Derivative hex path changed the coordinate value");
    node.vector = Vector(p + dx);
    float shifted[SVM_STACK_SIZE] = {};
    svm_node_mx_hextile<float3>(shifted, node);
    Require(Error(coords.dx, stack_load_float3(shifted, node.coord1_offset) - coords.val) < 1e-5f,
            "Hex analytic derivatives do not match the actual texture transform");
  }
}

#ifdef HDCYCLES_TEST_OSL_RUNTIME
void OslNoiseParity(const char *directory)
{
  OSL::RendererServices renderer;
  OSL::ShadingSystem shading(&renderer);
  shading.attribute("searchpath:shader", directory);
  const char *outputs[] = {"Value", "Vector", "ID", "Rand", "Presence", "FlakeNormal",
                           "Coord1", "Coord2", "Coord3", "Weights", "Rotations", "Blend", "HexWeights"};
  shading.attribute("renderer_outputs", OSL::TypeDesc(OSL::TypeDesc::STRING, 13), outputs);
  auto *thread = shading.create_thread_info();
  auto *context = shading.get_context(thread);
  const char *types[] = {"perlin", "fractal", "cell", "worley"};
  for (uint type = 0; type < 4; ++type) {
    for (uint dimensions : {2u, 3u}) {
      auto node = Noise(NodeMxNoiseType(type), dimensions);
      auto group = shading.ShaderGroupBegin("mx_pattern_test");
      shading.Parameter(*group, "noise_type", std::string(types[type]), OSL::ParamHints::none);
      shading.Parameter(*group, "dimensions", std::string(dimensions == 2 ? "2D" : "3D"),
                        OSL::ParamHints::none);
      Require(shading.Shader(*group, "surface", "node_mx_noise", "pattern"), "Actual OSL shader failed to load");
      Require(shading.ShaderGroupEnd(*group), "Actual OSL shader group failed");
      float max_error = 0;
      for (int i = 0; i < 64; ++i) {
        const float3 p = make_float3(-1.37f + i * .079f, .783f - i * .023f, -.291f + i * .017f);
        OSL::ShaderGlobals globals{};
        globals.P = OSL::Vec3(p.x, p.y, p.z);
        Require(shading.execute(*context, *group, globals), "Actual OSL JIT evaluation failed");
        OSL::TypeDesc vector_type, value_type;
        const auto *v = static_cast<const float *>(shading.get_symbol(
            *context, OSL::ustring("pattern"), OSL::ustring("Vector"), vector_type));
        const auto *value = static_cast<const float *>(shading.get_symbol(
            *context, OSL::ustring("pattern"), OSL::ustring("Value"), value_type));
        Require(v && value, "Actual OSL outputs were not available");
        float svm_value;
        const float3 svm = Evaluate(node, p, &svm_value);
        max_error = max(max_error, max(Error(svm, make_float3(v[0], v[1], v[2])), fabsf(svm_value - *value)));
      }
      std::cout << "OSL/SVM " << types[type] << dimensions << " max_error=" << max_error << '\n';
      Require(max_error < 1e-5f, "Actual OSL and SVM noise patterns disagree");
    }
  }
  const auto output = [&](const char *name) {
    OSL::TypeDesc type;
    const auto *value = static_cast<const float *>(shading.get_symbol(
        *context, OSL::ustring("pattern"), OSL::ustring(name), type));
    Require(value != nullptr, "Actual OSL pattern output is missing");
    return value;
  };
  {
    auto group = shading.ShaderGroupBegin("mx_flake_test");
    shading.Parameter(*group, "Size", .1f, OSL::ParamHints::none);
    shading.Parameter(*group, "Roughness", .2f, OSL::ParamHints::none);
    shading.Parameter(*group, "Coverage", 1.0f, OSL::ParamHints::none);
    Require(shading.Shader(*group, "surface", "node_mx_flake", "pattern"), "Flake OSL load failed");
    Require(shading.ShaderGroupEnd(*group), "Flake OSL group failed");
    float max_error = 0;
    for (int i = 0; i < 64; ++i) {
      const float3 p = make_float3(i * .037f, .173f, -.29f);
      OSL::ShaderGlobals globals{};
      globals.P = OSL::Vec3(p.x, p.y, p.z); globals.N = OSL::Vec3(0, 0, 1);
      Require(shading.execute(*context, *group, globals), "Flake OSL execution failed");
      SVMNodeMxFlake node{};
      node.size = Scalar(.1f); node.roughness = Scalar(.2f); node.coverage = Scalar(1);
      node.position = Vector(p); node.normal = Vector(make_float3(0, 0, 1));
      node.tangent = Vector(make_float3(1, 0, 0)); node.bitangent = Vector(zero_float3());
      node.id_offset = 0; node.rand_offset = 1; node.presence_offset = 2; node.normal_offset = 3;
      float stack[SVM_STACK_SIZE] = {};
      svm_node_mx_flake(stack, node);
      Require(stack[0] == *output("ID"), "Flake OSL/SVM cell ID differs");
      max_error = max(max_error, max(fabsf(stack[1] - *output("Rand")),
                                     fabsf(stack[2] - *output("Presence"))));
      const float *normal = output("FlakeNormal");
      max_error = max(max_error, Error(stack_load_float3(stack, 3),
                                      make_float3(normal[0], normal[1], normal[2])));
    }
    std::cout << "OSL/SVM flake max_error=" << max_error << '\n';
    Require(max_error < 1e-5f, "Actual OSL/SVM flake patterns disagree");
  }
  for (const auto mode : {NODE_MX_HEXTILE_MATERIALX, NODE_MX_HEXTILE_KARMA}) {
    auto group = shading.ShaderGroupBegin("mx_hex_test");
    Require(shading.Shader(*group, "surface", "node_geometry", "coordinates"),
            "Production OSL Geometry input failed to load");
    shading.Parameter(*group, "mode", std::string(mode == NODE_MX_HEXTILE_KARMA ? "karma" : "materialx"),
                      OSL::ParamHints::none);
    shading.Parameter(*group, "RandScale", .3f, OSL::ParamHints::none);
    shading.Parameter(*group, "Seed", 4.0f, OSL::ParamHints::none);
    shading.Parameter(*group, "DirectionAngle", .2f, OSL::ParamHints::none);
    Require(shading.Shader(*group, "surface", "node_mx_hextile", "pattern"), "Hex OSL load failed");
    Require(shading.ConnectShaders(*group, "coordinates", "Position", "pattern", "Vector"),
            "Production OSL Geometry-to-Hex connection failed");
    Require(shading.ShaderGroupEnd(*group), "Hex OSL group failed");
    float max_error = 0;
    for (int i = 0; i < 64; ++i) {
      const float3 p = make_float3(.321f + i * .013f, -.417f + i * .017f, 0);
      OSL::ShaderGlobals globals{};
      globals.P = OSL::Vec3(p.x, p.y, p.z);
      Require(shading.execute(*context, *group, globals), "Hex OSL execution failed");
      auto node = Hex(mode); node.vector = Vector(p);
      float stack[SVM_STACK_SIZE] = {};
      svm_node_mx_hextile<float3>(stack, node);
      const char *names[] = {"Coord1", "Coord2", "Coord3", "Weights", "Rotations", "Blend", "HexWeights"};
      const uint offsets[] = {16, 25, 34, 43, 52, 61, 70};
      for (int j = 0; j < 7; ++j) {
        const float *value = output(names[j]);
        max_error = max(max_error, Error(stack_load_float3(stack, offsets[j]),
                                        make_float3(value[0], value[1], value[2])));
      }
    }
    std::cout << "OSL/SVM hex mode=" << mode << " max_error=" << max_error << '\n';
    Require(max_error < 2e-3f, "Actual OSL/SVM hex coordinates disagree");
  }
  shading.release_context(context);
  shading.destroy_thread_info(thread);
}
#endif
} // namespace

int main(int argc, char **argv)
{
  try {
    NoiseCausality(); CellAndWorley(); FlakeCoverage(); HexCoordinatesAndDerivatives();
#ifdef HDCYCLES_TEST_OSL_RUNTIME
    Require(argc == 2, "Pass the directory of actual compiled OSL shaders");
    OslNoiseParity(argv[1]);
#endif
    std::cout << "4 native MaterialX pattern kernel groups passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
