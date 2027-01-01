/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include "config.h"
#include <pxr/imaging/hd/dataSource.h>
#include <pxr/usd/sdf/path.h>
#include <vector>

PXR_NAMESPACE_OPEN_SCOPE
class HdSceneDelegate;
PXR_NAMESPACE_CLOSE_SCOPE

HDCYCLES_NAMESPACE_OPEN_SCOPE

class GeometryLight {
 public:
  void Sync(HdCyclesSession *session,
             CCL_NS::Scene *scene,
             PXR_NS::HdSceneDelegate *delegate,
             const PXR_NS::SdfPath &id,
             const PXR_NS::HdContainerDataSourceHandle &prim,
             CCL_NS::Geometry *geometry,
             const std::vector<CCL_NS::Object *> &instances);
  void Finalize(HdCyclesSession *session, CCL_NS::Scene *scene,
                 const PXR_NS::SdfPath &id);

 private:
  void SyncImpl(HdCyclesSession *session,
                 CCL_NS::Scene *scene,
                 PXR_NS::HdSceneDelegate *delegate,
                 const PXR_NS::SdfPath &id,
                 const PXR_NS::HdContainerDataSourceHandle &prim,
                 CCL_NS::Geometry *geometry,
                 const std::vector<CCL_NS::Object *> &instances);
  CCL_NS::Shader *_shader = nullptr;
  bool _isLight = false;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
