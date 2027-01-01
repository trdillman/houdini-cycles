/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include "light_filter.h"

#include <pxr/imaging/hd/light.h>
#include <pxr/base/gf/matrix4d.h>
#include <cstdint>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

class HdCyclesLight final : public PXR_NS::HdLight {
 public:
  HdCyclesLight(const PXR_NS::SdfPath &sprimId, const PXR_NS::TfToken &lightType);
  ~HdCyclesLight() override;

  PXR_NS::HdDirtyBits GetInitialDirtyBitsMask() const override;

  void Sync(PXR_NS::HdSceneDelegate *sceneDelegate,
            PXR_NS::HdRenderParam *renderParam,
            PXR_NS::HdDirtyBits *dirtyBits) override;

  void Finalize(PXR_NS::HdRenderParam *renderParam) override;

 private:
  void SyncImpl(PXR_NS::HdSceneDelegate *sceneDelegate,
                 PXR_NS::HdRenderParam *renderParam,
                 PXR_NS::HdDirtyBits *dirtyBits);
  void Initialize(PXR_NS::HdRenderParam *renderParam);

  void PopulateShaderGraph(PXR_NS::HdSceneDelegate *sceneDelegate);
  void SyncInstances(PXR_NS::HdSceneDelegate *sceneDelegate, CCL_NS::Scene *scene,
                     float metersPerUnit);
  void SyncCylinder(PXR_NS::HdSceneDelegate *sceneDelegate, CCL_NS::Scene *scene,
                    float metersPerUnit);

  CCL_NS::Object *_object = nullptr;
  CCL_NS::Light *_light = nullptr;
  CCL_NS::Mesh *_tubeMesh = nullptr;
  CCL_NS::Shader *_defaultShader = nullptr;
  CCL_NS::Shader *_domeMaterialSource = nullptr;
  CCL_NS::Shader *_domeMaterialShader = nullptr;
  PXR_NS::TfToken _lightType;
  PXR_NS::GfMatrix4d _lightTransform{1.0};
  std::vector<CCL_NS::Object *> _instances;
  uint32_t _instanceVisibility = 0;
  HdCyclesLightFilters _filters;
  PXR_NS::HdContainerDataSourceHandle _lightContainer;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
