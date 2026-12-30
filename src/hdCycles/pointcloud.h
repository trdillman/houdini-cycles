/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include "geometry.h"

#include <pxr/imaging/hd/points.h>

HDCYCLES_NAMESPACE_OPEN_SCOPE

class HdCyclesPoints final : public HdCyclesGeometry<PXR_NS::HdPoints, CCL_NS::PointCloud> {
 public:
  HdCyclesPoints(const PXR_NS::SdfPath &rprimId
#if PXR_VERSION < 2102
                 ,
                 const PXR_NS::SdfPath &instancerId = {}
#endif
  );
  ~HdCyclesPoints() override;

  PXR_NS::HdDirtyBits GetInitialDirtyBitsMask() const override;

  void RefreshMotionForShutter(PXR_NS::HdSceneDelegate *, double, double, CCL_NS::Scene *) const;

 private:
  PXR_NS::HdDirtyBits _PropagateDirtyBits(PXR_NS::HdDirtyBits bits) const override;

  void Populate(PXR_NS::HdSceneDelegate *sceneDelegate,
                PXR_NS::HdRenderParam *renderParam,
                PXR_NS::HdDirtyBits dirtyBits,
                bool &rebuild) override;

  bool PopulatePoints(PXR_NS::HdSceneDelegate *sceneDelegate);
  bool PopulateWidths(PXR_NS::HdSceneDelegate *sceneDelegate);

  void PopulatePrimvars(PXR_NS::HdSceneDelegate *sceneDelegate);
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
