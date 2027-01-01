/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include "geometry.h"

#include <pxr/imaging/hd/mesh.h>
#include <pxr/imaging/hd/meshUtil.h>
#include <array>

HDCYCLES_NAMESPACE_OPEN_SCOPE

class HdCyclesMesh final : public HdCyclesGeometry<PXR_NS::HdMesh, CCL_NS::Mesh> {
 public:
  HdCyclesMesh(const PXR_NS::SdfPath &rprimId
#if PXR_VERSION < 2102
               ,
               const PXR_NS::SdfPath &instancerId = {}
#endif
  );
  ~HdCyclesMesh() override;

  PXR_NS::HdDirtyBits GetInitialDirtyBitsMask() const override;

  void Finalize(PXR_NS::HdRenderParam *renderParam) override;

  void AppendWireframeVertices(PXR_NS::HdSceneDelegate *delegate,
                                const PXR_NS::GfMatrix4d &worldToClip, double metersPerUnit,
                                std::vector<std::array<float, 4>> &vertices) const;

  // Called after camera selection, while the Cycles scene is locked.
  void RefreshMotionForShutter(PXR_NS::HdSceneDelegate *sceneDelegate,
                               double shutterOpen, double shutterClose,
                               CCL_NS::Scene *scene) const;

 private:
  PXR_NS::HdDirtyBits _PropagateDirtyBits(PXR_NS::HdDirtyBits bits) const override;

  void Populate(PXR_NS::HdSceneDelegate *sceneDelegate,
                PXR_NS::HdRenderParam *renderParam,
                PXR_NS::HdDirtyBits dirtyBits,
                bool &rebuild) override;

  void PopulatePoints(PXR_NS::HdSceneDelegate *sceneDelegate,
                      PXR_NS::HdRenderParam *renderParam);
  void PopulateNormals(PXR_NS::HdSceneDelegate *sceneDelegate) const;

  void PopulatePrimvars(PXR_NS::HdSceneDelegate *sceneDelegate);

  void PopulateTopology(PXR_NS::HdSceneDelegate *sceneDelegate);

  mutable double _sampledShutterOpen = 0.0;
  mutable bool _sampledUseMotionBlur = true;
  mutable bool _sampledMidpoint = false;
  mutable float _sampledBaseTime = 0.0f;
  mutable double _sampledShutterClose = 0.0;
  PXR_NS::HdMeshUtil _util;
  PXR_NS::HdMeshTopology _topology;
  PXR_NS::VtVec3fArray _framePoints;
  PXR_NS::VtVec3fArray _triangulationPoints;
  PXR_NS::VtIntArray _primitiveParams;
  PXR_NS::VtIntArray _splitVertices;
  PXR_NS::VtIntArray _visibleFaces;
  PXR_NS::VtIntArray _visibleCorners;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
