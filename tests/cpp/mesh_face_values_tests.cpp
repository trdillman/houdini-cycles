// SPDX-License-Identifier: Apache-2.0
#include "mesh_face_values.h"
#include "scene/mesh.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "device/device.h"
#include "util/profiling.h"
#include "util/stats.h"
#include <cmath>
#include <iostream>
#include <pxr/base/gf/vec2f.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/gf/vec4f.h>
#include <pxr/imaging/hd/tokens.h>
#include <pxr/imaging/pxOsd/tokens.h>
#include <stdexcept>
#include <type_traits>
#include <vector>

using namespace ccl;
PXR_NAMESPACE_USING_DIRECTIVE

void Require(bool value, const char *message)
{
  if (!value)
    throw std::runtime_error(message);
}

template<typename Array>
void CheckCorners(const HdMeshTopology &topology,
                  HdMeshUtil &util,
                  const VtIntArray &params,
                  const VtVec3iArray &triangles,
                  const Array &source,
                  HdType type,
                  const VtVec3fArray *points = nullptr)
{
  VtValue result;
  if constexpr (std::is_same_v<Array, VtIntArray>) {
    // H21's Hydra utility only accepts floating-point corner streams. Exercise
    // our integer permutation against the utility's actual unmodified indices.
    VtVec3iArray originalTriangles;
    VtIntArray originalParams;
    util.ComputeTriangleIndices(&originalTriangles, &originalParams);
    Array values;
    for (const auto &triangle : originalTriangles)
      for (int j = 0; j < 3; ++j)
        values.push_back(source[triangle[j]]);
    result = VtValue(values);
  }
  else {
    Require(
        util.ComputeTriangulatedFaceVaryingPrimvar(source.cdata(), source.size(), type, &result),
        "native Hydra triangulates authored corner values");
  }
  result = HdCycles::RemapMeshQuadCorners(topology, params, result, points);
  Require(result.IsHolding<Array>(), "corner remapping preserves its native value type");
  const auto &values = result.UncheckedGet<Array>();
  for (size_t i = 0; i < triangles.size(); ++i)
    for (int j = 0; j < 3; ++j) {
      Require(values[3 * i + j] == source[triangles[i][j]],
              "all authored corner values follow the actual emitted triangle indices");
    }
}

void Check(bool reversed, bool hole)
{
  // Nonplanar non-parallelogram quad: choosing the correct diagonal affects
  // actual geometry as well as its face parameters.
  const VtVec3fArray points{GfVec3f(-2, 0, 0),
                            GfVec3f(-1, 0, 0),
                            GfVec3f(-2, 1, 0),
                            GfVec3f(0, 0, 0),
                            GfVec3f(2, 0, 0),
                            GfVec3f(1.5, 1.25, 0.3),
                            GfVec3f(0, 1, 0)};
  HdMeshTopology topology(PxOsdOpenSubdivTokens->none,
                          reversed ? HdTokens->leftHanded : HdTokens->rightHanded,
                          VtIntArray{3, 4},
                          VtIntArray{0, 1, 2, 3, 4, 5, 6},
                          hole ? VtIntArray{0} : VtIntArray{});
  HdMeshUtil util(&topology, SdfPath("/Mesh"));
  VtVec3iArray triangles;
  VtIntArray params;
  util.ComputeTriangleIndices(&triangles, &params);
  const VtIntArray originalParams = params;
  HdCycles::RemapMeshQuadTriangles(topology, params, triangles, &points);
  Require(params == originalParams, "authored coarse face identifiers remain unchanged");
  const size_t firstQuad = hole ? 0 : 1;
  Require(triangles[firstQuad] == (reversed ? GfVec3i(3, 6, 4) : GfVec3i(3, 4, 6)) &&
              triangles[firstQuad + 1] == (reversed ? GfVec3i(5, 4, 6) : GfVec3i(5, 6, 4)),
          "actual native mesh indices use Karma's 1-3 quad diagonal with correct winding");
  if (!hole)
    Require(triangles[0] == (reversed ? GfVec3i(0, 2, 1) : GfVec3i(0, 1, 2)),
            "non-quad topology remains unchanged");
  VtFloatArray scalar;
  VtIntArray integer;
  VtVec2fArray uvValues;
  VtVec3fArray normalValues;
  VtVec4fArray rgbaValues;
  for (int i = 0; i < 7; ++i) {
    scalar.push_back(float(i + 0.25));
    integer.push_back(13 * i);
    uvValues.push_back(GfVec2f(i, -i));
    normalValues.push_back(GfVec3f(i, i + 1, i + 2));
    rgbaValues.push_back(GfVec4f(i, -i, i + 2, 0.5));
  }
  CheckCorners(topology, util, params, triangles, scalar, HdTypeFloat, &points);
  CheckCorners(topology, util, params, triangles, integer, HdTypeInt32, &points);
  CheckCorners(topology, util, params, triangles, uvValues, HdTypeFloatVec2, &points);
  CheckCorners(topology, util, params, triangles, normalValues, HdTypeFloatVec3, &points);
  CheckCorners(topology, util, params, triangles, rgbaValues, HdTypeFloatVec4, &points);
  Mesh mesh;
  mesh.resize_mesh(points.size(), triangles.size());
  HdCycles::PopulateMeshFaceValues(&mesh, topology, util, params, {}, {}, true, true, &points);
  const auto *face = mesh.attributes.find(ustring("hdcycles:face_index"));
  const auto *uv = mesh.attributes.find(ustring("hdcycles:hituv"));
  Require(face && uv && uv->size == int(3 * triangles.size()) && uv->data_sizeof() == 8,
          "named face parameters reach actual native Mesh corner storage");
  for (size_t i = 0; i < triangles.size(); ++i) {
    const int authored = HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(params[i]);
    Require(face->data<float>()[i] == authored + 1, "original polygon numbering survives holes");
    for (int j = 0; j < 3; ++j) {
      const int vertex = triangles[i][j];
      const float2 actual = uv->data<float2>()[3 * i + j];
      const float x = authored == 0 ? float(vertex == 1) : float(vertex == 4 || vertex == 5);
      const float y = authored == 0 ? float(vertex == 2) : float(vertex >= 5);
      Require(actual.x == x && actual.y == y,
              "authored canonical face UVs follow the correct emitted vertex order");
    }
  }
  HdCycles::PopulateMeshFaceValues(&mesh, topology, util, params, {}, {}, false, false);
  Require(!mesh.attributes.find(ustring("hdcycles:face_index")) &&
              !mesh.attributes.find(ustring("hdcycles:hituv")),
          "unused computed attributes are removed");
}

void CheckNgon(int count, bool reversed, bool hole)
{
  // Explicit native Karma index sequences independently established by the
  // dual hitP/hitUV render probes, not generated by the implementation helper.
  const std::vector<std::vector<int>> strips = {
      {0, 1, 4, 2, 4, 1, 2, 3, 4},
      {0, 1, 5, 2, 5, 1, 2, 3, 5, 4, 5, 3},
      {0, 1, 6, 2, 6, 1, 2, 3, 6, 5, 6, 3, 3, 4, 5},
      {0, 1, 7, 2, 7, 1, 2, 3, 7, 6, 7, 3, 3, 4, 6, 5, 6, 4},
      {0, 1, 8, 2, 8, 1, 2, 3, 8, 7, 8, 3, 3, 4, 7, 6, 7, 4, 4, 5, 6}};
  VtIntArray authored;
  for (int i = 0; i < count + 3; ++i)
    authored.push_back(i);
  HdMeshTopology topology(PxOsdOpenSubdivTokens->none,
                          reversed ? HdTokens->leftHanded : HdTokens->rightHanded,
                          VtIntArray{3, count},
                          authored,
                          hole ? VtIntArray{0} : VtIntArray{});
  HdMeshUtil util(&topology, SdfPath("/Ngon"));
  VtVec3fArray points{GfVec3f(-3, 0, 0), GfVec3f(-2, 0, 0), GfVec3f(-3, 1, 0)};
  for (int i = 0; i < count; ++i) {
    const float angle = 6.28318530718f * i / count;
    points.push_back(GfVec3f(std::cos(angle), std::sin(angle), 0));
  }
  VtVec3iArray triangles;
  VtIntArray params;
  util.ComputeTriangleIndices(&triangles, &params);
  HdCycles::RemapMeshQuadTriangles(topology, params, triangles, &points);
  const auto &expected = strips[count - 5];
  const size_t first = hole ? 0 : 1;
  for (size_t i = 0; i < expected.size(); i += 3)
    Require(triangles[first + i / 3] ==
                (reversed ? GfVec3i(3 + expected[i], 3 + expected[i + 2], 3 + expected[i + 1]) :
                            GfVec3i(3 + expected[i], 3 + expected[i + 1], 3 + expected[i + 2])),
            "actual n-gon geometry follows independently probed native quad-strip indices");
  VtVec3fArray values;
  for (int i = 0; i < count + 3; ++i)
    values.push_back(GfVec3f(i, -i, i + .5f));
  CheckCorners(topology, util, params, triangles, values, HdTypeFloatVec3, &points);
  Mesh mesh;
  mesh.resize_mesh(count + 3, triangles.size());
  HdCycles::PopulateMeshFaceValues(&mesh, topology, util, params, {}, {}, true, true, &points);
  const auto *face = mesh.attributes.find(ustring("hdcycles:face_index"));
  const auto *uv = mesh.attributes.find(ustring("hdcycles:hituv"));
  const GfVec2f canonical[] = {
      GfVec2f(0, 0), GfVec2f(1, 0), GfVec2f(0, 1), GfVec2f(1, 1), GfVec2f(0, 1), GfVec2f(1, 0)};
  for (size_t i = 0; i < expected.size() / 3; ++i) {
    Require(face->data<float>()[first + i] == 2, "n-gon authored face ID survives holes");
    for (int j = 0; j < 3; ++j) {
      // A final unpaired triangle has canonical 00,10,01 as every patch's
      // first triangle; each subsequent quad resets its canonical domain.
      const int corner = reversed && j ? 3 - j : j;
      const size_t parity = i % 2;
      const GfVec2f expectedUv = canonical[parity * 3 + corner];
      const auto actual = uv->data<float2>()[3 * (first + i) + j];
      Require(actual.x == expectedUv[0] && actual.y == expectedUv[1],
              "n-gon quad-strip patches reset canonical UVs without smoothing across seams");
    }
  }
}

void CheckRepeatedPointCorners(bool reversed)
{
  HdMeshTopology topology(PxOsdOpenSubdivTokens->none,
                          reversed ? HdTokens->leftHanded : HdTokens->rightHanded,
                          VtIntArray{4},
                          VtIntArray{0, 1, 2, 1});
  HdMeshUtil util(&topology, SdfPath("/RepeatedPoint"));
  VtVec3iArray triangles;
  VtIntArray params;
  util.ComputeTriangleIndices(&triangles, &params);
  VtValue raw;
  const VtFloatArray authored{10, 20, 30, 40};
  Require(util.ComputeTriangulatedFaceVaryingPrimvar(
              authored.cdata(), authored.size(), HdTypeFloat, &raw),
          "native triangulation accepts distinct corners sharing one point");
  const auto result = HdCycles::RemapMeshQuadCorners(topology, params, raw).Get<VtFloatArray>();
  const float expected[] = {10, 20, 40, 30, 40, 20};
  for (int triangle = 0; triangle < 2; ++triangle)
    for (int corner = 0; corner < 3; ++corner)
      Require(result[3 * triangle + corner] ==
                  expected[3 * triangle + (reversed && corner ? 3 - corner : corner)],
              "point-index reuse preserves independent indexed face-varying seams");
}

void CheckConcave(int count, bool reversed)
{
  const VtVec3fArray points = count == 5 ? VtVec3fArray{GfVec3f(-1, -1, 0),
                                                        GfVec3f(1, -1, 0),
                                                        GfVec3f(-.3, 0, 0),
                                                        GfVec3f(1, 1, 0),
                                                        GfVec3f(-1, 1, 0)} :
                                           VtVec3fArray{GfVec3f(-1, -1, 0),
                                                        GfVec3f(1, -1, 0),
                                                        GfVec3f(.3, -.25, 0),
                                                        GfVec3f(1, 1, 0),
                                                        GfVec3f(.1, .6, 0),
                                                        GfVec3f(-1, 1, 0),
                                                        GfVec3f(-.7, 0, 0)};
  VtIntArray indices;
  for (int i = 0; i < count; ++i)
    indices.push_back(i);
  HdMeshTopology topology(PxOsdOpenSubdivTokens->none,
                          reversed ? HdTokens->leftHanded : HdTokens->rightHanded,
                          VtIntArray{count},
                          indices);
  HdMeshUtil util(&topology, SdfPath("/Concave"));
  VtVec3iArray triangles;
  VtIntArray params;
  util.ComputeTriangleIndices(&triangles, &params);
  const auto original = triangles;
  HdCycles::RemapMeshQuadTriangles(topology, params, triangles, &points);
  // Native Karma hitP/UV probes independently verify these corner domains,
  // including the thin final patch of the seven-corner case at 384 pixels.
  VtVec3iArray expected = count == 5 ?
                              VtVec3iArray{GfVec3i(2, 3, 4), GfVec3i(0, 2, 4), GfVec3i(0, 1, 2)} :
                              VtVec3iArray{GfVec3i(4, 5, 6),
                                           GfVec3i(0, 1, 6),
                                           GfVec3i(2, 6, 1),
                                           GfVec3i(2, 3, 6),
                                           GfVec3i(4, 6, 3)};
  if (reversed)
    for (auto &triangle : expected)
      std::swap(triangle[1], triangle[2]);
  Require(triangles.size() == expected.size(),
          "concave decomposition emits exactly the native patch coverage");
  Mesh mesh;
  mesh.resize_mesh(count, triangles.size());
  HdCycles::PopulateMeshFaceValues(&mesh, topology, util, params, {}, {}, true, true, &points);
  const auto *uv = mesh.attributes.find(ustring("hdcycles:hituv"));
  for (size_t i = 0; i < triangles.size(); ++i) {
    const auto match = std::find(expected.begin(), expected.end(), triangles[i]);
    Require(match != expected.end(),
            "native shape-aware concave decomposition preserves the polygon boundary");
    const size_t patch = match - expected.begin();
    const bool secondQuadTriangle = count == 7 && (patch == 2 || patch == 4);
    const GfVec2f canonical[] = {
        GfVec2f(0, 0), GfVec2f(1, 0), GfVec2f(0, 1), GfVec2f(1, 1), GfVec2f(0, 1), GfVec2f(1, 0)};
    for (int j = 0; j < 3; ++j) {
      const auto value = uv->data<float2>()[3 * i + j];
      const auto want = canonical[(secondQuadTriangle ? 3 : 0) + (reversed && j ? 3 - j : j)];
      Require(value.x == want[0] && value.y == want[1],
              "concave patches retain independently verified canonical UV domains");
    }
  }
  VtVec3fArray cornerValues;
  for (int i = 0; i < count; ++i)
    cornerValues.push_back(GfVec3f(i, -i, .25f + i));
  CheckCorners(topology, util, params, triangles, cornerValues, HdTypeFloatVec3, &points);
  triangles = original;
  HdCycles::RemapMeshQuadTriangles(topology, params, triangles);
  Require(triangles == original, "missing actual points cannot silently authorize a convex strip");
}

void CheckConcaveQuad(int shift, bool reversed, bool hole)
{
  const GfVec3f original[] = {
      GfVec3f(-1, -1, 0), GfVec3f(1, -1, 0), GfVec3f(-.3, 0, 0), GfVec3f(-1, 1, 0)};
  VtVec3fArray points{GfVec3f(-2, -2, 0), GfVec3f(-1, -2, 0), GfVec3f(-2, -1, 0)};
  for (int i = 0; i < 4; ++i)
    points.push_back(original[(i + shift) % 4]);
  HdMeshTopology topology(PxOsdOpenSubdivTokens->none,
                          reversed ? HdTokens->leftHanded : HdTokens->rightHanded,
                          VtIntArray{3, 4}, VtIntArray{0, 1, 2, 3, 4, 5, 6},
                          hole ? VtIntArray{0} : VtIntArray{});
  HdMeshUtil util(&topology, SdfPath("/ConcaveQuad"));
  VtVec3iArray triangles;
  VtIntArray params;
  util.ComputeTriangleIndices(&triangles, &params);
  HdCycles::RemapMeshQuadTriangles(topology, params, triangles, &points);
  // Independent Divide SOP and GU native operation agree for all cyclic
  // shifts. Karma CPU UV and hitP renders establish these canonical domains.
  VtVec3iArray expected = shift % 2 ?
      VtVec3iArray{GfVec3i(3, 4, 6), GfVec3i(4, 5, 6)} :
      VtVec3iArray{GfVec3i(3, 4, 5), GfVec3i(5, 6, 3)};
  if (!hole) {
    VtVec3iArray withTriangle{GfVec3i(0, 1, 2)};
    for (const auto &triangle : expected)
      withTriangle.push_back(triangle);
    expected = withTriangle;
  }
  if (reversed)
    for (auto &triangle : expected)
      std::swap(triangle[1], triangle[2]);
  Require(triangles == expected, "concave quad uses exact native corner order without filling its notch");
  Mesh mesh;
  mesh.resize_mesh(points.size(), triangles.size());
  HdCycles::PopulateMeshFaceValues(&mesh, topology, util, params, {}, {}, true, true, &points);
  const auto *uv = mesh.attributes.find(ustring("hdcycles:hituv"));
  const GfVec2f canonical[] = {GfVec2f(0, 0), GfVec2f(1, 0), GfVec2f(0, 1)};
  for (size_t i = 0; i < triangles.size(); ++i)
    for (int j = 0; j < 3; ++j) {
      const auto value = uv->data<float2>()[3 * i + j];
      const auto want = canonical[reversed && j ? 3 - j : j];
      Require(value.x == want[0] && value.y == want[1],
              "each concave quad triangle resets its actual canonical UV domain");
    }
  VtFloatArray scalar;
  VtIntArray integer;
  VtVec2fArray vector2;
  VtVec3fArray vector3;
  VtVec4fArray vector4;
  for (int i = 0; i < 7; ++i) {
    scalar.push_back(.25f + i);
    integer.push_back(100 + i);
    vector2.push_back(GfVec2f(i, -i));
    vector3.push_back(GfVec3f(i, -i, .25f + i));
    vector4.push_back(GfVec4f(i, -i, .25f + i, 10 + i));
  }
  CheckCorners(topology, util, params, triangles, scalar, HdTypeFloat, &points);
  CheckCorners(topology, util, params, triangles, integer, HdTypeInt32, &points);
  CheckCorners(topology, util, params, triangles, vector2, HdTypeFloatVec2, &points);
  CheckCorners(topology, util, params, triangles, vector3, HdTypeFloatVec3, &points);
  CheckCorners(topology, util, params, triangles, vector4, HdTypeFloatVec4, &points);

  // A points-only edit can switch the same authored quad to a retained native
  // quad. Re-evaluating the corner map must then restore the 1-3 diagonal.
  points[3] = GfVec3f(-1, -1, 0);
  points[4] = GfVec3f(1, -1, 0);
  points[5] = GfVec3f(1, 1, 0);
  points[6] = GfVec3f(-1, 1, 0);
  util.ComputeTriangleIndices(&triangles, &params);
  HdCycles::RemapMeshQuadTriangles(topology, params, triangles, &points);
  const size_t first = hole ? 0 : 1;
  Require(triangles[first] == (reversed ? GfVec3i(3, 6, 4) : GfVec3i(3, 4, 6)) &&
              triangles[first + 1] == (reversed ? GfVec3i(5, 4, 6) : GfVec3i(5, 6, 4)),
          "deforming concave into convex restores the retained native quad and its corner streams");
}

void CheckLateMaterialDemand()
{
  Stats statistics;
  Profiler profiler;
  const auto devices = Device::available_devices(DEVICE_MASK_CPU);
  Require(!devices.empty(), "native CPU device is available for shader attribute requests");
  auto device = Device::create(devices.front(), statistics, profiler, true);
  Require(device && device->info.type == DEVICE_CPU, "late-demand check uses the actual CPU device");
  SceneParams parameters;
  parameters.shadingsystem = SHADINGSYSTEM_SVM;
  Scene scene(parameters, device.get());
  Shader *shader = scene.create_node<Shader>();
  shader->set_graph(make_unique<ShaderGraph>());
  shader->tag_update(&scene);
  Mesh *mesh = scene.create_node<Mesh>();
  array<Node *> materials;
  materials.push_back_slow(shader);
  mesh->set_used_shaders(materials);
  mesh->resize_mesh(3, 1);
  HdMeshTopology topology(PxOsdOpenSubdivTokens->none, HdTokens->rightHanded,
                          VtIntArray{3}, VtIntArray{0,1,2});
  HdMeshUtil util(&topology, SdfPath("/LateMaterial"));
  VtVec3iArray triangles;
  VtIntArray params;
  util.ComputeTriangleIndices(&triangles, &params);
  Require(!mesh->need_attribute(&scene, ustring("hdcycles:hituv")),
          "the initial material does not request computed face parameters");
  HdCycles::PopulateMeshFaceValues(mesh, topology, util, params, {}, {}, true, true);
  const auto *stored = mesh->attributes.find(ustring("hdcycles:hituv"));
  Require(stored && stored->data<float2>()[1].x == 1,
          "real face parameter values exist before any shader demand");
  auto graph = make_unique<ShaderGraph>();
  auto *attribute = graph->create_node<AttributeNode>();
  attribute->set_attribute(ustring("hdcycles:hituv"));
  auto *emission = graph->create_node<EmissionNode>();
  graph->connect(attribute->output("Vector"), emission->input("Color"));
  graph->connect(emission->output("Emission"), graph->output()->input("Surface"));
  shader->set_graph(std::move(graph));
  shader->need_update_attribute = false;
  shader->tag_update(&scene);
  Require(shader->need_update_attribute && mesh->need_attribute(&scene, ustring("hdcycles:hituv")),
          "an actual native shader graph edit schedules its newly requested geometry attributes");
  Require(mesh->attributes.find(ustring("hdcycles:hituv")) == stored &&
              stored->data<float2>()[1].x == 1,
          "the newly assigned shader finds real packed values without Rprim topology repopulation");
}

int main()
{
  try {
    for (bool reversed : {false, true})
      for (bool hole : {false, true}) {
        Check(reversed, hole);
        for (int count = 5; count <= 9; ++count)
          CheckNgon(count, reversed, hole);
      }
    for (bool reversed : {false, true})
      CheckRepeatedPointCorners(reversed);
    for (bool reversed : {false, true}) {
      CheckConcave(5, reversed);
      CheckConcave(7, reversed);
      for (bool hole : {false, true})
        for (int shift = 0; shift < 4; ++shift)
          CheckConcaveQuad(shift, reversed, hole);
    }
    CheckLateMaterialDemand();
    std::cout << "mesh_face_values_tests: actual quad/n-gon strip, typed corner streams, indexed "
                 "seams, native face IDs/UV, holes and winding passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
