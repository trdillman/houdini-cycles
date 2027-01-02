/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include "geometry_light.h"

#include <pxr/imaging/hd/rprim.h>

#include <cstdint>
#include <string>

HDCYCLES_NAMESPACE_OPEN_SCOPE

template<typename Base, typename CyclesBase> class HdCyclesGeometry : public Base {
 public:
  HdCyclesGeometry(const PXR_NS::SdfPath &rprimId
#if PXR_VERSION < 2102
                   ,
                   const PXR_NS::SdfPath &instancerId
#endif
  );

  void Sync(PXR_NS::HdSceneDelegate *sceneDelegate,
            PXR_NS::HdRenderParam *renderParam,
            PXR_NS::HdDirtyBits *dirtyBits,
            const PXR_NS::TfToken &reprToken) override;

  PXR_NS::HdDirtyBits GetInitialDirtyBitsMask() const override;

  void Finalize(PXR_NS::HdRenderParam *renderParam) override;

 protected:
  void _InitRepr(const PXR_NS::TfToken &reprToken, PXR_NS::HdDirtyBits *dirtyBits) override;

  PXR_NS::HdDirtyBits _PropagateDirtyBits(PXR_NS::HdDirtyBits bits) const override;

  virtual void Populate(PXR_NS::HdSceneDelegate *sceneDelegate,
                PXR_NS::HdRenderParam *renderParam,
                        PXR_NS::HdDirtyBits dirtyBits,
                        bool &rebuild) = 0;

  PXR_NS::HdInterpolation GetPrimvarInterpolation(PXR_NS::HdSceneDelegate *sceneDelegate,
                                                  const PXR_NS::TfToken &name) const;

  CyclesBase *_geom = nullptr;
  std::vector<CCL_NS::Object *> _instances;
  size_t _instanceCount = 1;
  std::string _cryptomatteAssetName;
  bool _useMotionBlur = true;
  bool IsReusedPrototype() const { return _isSharedPrototypeReused; }
  int _objectPassId = 0;
  unsigned int _receiverLightSet = 0;
  unsigned int _blockerShadowSet = 0;
  uint64_t _lightSetMembership = ~uint64_t(0);
  uint64_t _shadowSetMembership = ~uint64_t(0);
  GeometryLight _geometryLight;

 private:
  void Initialize(PXR_NS::HdRenderParam *renderParam);

  void InitializeInstance(const int index);

  std::string ComputeSharedPrototypeKey(PXR_NS::HdSceneDelegate *sceneDelegate,
                                        const PXR_NS::SdfPath &id,
                                        const PXR_NS::SdfPath &instancerId,
                                        const PXR_NS::SdfPath &materialId,
                                        const CCL_NS::Shader *shader) const;

  PXR_NS::GfMatrix4d _geomTransform;
  std::string _sharedPrototypeKey;
  const CCL_NS::Scene *_sharedPrototypeScene = nullptr;
  bool _isSharedPrototype = false;
  bool _isSharedPrototypeReused = false;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
