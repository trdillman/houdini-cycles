/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "curves.h"
#include "curve_sampling.h"
#include "attribute.h"
#include "geometry.inl"
#include "scene/hair.h"

#include <pxr/imaging/hd/extComputationUtils.h>

#include <cstdio>
#include <cstdlib>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

constexpr unsigned int kCurveMotionSteps = 3;

bool CurveMotionDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_CURVE_MOTION_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

bool CurveTopologyDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_CURVE_TOPOLOGY_DIAGNOSTICS");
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

void ResetCurveMotion(Hair *hair)
{
  for (const auto standard : {ATTR_STD_POSITION, ATTR_STD_RADIUS, ATTR_STD_VERTEX_NORMAL}) {
    if (Attribute *attribute = hair->attributes.find(standard)) {
      attribute->remove_motion();
    }
  }
  hair->set_motion_steps(1);
  hair->set_use_motion_blur(false);
}

void PopulateCurveMotion(Hair *hair,
                         HdSceneDelegate *sceneDelegate,
                         const SdfPath &id,
                         double shutterOpen, double shutterClose, bool midpoint)
{
  const size_t numPoints = hair->num_keys();
  HdTimeSampleArray<VtValue, kCurveMotionSteps> boxedSamples;
  if (shutterClose > shutterOpen) {
    sceneDelegate->SamplePrimvar(id, HdTokens->points, float(shutterOpen), float(shutterClose), &boxedSamples);
  }
  else {
    sceneDelegate->SamplePrimvar(id, HdTokens->points, &boxedSamples);
  }

  HdTimeSampleArray<VtVec3fArray, kCurveMotionSteps> pointSamples;
  if (!pointSamples.UnboxFrom(boxedSamples) || pointSamples.count < 2) {
    return;
  }

  const float openTime = shutterClose > shutterOpen ? float(shutterOpen) : pointSamples.times[0];
  const float closeTime = shutterClose > shutterOpen ? float(shutterClose) : pointSamples.times[pointSamples.count - 1];
  const CurveSampling sampling(sceneDelegate->GetBasisCurvesTopology(id));
  auto sample = [&](float t) { return sampling.evaluate(pointSamples.Resample(t)); };
  const auto openPoints = sample(openTime);
  const auto closePoints = sample(closeTime);
  if (midpoint && shutterClose > shutterOpen) {
    const auto middle = sample((openTime + closeTime) * 0.5f);
    if (middle.size() != numPoints) return;
    auto *positions = hair->get_position_for_write();
    for (size_t i = 0; i < middle.size(); ++i) {
      const auto &p = middle[i];
      positions[i] = make_float3(p[0], p[1], p[2]);
    }
  }

  if (openPoints.size() != numPoints || closePoints.size() != numPoints) {
    TF_WARN("Ignoring BasisCurves motion with changing point count for %s", id.GetText());
    return;
  }

  const auto *centerPoints = hair->get_position();
  if (!PointsDiffer(openPoints, centerPoints, numPoints) &&
      !PointsDiffer(closePoints, centerPoints, numPoints)) {
    return;
  }

  hair->set_motion_steps(kCurveMotionSteps);
  hair->set_use_motion_blur(true);
  Attribute *motionPoints = hair->attributes.find(ATTR_STD_POSITION);
  motionPoints->add_motion(hair);
  auto *openData = motionPoints->data_for_write<packed_float3>(1);
  auto *closeData = motionPoints->data_for_write<packed_float3>(2);
  for (size_t i = 0; i < numPoints; ++i) {
    const GfVec3f &openPoint = openPoints[i];
    const GfVec3f &closePoint = closePoints[i];
    openData[i] = make_float3(openPoint[0], openPoint[1], openPoint[2]);
    closeData[i] = make_float3(closePoint[0], closePoint[1], closePoint[2]);
  }

  if (CurveMotionDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_CURVE_MOTION prim=%s sampled_steps=%zu cycles_steps=%u points=%zu "
                 "open=%g close=%g\n",
                 id.GetText(),
                 pointSamples.count,
                 kCurveMotionSteps,
                 numPoints,
                 openTime,
                 closeTime);
  }
}

}  // namespace

HdCyclesCurves::HdCyclesCurves(const SdfPath &rprimId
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

HdCyclesCurves::~HdCyclesCurves() = default;

HdDirtyBits HdCyclesCurves::GetInitialDirtyBitsMask() const
{
  HdDirtyBits bits = HdCyclesGeometry::GetInitialDirtyBitsMask();
  bits |= HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyWidths |
          HdChangeTracker::DirtyPrimvar | HdChangeTracker::DirtyTopology;
  return bits;
}

HdDirtyBits HdCyclesCurves::_PropagateDirtyBits(HdDirtyBits bits) const
{
  if (bits & (HdChangeTracker::DirtyTopology)) {
    // Changing topology clears the geometry, so need to populate everything again
    bits |= HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyWidths |
            HdChangeTracker::DirtyPrimvar;
  }

  return bits;
}

void HdCyclesCurves::Populate(HdSceneDelegate *sceneDelegate,
                            HdRenderParam *renderParam,
                            HdDirtyBits dirtyBits,
                            bool &rebuild)
{
  if (HdChangeTracker::IsTopologyDirty(dirtyBits, GetId())) {
    PopulateTopology(sceneDelegate);
  }

  if (dirtyBits & (HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyWidths)) {
    const bool pointsValid = PopulatePoints(sceneDelegate);
    const bool widthsValid = PopulateWidths(sceneDelegate);
    if (pointsValid && widthsValid) {
      auto *session = static_cast<HdCyclesSession *>(renderParam);
      double open, close;
      session->GetShutterInterval(open, close);
      if (_useMotionBlur) {
        PopulateCurveMotion(_geom, sceneDelegate, GetId(), open, close,
                            static_cast<const Scene *>(_geom->get_owner())->need_motion() == Scene::MOTION_BLUR);
      }
    }
  }

  if (dirtyBits & HdChangeTracker::DirtyPrimvar) {
    PopulatePrimvars(sceneDelegate);
  }

  rebuild = (_geom->position_is_modified()) || (_geom->radius_is_modified());
}

bool HdCyclesCurves::PopulatePoints(HdSceneDelegate *sceneDelegate)
{
  ResetCurveMotion(_geom);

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

  const auto points = CurveSampling(GetBasisCurvesTopology(sceneDelegate)).evaluate(value.UncheckedGet<VtVec3fArray>());
  if (points.size() != _geom->num_keys()) {
    TF_WARN("Invalid points count for %s", GetId().GetText());
    return false;
  }

  array<float3> pointsDataCycles;
  pointsDataCycles.reserve(points.size());

  for (const GfVec3f &point : points) {
    pointsDataCycles.push_back_reserved(make_float3(point[0], point[1], point[2]));
  }

  auto *positions = _geom->get_position_for_write();
  std::copy(pointsDataCycles.begin(), pointsDataCycles.end(), positions);
  return true;
}

bool HdCyclesCurves::PopulateWidths(HdSceneDelegate *sceneDelegate)
{
  const VtValue value = GetPrimvar(sceneDelegate, HdTokens->widths);
  const HdInterpolation interpolation = GetPrimvarInterpolation(sceneDelegate, HdTokens->widths);

  if (!value.IsHolding<VtFloatArray>()) {
    TF_WARN("Invalid widths data for %s", GetId().GetText());
    return false;
  }

  auto widths = value.UncheckedGet<VtFloatArray>();
  if (interpolation == HdInterpolationVertex || interpolation == HdInterpolationVarying) {
    widths = CurveSampling(GetBasisCurvesTopology(sceneDelegate)).evaluate(
        widths, interpolation == HdInterpolationVarying);
  }

  array<float> radiusDataCycles;
  // Every supported interpolation expands to one radius per curve key.
  radiusDataCycles.reserve(_geom->num_keys());

  if (interpolation == HdInterpolationConstant) {
    if (widths.size() != 1) {
      TF_WARN("Invalid constant widths count for %s", GetId().GetText());
      return false;
    }

    const float constantRadius = widths[0] * 0.5f;

    for (size_t i = 0; i < _geom->num_keys(); ++i) {
      radiusDataCycles.push_back_reserved(constantRadius);
    }
  }
  else if (interpolation == HdInterpolationUniform) {
    if (widths.size() != _geom->num_curves()) {
      TF_WARN("Invalid uniform widths count for %s", GetId().GetText());
      return false;
    }

    const auto &curveFirstKey = _geom->get_curve_first_key();
    for (size_t curve = 0; curve < _geom->num_curves(); ++curve) {
      const size_t firstKey = curveFirstKey[curve];
      const size_t lastKey = (curve + 1 < _geom->num_curves()) ?
                                 curveFirstKey[curve + 1] :
                                 _geom->num_keys();
      const float uniformRadius = widths[curve] * 0.5f;
      for (size_t key = firstKey; key < lastKey; ++key) {
        radiusDataCycles.push_back_reserved(uniformRadius);
      }
    }
  }
  else if (interpolation == HdInterpolationVertex || interpolation == HdInterpolationVarying) {
    if (widths.size() != _geom->num_keys()) {
      TF_WARN("Invalid vertex widths count for %s", GetId().GetText());
      return false;
    }

    for (size_t i = 0; i < _geom->num_keys(); ++i) {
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

void HdCyclesCurves::PopulatePrimvars(HdSceneDelegate *sceneDelegate)
{
  Scene *const scene = (Scene *)_geom->get_owner();

  const std::pair<HdInterpolation, AttributeElement> interpolations[] = {
      std::make_pair(HdInterpolationVertex, ATTR_ELEMENT_CURVE_KEY),
      std::make_pair(HdInterpolationVarying, ATTR_ELEMENT_CURVE_KEY),
      std::make_pair(HdInterpolationUniform, ATTR_ELEMENT_CURVE),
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
      else if (desc.name == HdTokens->normals && interpolation.first == HdInterpolationVertex) {
        std = ATTR_STD_VERTEX_NORMAL;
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
        AttributeElement elem = interpolation.second;
        if (std == ATTR_STD_VERTEX_NORMAL) {
          elem = ATTR_ELEMENT_CURVE_KEY_NORMAL;
        }
        if (interpolation.first == HdInterpolationVertex || interpolation.first == HdInterpolationVarying) {
          const CurveSampling sampling(GetBasisCurvesTopology(sceneDelegate));
          const bool varying = interpolation.first == HdInterpolationVarying;
          if (value.IsHolding<VtFloatArray>()) value = sampling.evaluate(value.UncheckedGet<VtFloatArray>(), varying);
          else if (value.IsHolding<VtVec2fArray>()) value = sampling.evaluate(value.UncheckedGet<VtVec2fArray>(), varying);
          else if (value.IsHolding<VtVec3fArray>()) value = sampling.evaluate(value.UncheckedGet<VtVec3fArray>(), varying);
          else if (value.IsHolding<VtVec4fArray>()) value = sampling.evaluate(value.UncheckedGet<VtVec4fArray>(), varying);
          if (value.GetArraySize() != sampling.keys.size()) continue;
        }
        ApplyPrimvars(_geom->attributes, name, value, elem, std);
      }
    }
  }
}

void HdCyclesCurves::PopulateTopology(HdSceneDelegate *sceneDelegate)
{
  // Clear geometry before populating it again with updated topology
  _geom->clear(true);

  const HdBasisCurvesTopology topology = GetBasisCurvesTopology(sceneDelegate);
  const bool isSupportedLinear = topology.GetCurveType() == HdTokens->linear &&
                                 topology.GetCurveWrap() == HdTokens->nonperiodic &&
                                 !topology.HasIndices();

  _geom->curve_shape = CURVE_RIBBON;
  if (isSupportedLinear) {
    _geom->curve_shape = CURVE_THICK_LINEAR;
  }

  if (CurveTopologyDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_CURVE_TOPOLOGY prim=%s type=%s basis=%s wrap=%s indexed=%d "
                 "cycles_shape=%s\n",
                 GetId().GetText(),
                 topology.GetCurveType().GetText(),
                 topology.GetCurveBasis().GetText(),
                 topology.GetCurveWrap().GetText(),
                 topology.HasIndices() ? 1 : 0,
                 isSupportedLinear ? "thick_linear" : "ribbon_fallback");
  }

  const CurveSampling sampling(topology);
  _geom->resize_curves(sampling.starts.size(), sampling.keys.size());
  std::copy(sampling.starts.begin(), sampling.starts.end(), _geom->get_curve_first_key().data());
  std::fill_n(_geom->get_radius_for_write(), sampling.keys.size(), 0.0f);

  std::fill_n(_geom->get_curve_shader().data(), _geom->get_curve_shader().size(), 0);

  _geom->tag_curve_first_key_modified();
  _geom->tag_curve_shader_modified();
}

void HdCyclesCurves::RefreshMotionForShutter(HdSceneDelegate *delegate, double open, double close, Scene *scene) const
{
  if (!_geom || !_useMotionBlur || IsReusedPrototype()) return;
  auto *self = const_cast<HdCyclesCurves *>(this);
  if (self->PopulatePoints(delegate)) {
    PopulateCurveMotion(_geom, delegate, GetId(), open, close,
                        scene->need_motion() == Scene::MOTION_BLUR);
    _geom->tag_update(scene, false);
  }
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
