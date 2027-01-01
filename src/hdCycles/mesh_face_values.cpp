/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */
#include "mesh_face_values.h"
#include "attribute.h"
#include "scene/mesh.h"

#include <limits>
#include <cmath>
#include <pxr/base/gf/vec3d.h>
#include <pxr/base/gf/vec2f.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/gf/vec4f.h>
#include <pxr/imaging/hd/tokens.h>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

struct PolygonCorner {
  int index;
  GfVec2f uv;
};

bool ConvexPolygon(const HdMeshTopology &topology, size_t offset, int count,
                   const VtVec3fArray *points)
{
  if (!points || points->empty()) return false;
  const auto &indices = topology.GetFaceVertexIndices();
  if (offset + count > indices.size()) return false;
  GfVec3d normal(0);
  for (int i = 0; i < count; ++i) {
    const int a = indices[offset + i], b = indices[offset + (i + 1) % count];
    if (a < 0 || b < 0 || size_t(a) >= points->size() || size_t(b) >= points->size()) return false;
    normal += GfCross(GfVec3d((*points)[a]), GfVec3d((*points)[b]));
  }
  const double length = normal.GetLength();
  if (!std::isfinite(length) || length < 1.e-20) return false;
  normal /= length;
  bool positive = false;
  for (int i = 0; i < count; ++i) {
    const GfVec3d a((*points)[indices[offset + i]]),
                  b((*points)[indices[offset + (i + 1) % count]]),
                  c((*points)[indices[offset + (i + 2) % count]]);
    const double turn = GfDot(GfCross(b - a, c - b), normal);
    const double epsilon = 1.e-8 * (b - a).GetLength() * (c - b).GetLength();
    if (!std::isfinite(turn) || turn < -epsilon) return false;
    positive |= turn > epsilon;
  }
  return positive;
}

std::vector<PolygonCorner> PolygonCorners(int count, bool reversed,
                                        const HdMeshTopology &topology, size_t offset,
                                        const VtVec3fArray *points)
{
  std::vector<PolygonCorner> result;
  auto triangle = [&](PolygonCorner a, PolygonCorner b, PolygonCorner c) {
    result.push_back(a);
    result.push_back(reversed ? c : b);
    result.push_back(reversed ? b : c);
  };
  auto quad = [&](int a, int b, int c, int d) {
    const PolygonCorner corners[] = {
        {a, GfVec2f(0, 0)}, {b, GfVec2f(1, 0)}, {c, GfVec2f(1, 1)}, {d, GfVec2f(0, 1)}};
    triangle(corners[0], corners[1], corners[3]);
    triangle(corners[2], corners[3], corners[1]);
  };
  if (count > 4 && !ConvexPolygon(topology, offset, count, points)) return result;
  if (count >= 4) {
    // Native Karma's index strip starts at corner zero and alternates its
    // two sides inward. Every quad uses diagonal 1-3 and its own UV domain.
    quad(0, 1, 2, count - 1);
    int low = 2, high = count - 1;
    while (high - low + 1 >= 4) {
      quad(low, low + 1, high - 1, high);
      ++low;
      --high;
    }
    if (high - low + 1 == 3)
      triangle({low, GfVec2f(0, 0)}, {low + 1, GfVec2f(1, 0)}, {high, GfVec2f(0, 1)});
  }
  else if (count == 3) {
    triangle({0, GfVec2f(0, 0)}, {1, GfVec2f(1, 0)}, {2, GfVec2f(0, 1)});
  }
  return result;
}

template<typename Function>
void ForEachPolygon(const HdMeshTopology &topology, const VtIntArray &params,
                    const VtVec3fArray *points, Function function)
{
  const auto &counts = topology.GetFaceVertexCounts();
  std::vector<size_t> offsets(counts.size());
  size_t offset = 0;
  for (size_t i = 0; i < counts.size(); ++i) {
    offsets[i] = offset;
    offset += counts[i];
  }
  for (size_t i = 0; i < params.size();) {
    const int face = HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(params[i]);
    size_t end = i + 1;
    while (end < params.size() &&
           HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(params[end]) == face)
      ++end;
    if (face >= 0 && size_t(face) < counts.size() && counts[face] >= 3 &&
        end - i == size_t(counts[face] - 2))
    {
      function(i,
               offsets[face],
               PolygonCorners(counts[face], topology.GetOrientation() == HdTokens->leftHanded,
                              topology, offsets[face], points));
    }
    i = end;
  }
}

template<typename Array>
VtValue RemapCorners(const HdMeshTopology &topology, const VtIntArray &params, const Array &source,
                    const VtVec3fArray *points)
{
  if (source.size() != params.size() * 3)
    return VtValue();
  Array output = source;
  // Ask the actual Hydra utility where each authored corner landed. Unique
  // split 16-bit IDs also preserve repeated point indices and indexed seams;
  // deriving this map from vertex IDs would merge distinct authored corners.
  VtVec2fArray ids;
  for (int count : topology.GetFaceVertexCounts())
    for (int corner = 0; corner < count; ++corner) {
      const size_t id = ids.size();
      ids.push_back(GfVec2f(float(id & 65535), float(id >> 16)));
    }
  VtValue raw;
  HdMeshUtil util(&topology, SdfPath());
  if (!util.ComputeTriangulatedFaceVaryingPrimvar(
          ids.cdata(), ids.size(), HdTypeFloatVec2, &raw) ||
      !raw.IsHolding<VtVec2fArray>() || raw.GetArraySize() != source.size())
    return VtValue();
  std::vector<size_t> lookup(ids.size(), std::numeric_limits<size_t>::max());
  const auto &mapped = raw.UncheckedGet<VtVec2fArray>();
  for (size_t i = 0; i < mapped.size(); ++i) {
    const size_t id = size_t(mapped[i][0]) + (size_t(mapped[i][1]) << 16);
    if (id < lookup.size())
      lookup[id] = i;
  }
  ForEachPolygon(topology, params, points, [&](size_t triangle, size_t offset, const auto &corners) {
    for (size_t j = 0; j < corners.size(); ++j) {
      const size_t index = lookup[offset + corners[j].index];
      if (index < source.size())
        output[triangle * 3 + j] = source[index];
    }
  });
  return VtValue(output);
}

}  // namespace

void RemapMeshQuadTriangles(const HdMeshTopology &topology,
                            const VtIntArray &params,
                            VtVec3iArray &triangles,
                            const VtVec3fArray *points)
{
  if (triangles.size() != params.size())
    return;
  const auto &indices = topology.GetFaceVertexIndices();
  ForEachPolygon(topology, params, points, [&](size_t i, size_t offset, const auto &corners) {
    for (size_t j = 0; j < corners.size(); ++j)
      triangles[i + j / 3][j % 3] = indices[offset + corners[j].index];
  });
}

VtValue RemapMeshQuadCorners(const HdMeshTopology &topology,
                             const VtIntArray &params,
                             const VtValue &value,
                             const VtVec3fArray *points)
{
  if (value.IsHolding<VtFloatArray>())
    return RemapCorners(topology, params, value.UncheckedGet<VtFloatArray>(), points);
  if (value.IsHolding<VtVec2fArray>())
    return RemapCorners(topology, params, value.UncheckedGet<VtVec2fArray>(), points);
  if (value.IsHolding<VtVec3fArray>())
    return RemapCorners(topology, params, value.UncheckedGet<VtVec3fArray>(), points);
  if (value.IsHolding<VtVec4fArray>())
    return RemapCorners(topology, params, value.UncheckedGet<VtVec4fArray>(), points);
  if (value.IsHolding<VtIntArray>())
    return RemapCorners(topology, params, value.UncheckedGet<VtIntArray>(), points);
  return value;
}

void PopulateMeshFaceValues(Mesh *mesh,
                            const HdMeshTopology &topology,
                            HdMeshUtil &meshUtil,
                            const VtIntArray &params,
                            const VtIntArray &visibleFaces,
                            const VtIntArray &visibleCorners,
                            bool needFaceIndex,
                            bool needHitUv,
                            const VtVec3fArray *points)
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
    uv.resize(params.size() * 3);
    // Unsupported/non-convex faces retain their existing emitted triangle
    // domains until native shape-aware decomposition is installed.
    for (size_t i = 0; i < params.size(); ++i) {
      uv[3 * i] = GfVec2f(0, 0);
      uv[3 * i + 1] = GfVec2f(1, 0);
      uv[3 * i + 2] = GfVec2f(0, 1);
    }
    ForEachPolygon(topology, params, points, [&](size_t i, size_t, const auto &patchCorners) {
      for (size_t j = 0; j < patchCorners.size(); ++j)
        uv[3 * i + j] = patchCorners[j].uv;
    });
  }
  ApplyPrimvars(attributes, uvName, VtValue(uv), ATTR_ELEMENT_CORNER, ATTR_STD_NONE);
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
