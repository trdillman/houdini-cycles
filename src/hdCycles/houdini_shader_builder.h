/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include "config.h"
#include "util/unique_ptr.h"
#include <pxr/imaging/hd/materialNetworkSchema.h>

HDCYCLES_NAMESPACE_OPEN_SCOPE

bool IsHoudiniShaderNetwork(const PXR_NS::HdMaterialNetworkSchema &network);
CCL_NS::unique_ptr<CCL_NS::ShaderGraph> BuildHoudiniShaderGraph(
    const PXR_NS::SdfPath &materialId,
    const PXR_NS::HdMaterialNetworkSchema &network,
    const PXR_NS::HdContainerDataSourceHandle &primContainer);

HDCYCLES_NAMESPACE_CLOSE_SCOPE
