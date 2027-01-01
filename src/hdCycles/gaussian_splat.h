// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "config.h"
#include <pxr/base/vt/value.h>
#include <pxr/usd/sdf/path.h>

HDCYCLES_NAMESPACE_OPEN_SCOPE

// H21-compatible static point-prim representation. All fields are vertex arrays.
// Coefficients are per-point, in 3DGS order including DC; degree is 0..3.
struct GaussianSplatData {
  VtValue positions, scales, orientations, opacities, coefficients;
  int degree = 0;
};

// Returns false and leaves the point cloud empty on invalid input.
bool PopulateGaussianSplats(PointCloud *cloud, const SdfPath &id, const GaussianSplatData &data);

HDCYCLES_NAMESPACE_CLOSE_SCOPE
