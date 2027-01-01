/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include "session/buffers.h"
#include "deep_products.h"
#include "viewport_resolution.h"

#include <cstdint>

#include <pxr/imaging/hd/renderPass.h>

HDCYCLES_NAMESPACE_OPEN_SCOPE

class HdCyclesRenderPass final : public PXR_NS::HdRenderPass {
 public:
  HdCyclesRenderPass(PXR_NS::HdRenderIndex *index,
                     const PXR_NS::HdRprimCollection &collection,
                     HdCyclesSession *renderParam);
  ~HdCyclesRenderPass() override;

  bool IsConverged() const override;

 private:
  void ResetConverged();

  void _Execute(const PXR_NS::HdRenderPassStateSharedPtr &renderPassState,
                const PXR_NS::TfTokenVector &renderTags) override;

  bool _ExecuteSingle(const PXR_NS::HdRenderPassStateSharedPtr &renderPassState,
                      const PXR_NS::TfTokenVector &renderTags, CCL_NS::Session *session,
                      const DeepRenderProduct *product);

  void _MarkCollectionDirty() override;

  HdCyclesSession *_renderParam;
  NavigationResolutionState _navigationResolution;
  unsigned int _lastSettingsVersion = 0;
  uint64_t _lastSceneContentVersion = 0;
  uint64_t _lastMeshMotionVersion = 0;
  CCL_NS::BufferParams _lastBufferParams;
  bool _hasBufferParams = false;
  bool _resetPending = false;
  bool _displayAovResetPending = false;
  mutable bool _reportedRenderError = false;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
