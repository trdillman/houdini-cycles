// SPDX-License-Identifier: Apache-2.0
#include "mesh_face_values.h"
#include "scene/mesh.h"
#include <iostream>
#include <pxr/base/gf/vec2f.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/gf/vec4f.h>
#include <pxr/imaging/hd/tokens.h>
#include <pxr/imaging/pxOsd/tokens.h>
#include <stdexcept>
#include <type_traits>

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
                  HdType type)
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
  result = HdCycles::RemapMeshQuadCorners(topology, params, result);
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
  HdCycles::RemapMeshQuadTriangles(topology, params, triangles);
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
  CheckCorners(topology, util, params, triangles, scalar, HdTypeFloat);
  CheckCorners(topology, util, params, triangles, integer, HdTypeInt32);
  CheckCorners(topology, util, params, triangles, uvValues, HdTypeFloatVec2);
  CheckCorners(topology, util, params, triangles, normalValues, HdTypeFloatVec3);
  CheckCorners(topology, util, params, triangles, rgbaValues, HdTypeFloatVec4);
  Mesh mesh;
  mesh.resize_mesh(points.size(), triangles.size());
  HdCycles::PopulateMeshFaceValues(&mesh, topology, util, params, {}, {}, true, true);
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

int main()
{
  try {
    for (bool reversed : {false, true})
      for (bool hole : {false, true})
        Check(reversed, hole);
    std::cout << "mesh_face_values_tests: actual quad diagonal, typed corner streams, native face "
                 "IDs/UV, holes and winding passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
