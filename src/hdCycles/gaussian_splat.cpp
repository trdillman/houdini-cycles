// SPDX-License-Identifier: Apache-2.0
#include "gaussian_splat.h"

#include "scene/pointcloud.h"
#include "scene/scene.h"
#include "util/color.h"
#include "util/colorspace.h"
#include "util/types_quaternion.h"
#include "util/types_spherical_harmonics.h"
#include <pxr/base/gf/quatf.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/tf/diagnostic.h>
#include <pxr/base/vt/array.h>
#include <pxr/imaging/hd/timeSampleArray.h>
#include <pxr/imaging/hd/tokens.h>
#include <algorithm>
#include <cmath>
#include <limits>

HDCYCLES_NAMESPACE_OPEN_SCOPE

// Display-color conversion follows hcycles-cycles 931f3982b15b (Apache-2.0).
static bool DisplayColorToCoefficient(const GfVec3f &color, GfVec3f &coefficient,
                                      const Transform &sceneToRec709, bool sceneIsRec709)
{
  for (int c = 0; c < 3; ++c) if (!std::isfinite(color[c])) return false;
  float3 linear = make_float3(color[0], color[1], color[2]);
  if (!sceneIsRec709) linear = transform_direction(&sceneToRec709, linear);
  const float3 dc = (color_linear_to_srgb_v3(linear) - make_float3(0.5f)) / 0.28209479177387814f;
  if (!std::isfinite(dc.x) || !std::isfinite(dc.y) || !std::isfinite(dc.z)) return false;
  coefficient = GfVec3f(dc.x, dc.y, dc.z);
  return true;
}

bool PopulateGaussianSplats(PointCloud *cloud, const SdfPath &id, const GaussianSplatData &data)
{
  cloud->clear(true);
  cloud->set_motion_steps(1);
  cloud->set_use_motion_blur(false);
  cloud->set_render_as(PointCloud::RENDER_AS_GSPLATS);
  const auto fail = [&]() {
    TF_WARN("Invalid static Gaussian splat data on %s; no splats rendered", id.GetText());
    return false;
  };
  const bool hasCoefficients = data.coefficients.IsHolding<VtVec3fArray>();
  const int degree = hasCoefficients ? data.degree : 0;
  if (degree < 0 || degree > 3 ||
      !data.positions.IsHolding<VtVec3fArray>() || !data.scales.IsHolding<VtVec3fArray>() ||
      !data.orientations.IsHolding<VtQuatfArray>() || !data.opacities.IsHolding<VtFloatArray>() ||
      (!hasCoefficients && !data.displayColor.IsHolding<VtVec3fArray>())) return fail();
  const auto &points = data.positions.UncheckedGet<VtVec3fArray>();
  const auto &scales = data.scales.UncheckedGet<VtVec3fArray>();
  const auto &quats = data.orientations.UncheckedGet<VtQuatfArray>();
  const auto &opacity = data.opacities.UncheckedGet<VtFloatArray>();
  const size_t n = points.size(), count = size_t(degree + 1) * size_t(degree + 1);
  VtVec3fArray fallback;
  if (!hasCoefficients) {
    const auto &colors = data.displayColor.UncheckedGet<VtVec3fArray>();
    if (colors.size() != n && colors.size() != 1) return fail();
    fallback.resize(n);
    const bool sceneIsRec709 = std::string(ColorSpaceManager::get_scene_linear_interop_id()) == "lin_rec709_scene";
    const Transform sceneToRec709 = ColorSpaceManager::get_xyz_to_rec709() *
                                    transform_inverse(ColorSpaceManager::get_xyz_to_scene_linear_rgb());
    for (size_t i = 0; i < n; ++i)
      if (!DisplayColorToCoefficient(colors[colors.size() == 1 ? 0 : i], fallback[i], sceneToRec709, sceneIsRec709)) return fail();
  }
  const auto &coeff = hasCoefficients ? data.coefficients.UncheckedGet<VtVec3fArray>() : fallback;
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


bool PopulateGaussianSplatMotion(PointCloud *cloud, HdSceneDelegate *delegate, const SdfPath &id,
                                 double shutterOpen, double shutterClose, bool midpoint)
{
  for (const auto standard : {ATTR_STD_POSITION, ATTR_STD_RADIUS, ATTR_STD_GSPLAT_SCALE,
                              ATTR_STD_GSPLAT_ROTATION, ATTR_STD_GSPLAT_RADIANCE_BASE}) {
    if (Attribute *attribute = cloud->attributes.find(standard)) attribute->remove_motion();
  }
  cloud->set_motion_steps(1);
  cloud->set_use_motion_blur(false);
  if (shutterClose <= shutterOpen || cloud->num_points() == 0) return true;
  constexpr unsigned int steps = 3;
  const size_t n = cloud->num_points();
  const float times[3] = {float(shutterOpen), float((shutterOpen + shutterClose) * 0.5),
                          float(shutterClose)};
  const TfToken names[] = {HdTokens->points, TfToken("scales"), TfToken("orientations"),
                           TfToken("opacities"), TfToken("radiance:sphericalHarmonicsCoefficients"), HdTokens->displayColor};
  HdTimeSampleArray<VtValue, steps> samples[6];
  bool animated = false;
  for (int k = 0; k < 6; ++k) {
    delegate->SamplePrimvar(id, names[k], times[0], times[2], &samples[k]);
    // Hd's array interpolation assumes matching lengths. Validate before resampling.
    for (size_t j = 1; j < samples[k].count; ++j) {
      if (samples[k].values[j].GetTypeid() != samples[k].values[0].GetTypeid() ||
          samples[k].values[j].GetArraySize() != samples[k].values[0].GetArraySize()) {
        TF_WARN("Changing Gaussian splat sample shape for %s on %s", names[k].GetText(), id.GetText());
        return false;
      }
    }
    animated |= samples[k].count > 1;
  }
  if (!animated) {
    if (!midpoint) return true;
    bool matchesFrame = true;
    for (int k = 0; k < 6; ++k) {
      if (samples[k].count && samples[k].Resample(times[1]) != delegate->Get(id, names[k])) {
        matchesFrame = false;
        break;
      }
    }
    if (matchesFrame) return true;
  }
  VtValue values[3][6];
  for (int t = 0; t < 3; ++t) {
    for (int k = 0; k < 6; ++k) {
      values[t][k] = samples[k].count ? samples[k].Resample(times[t]) : delegate->Get(id, names[k]);
    }
    if (!values[t][4].IsHolding<VtVec3fArray>() && values[t][5].IsHolding<VtVec3fArray>()) {
      const auto &colors = values[t][5].UncheckedGet<VtVec3fArray>();
      if (colors.size() != 1 && colors.size() != n) return false;
      VtVec3fArray coeff(n);
      const bool sceneIsRec709 = std::string(ColorSpaceManager::get_scene_linear_interop_id()) == "lin_rec709_scene";
      const Transform sceneToRec709 = ColorSpaceManager::get_xyz_to_rec709() *
                                      transform_inverse(ColorSpaceManager::get_xyz_to_scene_linear_rgb());
      for (size_t i = 0; i < n; ++i)
        if (!DisplayColorToCoefficient(colors[colors.size() == 1 ? 0 : i], coeff[i], sceneToRec709, sceneIsRec709)) return false;
      values[t][4] = VtValue(coeff);
    }
    if (!values[t][0].IsHolding<VtVec3fArray>() || !values[t][1].IsHolding<VtVec3fArray>() ||
        !values[t][2].IsHolding<VtQuatfArray>() || !values[t][3].IsHolding<VtFloatArray>() ||
        !values[t][4].IsHolding<VtVec3fArray>()) {
      TF_WARN("Invalid Gaussian splat motion samples on %s", id.GetText()); return false;
    }
    const auto &points = values[t][0].UncheckedGet<VtVec3fArray>();
    const auto &scales = values[t][1].UncheckedGet<VtVec3fArray>();
    const auto &quats = values[t][2].UncheckedGet<VtQuatfArray>();
    const auto &opacity = values[t][3].UncheckedGet<VtFloatArray>();
    const auto &coeff = values[t][4].UncheckedGet<VtVec3fArray>();
    if (points.size() != n || scales.size() != n || quats.size() != n || opacity.size() != n ||
        coeff.size() < n || coeff.size() % n != 0) {
      TF_WARN("Changing Gaussian splat topology or coefficient count on %s", id.GetText()); return false;
    }
    for (size_t i = 0; i < n; ++i) {
      const auto &q = quats[i]; const auto &v = q.GetImaginary();
      const float norm = q.GetReal()*q.GetReal() + v[0]*v[0] + v[1]*v[1] + v[2]*v[2];
      if (!std::isfinite(norm) || norm < 1e-20f || !std::isfinite(opacity[i]) || opacity[i] < 0 || opacity[i] > 1) return false;
      for (int c = 0; c < 3; ++c) {
        if (!std::isfinite(points[i][c]) || !std::isfinite(scales[i][c]) || scales[i][c] <= 0 ||
            !std::isfinite(coeff[i*(coeff.size()/n)][c])) return false;
      }
    }
  }
  const auto &centerCoeff = values[1][4].UncheckedGet<VtVec3fArray>();
  const size_t coefficientCount = centerCoeff.size() / n;
  if (coefficientCount != 1 && coefficientCount != 4 && coefficientCount != 9 && coefficientCount != 16) return false;
  // Inspect all source keys as well as the three resampled shutter values. A
  // higher-order coefficient can vary between those values and return to them.
  for (size_t key = 0; key < samples[4].count; ++key) {
    if (!samples[4].values[key].IsHolding<VtVec3fArray>()) return false;
    const auto &coeff = samples[4].values[key].UncheckedGet<VtVec3fArray>();
    if (coeff.size() != centerCoeff.size()) return false;
    for (size_t i = 0; i < n; ++i)
      for (size_t k = 1; k < coefficientCount; ++k)
        if (coeff[i*coefficientCount+k] != centerCoeff[i*coefficientCount+k]) {
          TF_WARN("Animated higher-order Gaussian spherical harmonics are unsupported on %s", id.GetText());
          return false;
        }
  }
  for (int t : {0, 2}) {
    const auto &coeff = values[t][4].UncheckedGet<VtVec3fArray>();
    if (coeff.size() != centerCoeff.size()) return false;
    for (size_t i = 0; i < n; ++i)
      for (size_t k = 1; k < coefficientCount; ++k)
        if (coeff[i*coefficientCount+k] != centerCoeff[i*coefficientCount+k]) {
          TF_WARN("Animated higher-order Gaussian spherical harmonics are unsupported on %s", id.GetText());
          return false;
        }
  }
  if (midpoint && coefficientCount > 1) {
    Attribute *restAttr = cloud->attributes.find(ATTR_STD_GSPLAT_RADIANCE_SPHERICAL_HARMONICS_REST);
    if (!restAttr) return false;
    auto *rest = restAttr->data_for_write<PackedSphericalHarmonicsRest>();
    for (size_t i = 0; i < n; ++i) {
      spherical_harmonics_rest_fill_zero(rest[i]);
      for (size_t k = 1; k < coefficientCount; ++k) {
        const auto &c = centerCoeff[i * coefficientCount + k];
        for (int j = 0; j < 3; ++j) if (!std::isfinite(c[j])) return false;
        spherical_harmonics_rest_set_coefficient(rest[i], int(k - 1), make_float3(c[0], c[1], c[2]));
      }
    }
  }
  cloud->set_motion_steps(steps);
  cloud->set_use_motion_blur(true);
  // Cycles derives splat bounds from scale and opacity at each motion step.
  // Allocate radius motion storage so its update can write those endpoint bounds.
  cloud->attributes.find(ATTR_STD_RADIUS)->add_motion(cloud);
  const AttributeStandard standards[] = {ATTR_STD_POSITION, ATTR_STD_GSPLAT_SCALE,
                                        ATTR_STD_GSPLAT_ROTATION, ATTR_STD_GSPLAT_RADIANCE_BASE};
  Attribute *attrs[4];
  for (int k = 0; k < 4; ++k) { attrs[k] = cloud->attributes.find(standards[k]); attrs[k]->add_motion(cloud); }
  for (int t = 0; t < 3; ++t) {
    if (t == 1 && !midpoint) continue;
    const int step = t == 0 ? 1 : t == 2 ? 2 : 0;
    auto *pointsOut = attrs[0]->data_for_write<packed_float3>(step);
    auto *scalesOut = attrs[1]->data_for_write<packed_float3>(step);
    auto *quatsOut = attrs[2]->data_for_write<Quaternion>(step);
    auto *baseOut = attrs[3]->data_for_write<float4>(step);
    const auto &points = values[t][0].UncheckedGet<VtVec3fArray>();
    const auto &scales = values[t][1].UncheckedGet<VtVec3fArray>();
    const auto &quats = values[t][2].UncheckedGet<VtQuatfArray>();
    const auto &opacity = values[t][3].UncheckedGet<VtFloatArray>();
    const auto &coeff = values[t][4].UncheckedGet<VtVec3fArray>();
    for (size_t i = 0; i < n; ++i) {
      const auto &p = points[i]; const auto &s = scales[i]; const auto &q = quats[i];
      const auto &v = q.GetImaginary(); const auto &dc = coeff[i * coefficientCount];
      const float inv = 1.0f / std::sqrt(q.GetReal()*q.GetReal()+v[0]*v[0]+v[1]*v[1]+v[2]*v[2]);
      pointsOut[i] = make_float3(p[0],p[1],p[2]); scalesOut[i] = make_float3(s[0],s[1],s[2]);
      quatsOut[i] = make_quaternion(q.GetReal()*inv,v[0]*inv,v[1]*inv,v[2]*inv);
      baseOut[i] = make_float4(dc[0],dc[1],dc[2],opacity[i]);
    }
  }
  return true;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
