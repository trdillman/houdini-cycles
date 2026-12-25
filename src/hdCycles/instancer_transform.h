/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <pxr/pxr.h>
#include <pxr/base/gf/matrix4d.h>
#include <pxr/base/gf/quatd.h>
#include <pxr/base/gf/rotation.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/gf/vec4f.h>
#include <pxr/base/vt/array.h>
namespace HdCycles {
using namespace PXR_NS;
inline VtMatrix4dArray ComputeInstanceTransformMatrices(
    const VtIntArray &instanceIndices,
    const VtVec3fArray &translations,
    const VtVec4fArray &rotations,
    const VtVec3fArray &scales,
    const VtMatrix4dArray &instanceTransforms,
    const GfMatrix4d &instancerTransform,
    const VtMatrix4dArray *parentTransforms = nullptr)
{
  VtMatrix4dArray transforms;
  transforms.reserve(instanceIndices.size());

  // Gf matrices transform row vectors: local components precede world placement.
  // Preserve parent-major ordering so transforms and instance primvars stay aligned.
  for (const int index : instanceIndices) {
    GfMatrix4d transform = instancerTransform;

    if (index < translations.size()) {
      GfMatrix4d translateMat(1);
      translateMat.SetTranslate(translations[index]);
      transform = translateMat * transform;
    }

    if (index < rotations.size()) {
      GfMatrix4d rotateMat(1);
      const GfVec4f &quat = rotations[index];
      rotateMat.SetRotate(GfQuatd(quat[0], quat[1], quat[2], quat[3]));
      transform = rotateMat * transform;
    }

    if (index < scales.size()) {
      GfMatrix4d scaleMat(1);
      scaleMat.SetScale(scales[index]);
      transform = scaleMat * transform;
    }

    if (index < instanceTransforms.size()) {
      transform = instanceTransforms[index] * transform;
    }

    transforms.push_back(transform);
  }

  if (!parentTransforms) {
    return transforms;
  }
  VtMatrix4dArray resultTransforms;
  for (const GfMatrix4d &parentTransform : *parentTransforms) {
    for (const GfMatrix4d &localTransform : transforms) {
      resultTransforms.push_back(localTransform * parentTransform);
    }
  }
  return resultTransforms;
}
}  // namespace HdCycles
