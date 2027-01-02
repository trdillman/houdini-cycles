/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include "deep.h"
#include <pxr/imaging/hd/renderSettings.h>
#include <pxr/imaging/hd/renderIndex.h>
#include <pxr/imaging/hd/renderPassState.h>
#include <pxr/imaging/cameraUtil/framing.h>
#include <optional>
#include <string>
#include <vector>

namespace HdCycles {
struct DeepRenderProduct {
  DeepOutput output;
  float pixelAspectRatio = 1.0f;
  PXR_NS::TfToken conformPolicy;
  bool disableMotionBlur = false;
  bool disableDepthOfField = false;
};
bool DeepOutputsEqual(const DeepOutput &a, const DeepOutput &b);
bool operator==(const DeepRenderProduct &a, const DeepRenderProduct &b);
/* Resolve every authored product before modifying the running session. */
bool ResolveDeepProducts(const PXR_NS::HdRenderSettings::RenderProducts &products,
                         std::vector<DeepRenderProduct> &result, std::string &error);
std::optional<PXR_NS::CameraUtilConformWindowPolicy> DeepProductWindowPolicy(
    const PXR_NS::TfToken &policy);
bool MakeDeepProductFraming(const DeepRenderProduct &product,
                            const PXR_NS::CameraUtilFraming &fallback,
                            PXR_NS::CameraUtilFraming &result, std::string &error);
PXR_NS::HdRenderPassStateSharedPtr MakeDeepProductPassState(
    const DeepRenderProduct &product, PXR_NS::HdRenderIndex *index,
    const PXR_NS::HdRenderPassStateSharedPtr &fallback, std::string &error);
/* Bind inherited camera/raster values before caching a batch or naming its checkpoint. */
DeepRenderProduct DeepProductForExecution(const DeepRenderProduct &product,
    const PXR_NS::SdfPath &camera, const PXR_NS::CameraUtilFraming &framing);
/* Stable identity for independent per-product native accumulation checkpoints. */
std::string DeepProductCheckpointKey(const DeepRenderProduct &product);
} // namespace HdCycles
