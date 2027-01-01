/* SPDX-License-Identifier: Apache-2.0 */
#include "mesh.h"
#include "viewport_wireframe.h"
#include "scene/object.h"
#include "kernel/types.h"
#include "util/transform.h"
#include <pxr/imaging/hd/sceneDelegate.h>
#include <pxr/base/gf/vec4d.h>
#include <cmath>

HDCYCLES_NAMESPACE_OPEN_SCOPE
void HdCyclesMesh::AppendWireframeVertices(HdSceneDelegate *delegate,
                                            const GfMatrix4d &worldToClip,
                                            double metersPerUnit,
                                            std::vector<std::array<float, 4>> &vertices) const
{
  if (!delegate || !std::isfinite(metersPerUnit) || metersPerUnit <= 0.0) return;
  // Query authored data rather than tessellated Cycles vertices. Reused shared
  // prototypes deliberately skip Populate(), so their local caches may be empty.
  const HdMeshTopology topology = delegate->GetMeshTopology(GetId());
  const VtValue value = delegate->Get(GetId(), HdTokens->points);
  if (!value.IsHolding<VtVec3fArray>()) return;
  const auto &points = value.UncheckedGet<VtVec3fArray>();
  const auto &counts = topology.GetFaceVertexCounts();
  const auto &indices = topology.GetFaceVertexIndices();
  const auto &holes = topology.GetHoleIndices();
  std::vector<std::pair<int, int>> edges;
  if (!BuildMeshCageEdges({counts.cdata(), counts.size()}, {indices.cdata(), indices.size()},
                          {holes.cdata(), holes.size()}, points.size(), edges)) return;
  for (size_t instance = 0; instance < std::min(_instanceCount, _instances.size()); ++instance) {
    const CCL_NS::Object *object = _instances[instance];
    if (!object || !(object->get_visibility() & PATH_RAY_VISIBILITY_CAMERA)) continue;
    const CCL_NS::Transform transform = object->get_tfm();
    for (const auto &[a, b] : edges) {
      std::array<float, 4> clip[2];
      bool finite = true;
      int endpoint = 0;
      for (int index : {a, b}) {
        const auto &p = points[index];
        const auto world = CCL_NS::transform_point(&transform, CCL_NS::make_float3(p[0], p[1], p[2]));
        const GfVec4d projected = GfVec4d(world.x / metersPerUnit, world.y / metersPerUnit,
                                         world.z / metersPerUnit, 1.0) * worldToClip;
        for (int component = 0; component < 4; ++component) {
          clip[endpoint][component] = float(projected[component]);
          finite &= std::isfinite(clip[endpoint][component]);
        }
        ++endpoint;
      }
      if (finite) {
        vertices.push_back(clip[0]);
        vertices.push_back(clip[1]);
      }
    }
  }
}
HDCYCLES_NAMESPACE_CLOSE_SCOPE
