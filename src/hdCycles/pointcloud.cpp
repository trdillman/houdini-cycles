/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "pointcloud.h"
#include "attribute.h"
#include "geometry.inl"
#include "gaussian_splat.h"
#include "scene/pointcloud.h"

#include <pxr/imaging/hd/extComputationUtils.h>

#include <cstdio>
#include <cstdlib>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

constexpr unsigned int kPointMotionSteps = 3;

bool PointMotionDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_POINT_MOTION_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

bool PointsDiffer(const VtVec3fArray &samplePoints, const packed_float3 *centerPoints, size_t numPoints)
{
  if (samplePoints.size() != numPoints) {
    return true;
  }

  for (size_t i = 0; i < numPoints; ++i) {
    const GfVec3f &samplePoint = samplePoints[i];
    const packed_float3 &centerPoint = centerPoints[i];
    if (samplePoint[0] != centerPoint.x || samplePoint[1] != centerPoint.y ||
        samplePoint[2] != centerPoint.z)
    {
      return true;
    }
  }

  return false;
}

void ResetPointMotion(PointCloud *pointCloud)
{
  for (const auto standard : {ATTR_STD_POSITION, ATTR_STD_RADIUS, ATTR_STD_VERTEX_NORMAL}) {
    if (Attribute *attribute = pointCloud->attributes.find(standard)) {
      attribute->remove_motion();
    }
  }
  pointCloud->set_motion_steps(1);
  pointCloud->set_use_motion_blur(false);
}

void PopulatePointMotion(PointCloud *pointCloud,
                         HdSceneDelegate *sceneDelegate,
                         const SdfPath &id,
                         double shutterOpen, double shutterClose, bool midpoint)
{
  const size_t numPoints = pointCloud->num_points();
  HdTimeSampleArray<VtValue, kPointMotionSteps> boxedSamples;
  if (shutterClose > shutterOpen) {
    sceneDelegate->SamplePrimvar(id, HdTokens->points, float(shutterOpen), float(shutterClose), &boxedSamples);
  }
  else {
    sceneDelegate->SamplePrimvar(id, HdTokens->points, &boxedSamples);
  }

  HdTimeSampleArray<VtVec3fArray, kPointMotionSteps> pointSamples;
  if (!pointSamples.UnboxFrom(boxedSamples) || pointSamples.count < 2) {
    return;
  }

  const float openTime = shutterClose > shutterOpen ? float(shutterOpen) : pointSamples.times[0];
  const float closeTime = shutterClose > shutterOpen ? float(shutterClose) : pointSamples.times[pointSamples.count - 1];
  auto sample = [&](float t) { return pointSamples.Resample(t); };
  const auto openPoints = sample(openTime);
  const auto closePoints = sample(closeTime);
  if (midpoint && shutterClose > shutterOpen) {
    const auto middle = sample((openTime + closeTime) * 0.5f);
    if (middle.size() != numPoints) return;
    auto *positions = pointCloud->get_position_for_write();
    for (size_t i = 0; i < middle.size(); ++i) {
      const auto &p = middle[i];
      positions[i] = make_float3(p[0], p[1], p[2]);
    }
  }

  if (openPoints.size() != numPoints || closePoints.size() != numPoints) {
    TF_WARN("Ignoring point-cloud motion with changing point count for %s", id.GetText());
    return;
  }

  const Attribute *radius = pointCloud->attributes.find(ATTR_STD_RADIUS);
  if (!radius || size_t(radius->size) != numPoints) {
    TF_WARN("Ignoring point-cloud motion with invalid radius count for %s", id.GetText());
    return;
  }

  const auto *centerPoints = pointCloud->get_position();
  if (!PointsDiffer(openPoints, centerPoints, numPoints) &&
      !PointsDiffer(closePoints, centerPoints, numPoints)) {
    return;
  }

  pointCloud->set_motion_steps(kPointMotionSteps);
  pointCloud->set_use_motion_blur(true);
  Attribute *motionPoints = pointCloud->attributes.find(ATTR_STD_POSITION);
  motionPoints->add_motion(pointCloud);
  auto *openData = motionPoints->data_for_write<packed_float3>(1);
  auto *closeData = motionPoints->data_for_write<packed_float3>(2);
  for (size_t i = 0; i < numPoints; ++i) {
    const GfVec3f &openPoint = openPoints[i];
    const GfVec3f &closePoint = closePoints[i];
    openData[i] = make_float3(openPoint[0], openPoint[1], openPoint[2]);
    closeData[i] = make_float3(closePoint[0], closePoint[1], closePoint[2]);
  }

  if (PointMotionDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_POINT_MOTION prim=%s sampled_steps=%zu cycles_steps=%u points=%zu "
                 "open=%g close=%g\n",
                 id.GetText(),
                 pointSamples.count,
                 kPointMotionSteps,
                 numPoints,
                 openTime,
                 closeTime);
  }
}

}  // namespace

HdCyclesPoints::HdCyclesPoints(const SdfPath &rprimId
#if PXR_VERSION < 2102
                               ,
                               const SdfPath &instancerId
#endif
                               )
    : HdCyclesGeometry(rprimId
#if PXR_VERSION < 2102
                       ,
                       instancerId
#endif
      )
{
}

HdCyclesPoints::~HdCyclesPoints() = default;

HdDirtyBits HdCyclesPoints::GetInitialDirtyBitsMask() const
{
  HdDirtyBits bits = HdCyclesGeometry::GetInitialDirtyBitsMask();
  bits |= HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyWidths |
          HdChangeTracker::DirtyPrimvar;
  return bits;
}

HdDirtyBits HdCyclesPoints::_PropagateDirtyBits(HdDirtyBits bits) const
{
  // Points and widths always have to be updated together
  if (bits & (HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyWidths)) {
    bits |= HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyWidths;
  }
  if (bits & HdChangeTracker::DirtyMaterialId) {
    bits |= HdChangeTracker::DirtyPrimvar;
  }

  return bits;
}

void HdCyclesPoints::Populate(HdSceneDelegate *sceneDelegate,
                            HdRenderParam *renderParam,
                            HdDirtyBits dirtyBits,
                            bool &rebuild)
{
  // Houdini 21 predates USD's particle-field schema. An explicitly opted-in
  // HdPoints prim carries the corresponding static arrays as vertex primvars.
  const VtValue enabled = GetPrimvar(sceneDelegate, TfToken("cycles:gaussian_splats"));
  const bool isSplat = enabled.IsHolding<bool>() && enabled.UncheckedGet<bool>();
  if (isSplat) {
    if (dirtyBits & (HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyWidths |
                     HdChangeTracker::DirtyPrimvar | HdChangeTracker::DirtyMaterialId)) {
      GaussianSplatData data;
      data.positions = GetPrimvar(sceneDelegate, HdTokens->points);
      data.scales = GetPrimvar(sceneDelegate, TfToken("scales"));
      data.orientations = GetPrimvar(sceneDelegate, TfToken("orientations"));
      data.opacities = GetPrimvar(sceneDelegate, TfToken("opacities"));
      data.coefficients = GetPrimvar(sceneDelegate, TfToken("radiance:sphericalHarmonicsCoefficients"));
      data.displayColor = GetPrimvar(sceneDelegate, HdTokens->displayColor);
      const VtValue degree = GetPrimvar(sceneDelegate, TfToken("radiance:sphericalHarmonicsDegree"));
      data.degree = degree.IsHolding<int>() ? degree.UncheckedGet<int>() : -1;
      if (PopulateGaussianSplats(_geom, GetId(), data) && _useMotionBlur) {
        double open, close;
        static_cast<HdCyclesSession *>(renderParam)->GetShutterInterval(open, close);
        if (!PopulateGaussianSplatMotion(_geom, sceneDelegate, GetId(), open, close,
            static_cast<const Scene *>(_geom->get_owner())->need_motion() == Scene::MOTION_BLUR)) {
          TF_WARN("Invalid or unsupported Gaussian splat motion on %s; no splats rendered", GetId().GetText());
          _geom->clear(true);
        }
      }
      rebuild = true;
    }
    return;
  }
  if (_geom->get_render_as() == PointCloud::RENDER_AS_GSPLATS) {
    const Scene *scene = static_cast<const Scene *>(_geom->get_owner());
    auto used = _geom->get_used_shaders();
    if (!used.empty() && used[0] == scene->default_gsplat) {
      used[0] = scene->default_surface;
      _geom->set_used_shaders(used);
    }
    _geom->clear(true);
    _geom->set_render_as(PointCloud::RENDER_AS_POINTS);
    dirtyBits |= HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyWidths |
                 HdChangeTracker::DirtyPrimvar;
    rebuild = true;
  }
  if (dirtyBits & (HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyWidths)) {
    const size_t numPoints = _geom->num_points();

    const bool pointsValid = PopulatePoints(sceneDelegate);
    const bool widthsValid = PopulateWidths(sceneDelegate);
    if (pointsValid && widthsValid) {
      auto *session = static_cast<HdCyclesSession *>(renderParam);
      double open, close;
      session->GetShutterInterval(open, close);
      if (_useMotionBlur) {
        PopulatePointMotion(_geom, sceneDelegate, GetId(), open, close,
                            static_cast<const Scene *>(_geom->get_owner())->need_motion() == Scene::MOTION_BLUR);
      }
    }

    rebuild |= _geom->num_points() != numPoints;

    array<int> shaders;
    shaders.reserve(_geom->num_points());
    for (size_t i = 0; i < _geom->num_points(); ++i) {
      shaders.push_back_reserved(0);
    }

    _geom->set_shader(shaders);
  }

  if (dirtyBits & HdChangeTracker::DirtyPrimvar) {
    PopulatePrimvars(sceneDelegate);
  }
}

bool HdCyclesPoints::PopulatePoints(HdSceneDelegate *sceneDelegate)
{
  ResetPointMotion(_geom);

  VtValue value;

  for (const HdExtComputationPrimvarDescriptor &desc :
       sceneDelegate->GetExtComputationPrimvarDescriptors(GetId(), HdInterpolationVertex))
  {
    if (desc.name == HdTokens->points) {
      auto valueStore = HdExtComputationUtils::GetComputedPrimvarValues({desc}, sceneDelegate);
      const auto valueStoreIt = valueStore.find(desc.name);
      if (valueStoreIt != valueStore.end()) {
        value = std::move(valueStoreIt->second);
      }
      break;
    }
  }

  if (value.IsEmpty()) {
    value = GetPrimvar(sceneDelegate, HdTokens->points);
  }

  if (!value.IsHolding<VtVec3fArray>()) {
    TF_WARN("Invalid points data for %s", GetId().GetText());
    return false;
  }

  const auto &points = value.UncheckedGet<VtVec3fArray>();

  array<float3> pointsDataCycles;
  pointsDataCycles.reserve(points.size());

  for (const GfVec3f &point : points) {
    pointsDataCycles.push_back_reserved(make_float3(point[0], point[1], point[2]));
  }

  _geom->resize(points.size());
  auto *positions = _geom->get_position_for_write();
  std::copy(pointsDataCycles.begin(), pointsDataCycles.end(), positions);
  return true;
}

bool HdCyclesPoints::PopulateWidths(HdSceneDelegate *sceneDelegate)
{
  const VtValue value = GetPrimvar(sceneDelegate, HdTokens->widths);
  const HdInterpolation interpolation = GetPrimvarInterpolation(sceneDelegate, HdTokens->widths);

  if (!value.IsHolding<VtFloatArray>()) {
    TF_WARN("Invalid widths data for %s", GetId().GetText());
    return false;
  }

  const auto &widths = value.UncheckedGet<VtFloatArray>();

  array<float> radiusDataCycles;
  radiusDataCycles.reserve(_geom->num_points());

  if (interpolation == HdInterpolationConstant) {
    if (widths.size() != 1) {
      TF_WARN("Invalid constant widths data for %s", GetId().GetText());
      return false;
    }

    const float constantRadius = widths[0] * 0.5f;

    for (size_t i = 0; i < _geom->num_points(); ++i) {
      radiusDataCycles.push_back_reserved(constantRadius);
    }
  }
  else if (interpolation == HdInterpolationVertex) {
    if (widths.size() != _geom->num_points()) {
      TF_WARN("Invalid vertex widths data for %s", GetId().GetText());
      return false;
    }

    for (size_t i = 0; i < _geom->num_points(); ++i) {
      radiusDataCycles.push_back_reserved(widths[i] * 0.5f);
    }
  }
  else {
    TF_WARN("Unsupported widths interpolation for %s", GetId().GetText());
    return false;
  }

  std::copy(radiusDataCycles.begin(), radiusDataCycles.end(), _geom->get_radius_for_write());
  return true;
}

void HdCyclesPoints::PopulatePrimvars(HdSceneDelegate *sceneDelegate)
{
  Scene *const scene = (Scene *)_geom->get_owner();

  const std::pair<HdInterpolation, AttributeElement> interpolations[] = {
      std::make_pair(HdInterpolationVertex, ATTR_ELEMENT_VERTEX),
      std::make_pair(HdInterpolationConstant, ATTR_ELEMENT_OBJECT),
  };

  for (const auto &interpolation : interpolations) {
    for (const HdPrimvarDescriptor &desc :
         GetPrimvarDescriptors(sceneDelegate, interpolation.first))
    {
      // Skip special primvars that are handled separately
      if (desc.name == HdTokens->points || desc.name == HdTokens->widths) {
        continue;
      }

      VtValue value = GetPrimvar(sceneDelegate, desc.name);
      if (value.IsEmpty()) {
        continue;
      }

      const ustring name(desc.name.GetString());

      AttributeStandard std = ATTR_STD_NONE;
      if (desc.role == HdPrimvarRoleTokens->textureCoordinate) {
        std = ATTR_STD_UV;
      }
      else if (interpolation.first == HdInterpolationVertex) {
        if (desc.name == HdTokens->displayColor || desc.role == HdPrimvarRoleTokens->color) {
          std = ATTR_STD_VERTEX_COLOR;
        }
        else if (desc.name == HdTokens->normals) {
          std = ATTR_STD_VERTEX_NORMAL;
        }
      }
      else if (desc.name == HdTokens->displayColor &&
               interpolation.first == HdInterpolationConstant)
      {
        if (value.IsHolding<VtVec3fArray>() && value.GetArraySize() == 1) {
          const GfVec3f color = value.UncheckedGet<VtVec3fArray>()[0];
          if (GetInstancerId().IsEmpty() && !_instances.empty()) _instances[0]->set_color(make_float3(color[0], color[1], color[2]));
        }
      }

      // Skip attributes that are not needed
      if ((std != ATTR_STD_NONE && _geom->need_attribute(scene, std)) ||
          _geom->need_attribute(scene, name))
      {
        ApplyPrimvars(_geom->attributes, name, value, interpolation.second, std);
      }
    }
  }
}

void HdCyclesPoints::RefreshMotionForShutter(HdSceneDelegate *delegate, double open, double close, Scene *scene) const
{
  if (!_geom || !_useMotionBlur || IsReusedPrototype()) return;
  if (_geom->get_render_as() == PointCloud::RENDER_AS_GSPLATS) {
    if (!PopulateGaussianSplatMotion(_geom, delegate, GetId(), open, close,
                                     scene->need_motion() == Scene::MOTION_BLUR)) {
      TF_WARN("Invalid or unsupported Gaussian splat motion on %s; no splats rendered", GetId().GetText());
      _geom->clear(true);
    }
    _geom->tag_update(scene, false);
    return;
  }
  auto *self = const_cast<HdCyclesPoints *>(this);
  if (self->PopulatePoints(delegate)) {
    PopulatePointMotion(_geom, delegate, GetId(), open, close,
                        scene->need_motion() == Scene::MOTION_BLUR);
    _geom->tag_update(scene, false);
  }
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
