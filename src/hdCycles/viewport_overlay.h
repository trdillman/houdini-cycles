/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include "config.h"
#include "viewport_wireframe.h"
#include <pxr/base/gf/matrix4d.h>

PXR_NAMESPACE_OPEN_SCOPE
class HdRenderIndex;
PXR_NAMESPACE_CLOSE_SCOPE

HDCYCLES_NAMESPACE_OPEN_SCOPE
// Caller holds the existing Cycles scene lock, after camera/framing selection.
void CaptureViewportWireframe(PXR_NS::HdRenderIndex &index,
                               const PXR_NS::GfMatrix4d &worldToView,
                               const PXR_NS::GfMatrix4d &projection,
                               uint64_t sceneVersion, double metersPerUnit,
                               bool enabled, ViewportWireframeStore &store);
HDCYCLES_NAMESPACE_CLOSE_SCOPE
