/* SPDX-License-Identifier: Apache-2.0 */
#include "viewport_overlay.h"
#include "mesh.h"
#include <pxr/imaging/hd/renderIndex.h>
#include <cmath>

HDCYCLES_NAMESPACE_OPEN_SCOPE
void CaptureViewportWireframe(HdRenderIndex &index, const GfMatrix4d &worldToView,
                               const GfMatrix4d &projection, uint64_t sceneVersion,
                               double metersPerUnit, bool enabled, ViewportWireframeStore &store)
{
  ViewportWireframeKey key;
  std::copy_n(worldToView.GetArray(), 16, key.camera.begin());
  std::copy_n(projection.GetArray(), 16, key.camera.begin() + 16);
  key.scene_version = sceneVersion;
  key.meters_per_unit = metersPerUnit;
  key.enabled = enabled;
  for (double value : key.camera) if (!std::isfinite(value)) key.enabled = false;
  if (!store.NeedsUpdate(key)) return;
  std::vector<std::array<float, 4>> vertices;
  if (key.enabled) {
    const GfMatrix4d worldToClip = worldToView * projection;
    for (const SdfPath &id : index.GetRprimIds()) {
      if (const auto *mesh = dynamic_cast<const HdCyclesMesh *>(index.GetRprim(id))) {
        mesh->AppendWireframeVertices(index.GetSceneDelegateForRprim(id), worldToClip,
                                      metersPerUnit, vertices);
      }
    }
  }
  store.Publish(key, std::move(vertices));
}
HDCYCLES_NAMESPACE_CLOSE_SCOPE
