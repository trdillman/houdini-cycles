/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */
#include "mesh_face_values.h"
#include "attribute.h"
#include "scene/mesh.h"

#include <pxr/base/gf/vec2f.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/gf/vec4f.h>
#include <pxr/imaging/hd/tokens.h>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

template<typename Function>
void ForEachQuad(const HdMeshTopology &topology, const VtIntArray &params, Function function)
{
  const auto &counts = topology.GetFaceVertexCounts();
  for (size_t i = 0; i < params.size(); ++i) {
    const int face = HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(params[i]);
    if (face >= 0 && size_t(face) < counts.size() && counts[face] == 4 && i + 1 < params.size() &&
        HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(params[i + 1]) == face)
    {
      function(i);
      ++i;
    }
  }
}

template<typename Array>
VtValue RemapCorners(const HdMeshTopology &topology, const VtIntArray &params, const Array &source)
{
  if (source.size() != params.size() * 3)
    return VtValue();
  Array output = source;
  const bool reversed = topology.GetOrientation() == HdTokens->leftHanded;
  // HdMeshUtil's right-handed quad is [0,1,2],[0,2,3]. Native Karma's
  // quad has diagonal 1-3: [0,1,3],[2,3,1]. Reverse each triangle for
  // left-handed topology. Apply the identical permutation to every corner
  // stream, including normals and texture coordinates.
  const int right[6] = {0, 1, 5, 2, 5, 1};
  // H21 emits left-handed quads [2,1,0],[2,0,3], preserving its
  // hidden diagonal edge convention, rather than swapping the last corners
  // of each right-handed triangle.
  const int left[6] = {2, 5, 1, 0, 1, 5};
  ForEachQuad(topology, params, [&](size_t triangle) {
    const size_t start = triangle * 3;
    for (int j = 0; j < 6; ++j)
      output[start + j] = source[start + (reversed ? left[j] : right[j])];
  });
  return VtValue(output);
}

}  // namespace

void RemapMeshQuadTriangles(const HdMeshTopology &topology,
                            const VtIntArray &params,
                            VtVec3iArray &triangles)
{
  if (triangles.size() != params.size())
    return;
  const bool reversed = topology.GetOrientation() == HdTokens->leftHanded;
  ForEachQuad(topology, params, [&](size_t i) {
    const GfVec3i first = triangles[i], second = triangles[i + 1];
    const int v0 = reversed ? first[2] : first[0], v1 = first[1],
              v2 = reversed ? first[0] : first[2], v3 = second[2];
    triangles[i] = reversed ? GfVec3i(v0, v3, v1) : GfVec3i(v0, v1, v3);
    triangles[i + 1] = reversed ? GfVec3i(v2, v1, v3) : GfVec3i(v2, v3, v1);
  });
}

VtValue RemapMeshQuadCorners(const HdMeshTopology &topology,
                             const VtIntArray &params,
                             const VtValue &value)
{
  if (value.IsHolding<VtFloatArray>())
    return RemapCorners(topology, params, value.UncheckedGet<VtFloatArray>());
  if (value.IsHolding<VtVec2fArray>())
    return RemapCorners(topology, params, value.UncheckedGet<VtVec2fArray>());
  if (value.IsHolding<VtVec3fArray>())
    return RemapCorners(topology, params, value.UncheckedGet<VtVec3fArray>());
  if (value.IsHolding<VtVec4fArray>())
    return RemapCorners(topology, params, value.UncheckedGet<VtVec4fArray>());
  if (value.IsHolding<VtIntArray>())
    return RemapCorners(topology, params, value.UncheckedGet<VtIntArray>());
  return value;
}

void PopulateMeshFaceValues(Mesh *mesh,
                            const HdMeshTopology &topology,
                            HdMeshUtil &meshUtil,
                            const VtIntArray &params,
                            const VtIntArray &visibleFaces,
                            const VtIntArray &visibleCorners,
                            bool needFaceIndex,
                            bool needHitUv)
{
  const bool subdivision = mesh->get_subdivision_type() != Mesh::SUBDIVISION_NONE;
  AttributeSet &attributes = subdivision ? mesh->subd_attributes : mesh->attributes;
  const ustring faceName("hdcycles:face_index"), uvName("hdcycles:hituv");
  attributes.remove(faceName);
  attributes.remove(uvName);
  if (needFaceIndex) {
    float *face = attributes.add(faceName, TypeFloat, ATTR_ELEMENT_FACE)->data_for_write<float>();
    const size_t count = subdivision ? visibleFaces.size() : params.size();
    for (size_t i = 0; i < count; ++i)
      face[i] = float((subdivision ? visibleFaces[i] :
                                     HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(params[i])) +
                      1);
  }
  if (!needHitUv)
    return;
  VtVec2fArray corners;
  for (int count : topology.GetFaceVertexCounts()) {
    for (int i = 0; i < count; ++i)
      corners.push_back(count == 4 ? GfVec2f(float(i == 1 || i == 2), float(i >= 2)) :
                                     GfVec2f(float(i == 1), float(i == 2)));
  }
  VtVec2fArray uv;
  if (subdivision) {
    // Dicing writes actual patch coordinates after generic corner interpolation,
    // including n-gon corner patches and authored-triangle parameter recovery.
    uv.reserve(visibleCorners.size());
    for (int corner : visibleCorners)
      uv.push_back(corners[corner]);
  }
  else {
    VtValue result;
    if (!meshUtil.ComputeTriangulatedFaceVaryingPrimvar(
            corners.cdata(), corners.size(), HdTypeFloatVec2, &result))
      return;
    result = RemapMeshQuadCorners(topology, params, result);
    if (!result.IsHolding<VtVec2fArray>())
      return;
    uv = result.UncheckedGet<VtVec2fArray>();
    for (size_t i = 0; i < params.size(); ++i) {
      const int face = HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(params[i]);
      if (topology.GetFaceVertexCounts()[face] > 4) {
        // Expose the real emitted triangle domain; native Karma's n-gon
        // decomposition requires an independent reference before equivalence.
        uv[3 * i] = GfVec2f(0);
        uv[3 * i + 1] = GfVec2f(1, 0);
        uv[3 * i + 2] = GfVec2f(0, 1);
      }
    }
  }
  ApplyPrimvars(attributes, uvName, VtValue(uv), ATTR_ELEMENT_CORNER, ATTR_STD_NONE);
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
