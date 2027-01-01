// SPDX-License-Identifier: Apache-2.0
#include "gaussian_splat.h"

#include "scene/pointcloud.h"
#include "scene/scene.h"
#include "util/types_quaternion.h"
#include "util/types_spherical_harmonics.h"
#include <pxr/base/gf/quatf.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/tf/diagnostic.h>
#include <pxr/base/vt/array.h>
#include <algorithm>
#include <cmath>
#include <limits>

HDCYCLES_NAMESPACE_OPEN_SCOPE

bool PopulateGaussianSplats(PointCloud *cloud, const SdfPath &id, const GaussianSplatData &data)
{
  cloud->clear(true);
  cloud->set_render_as(PointCloud::RENDER_AS_GSPLATS);
  const auto fail = [&]() {
    TF_WARN("Invalid static Gaussian splat data on %s; no splats rendered", id.GetText());
    return false;
  };
  if (data.degree < 0 || data.degree > 3 ||
      !data.positions.IsHolding<VtVec3fArray>() || !data.scales.IsHolding<VtVec3fArray>() ||
      !data.orientations.IsHolding<VtQuatfArray>() || !data.opacities.IsHolding<VtFloatArray>() ||
      !data.coefficients.IsHolding<VtVec3fArray>()) return fail();
  const auto &points = data.positions.UncheckedGet<VtVec3fArray>();
  const auto &scales = data.scales.UncheckedGet<VtVec3fArray>();
  const auto &quats = data.orientations.UncheckedGet<VtQuatfArray>();
  const auto &opacity = data.opacities.UncheckedGet<VtFloatArray>();
  const auto &coeff = data.coefficients.UncheckedGet<VtVec3fArray>();
  const size_t n = points.size(), count = size_t(data.degree + 1) * size_t(data.degree + 1);
  if (n > size_t(std::numeric_limits<int>::max()) || scales.size() != n || quats.size() != n ||
      opacity.size() != n || n > std::numeric_limits<size_t>::max() / count || coeff.size() != n * count)
    return fail();
  for (size_t i = 0; i < n; ++i) {
    const auto &q = quats[i];
    const auto &v = q.GetImaginary();
    float norm = q.GetReal() * q.GetReal() + v[0]*v[0] + v[1]*v[1] + v[2]*v[2];
    if (!std::isfinite(norm) || norm < 1e-20f || !std::isfinite(opacity[i]) || opacity[i] < 0 || opacity[i] > 1)
      return fail();
    for (int j = 0; j < 3; ++j) {
      if (!std::isfinite(points[i][j]) || !std::isfinite(scales[i][j]) || scales[i][j] <= 0) return fail();
      for (size_t k = 0; k < count; ++k) if (!std::isfinite(coeff[i*count+k][j])) return fail();
    }
  }
  cloud->resize(int(n));
  auto *position = cloud->attributes.add(ATTR_STD_POSITION)->data_for_write<packed_float3>();
  auto *scale = cloud->attributes.add(ATTR_STD_GSPLAT_SCALE)->data_for_write<packed_float3>();
  auto *base = cloud->attributes.add(ATTR_STD_GSPLAT_RADIANCE_BASE)->data_for_write<float4>();
  auto *rotation = cloud->attributes.add(ATTR_STD_GSPLAT_ROTATION)->data_for_write<Quaternion>();
  auto *rest = count > 1 ? cloud->attributes.add(ATTR_STD_GSPLAT_RADIANCE_SPHERICAL_HARMONICS_REST)
                              ->data_for_write<PackedSphericalHarmonicsRest>() : nullptr;
  std::fill_n(cloud->get_radius_for_write(), n, 0.0f);
  for (size_t i = 0; i < n; ++i) {
    const auto &p = points[i], &s = scales[i], &dc = coeff[i * count];
    position[i] = make_float3(p[0], p[1], p[2]);
    scale[i] = make_float3(s[0], s[1], s[2]);
    base[i] = make_float4(dc[0], dc[1], dc[2], opacity[i]);
    const auto &q = quats[i]; const auto &v = q.GetImaginary();
    const float inv = 1.0f / std::sqrt(q.GetReal()*q.GetReal() + v[0]*v[0] + v[1]*v[1] + v[2]*v[2]);
    rotation[i] = make_quaternion(q.GetReal()*inv, v[0]*inv, v[1]*inv, v[2]*inv);
    if (rest) {
      spherical_harmonics_rest_fill_zero(rest[i]);
      for (size_t k = 1; k < count; ++k) {
        const auto &c = coeff[i * count + k];
        spherical_harmonics_rest_set_coefficient(rest[i], int(k-1), make_float3(c[0], c[1], c[2]));
      }
    }
  }
  array<int> shaders; shaders.resize(n); std::fill(shaders.begin(), shaders.end(), 0);
  cloud->set_shader(shaders);
  const Scene *scene = static_cast<const Scene *>(cloud->get_owner());
  auto used = cloud->get_used_shaders();
  if (used.empty() || used[0] == scene->default_surface) {
    used.resize(1); used[0] = scene->default_gsplat; cloud->set_used_shaders(used);
  }
  return true;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
