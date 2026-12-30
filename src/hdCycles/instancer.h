/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"

#include <pxr/base/gf/matrix4d.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/gf/vec4f.h>
#include <pxr/base/vt/array.h>
#include <pxr/imaging/hd/instancer.h>
#include <pxr/imaging/hd/timeSampleArray.h>

#include <string>
#include <unordered_map>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

class HdCyclesInstancer final : public PXR_NS::HdInstancer {
 public:
  using TransformSamples =
      PXR_NS::HdTimeSampleArray<PXR_NS::VtMatrix4dArray, 2>;

  HdCyclesInstancer(PXR_NS::HdSceneDelegate *delegate,
                    const PXR_NS::SdfPath &instancerId
#if PXR_VERSION <= 2011
                    ,
                    const PXR_NS::SdfPath &parentId
#endif
  );
  ~HdCyclesInstancer() override;

#if PXR_VERSION > 2011
  void Sync(PXR_NS::HdSceneDelegate *sceneDelegate,
            PXR_NS::HdRenderParam *renderParam,
            PXR_NS::HdDirtyBits *dirtyBits) override;
#endif

  PXR_NS::VtMatrix4dArray ComputeInstanceTransforms(const PXR_NS::SdfPath &prototypeId);
  PXR_NS::VtVec3fArray ComputeInstanceColors(const PXR_NS::SdfPath &prototypeId);
  std::vector<std::string> ComputeInstanceAssetNames(const PXR_NS::SdfPath &prototypeId);
  std::unordered_map<PXR_NS::TfToken, PXR_NS::VtValue, PXR_NS::TfToken::HashFunctor>
  ComputeInstanceCustomPrimvars(const PXR_NS::SdfPath &prototypeId);
  bool SampleInstanceTransforms(const PXR_NS::SdfPath &prototypeId,
                                TransformSamples *samples);

  // Thread-safe, scene-scoped ref-counted registry for sharing ccl::Geometry
  // prototypes across multiple PointInstancer prims. Callers (e.g. geometry.inl)
  // acquire on prototype creation and delete the underlying node only when
  // ReleaseSharedPrototype() returns true (refcount reached zero).
  static CCL_NS::Geometry *AcquireSharedPrototype(const CCL_NS::Scene *scene,
                                                    const std::string &prototypeKey);
  static void RegisterSharedPrototype(const CCL_NS::Scene *scene,
                                      const std::string &prototypeKey,
                                      CCL_NS::Geometry *geom);
  static bool ReleaseSharedPrototype(const CCL_NS::Scene *scene,
                                     const std::string &prototypeKey,
                                     CCL_NS::Geometry *geom);
  static size_t GetSharedPrototypeCount(const CCL_NS::Scene *scene);
  static void ClearSharedPrototypesForScene(const CCL_NS::Scene *scene);

 private:
  void SyncPrimvars();
  PXR_NS::VtMatrix4dArray ComputeInstanceTransformsForValues(
      const PXR_NS::SdfPath &prototypeId,
      const PXR_NS::VtVec3fArray &translations,
      const PXR_NS::VtVec4fArray &rotations,
      const PXR_NS::VtVec3fArray &scales,
      const PXR_NS::VtMatrix4dArray &instanceTransforms,
      const PXR_NS::GfMatrix4d &instancerTransform,
      const PXR_NS::VtMatrix4dArray *parentTransformsOverride = nullptr);

  PXR_NS::VtVec3fArray _translate;
  PXR_NS::VtVec4fArray _rotate;
  PXR_NS::VtVec3fArray _scale;
  PXR_NS::VtVec3fArray _displayColor;
  std::vector<std::string> _cryptomatteAssetNames;
  std::unordered_map<PXR_NS::TfToken, PXR_NS::VtValue, PXR_NS::TfToken::HashFunctor>
      _customPrimvars;
  PXR_NS::VtMatrix4dArray _instanceTransform;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
