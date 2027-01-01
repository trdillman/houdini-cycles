// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "config.h"
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/gf/vec3i.h>
#include <pxr/base/vt/array.h>
#include <pxr/base/vt/value.h>
#include <pxr/imaging/hd/meshTopology.h>
#include <pxr/imaging/hd/meshUtil.h>

HDCYCLES_NAMESPACE_OPEN_SCOPE

void RemapMeshQuadTriangles(const PXR_NS::HdMeshTopology &topology,
                            const PXR_NS::VtIntArray &primitiveParams,
                            PXR_NS::VtVec3iArray &triangles,
                            const PXR_NS::VtVec3fArray *points = nullptr);
PXR_NS::VtValue RemapMeshQuadCorners(const PXR_NS::HdMeshTopology &topology,
                                     const PXR_NS::VtIntArray &primitiveParams,
                                     const PXR_NS::VtValue &value,
                                     const PXR_NS::VtVec3fArray *points = nullptr);

// Built-in face parameters, independent of authored texture UV primvars.
void PopulateMeshFaceValues(CCL_NS::Mesh *mesh,
                            const PXR_NS::HdMeshTopology &topology,
                            PXR_NS::HdMeshUtil &meshUtil,
                            const PXR_NS::VtIntArray &primitiveParams,
                            const PXR_NS::VtIntArray &visibleFaces,
                            const PXR_NS::VtIntArray &visibleCorners,
                            bool needFaceIndex,
                            bool needHitUv,
                            const PXR_NS::VtVec3fArray *points = nullptr);

HDCYCLES_NAMESPACE_CLOSE_SCOPE
