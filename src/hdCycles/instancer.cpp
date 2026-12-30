/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "instancer.h"
#include "instancer_transform.h"

#include <pxr/base/gf/quatd.h>
#include <pxr/base/gf/quatf.h>
#include <pxr/base/gf/quath.h>
#include <pxr/base/tf/getenv.h>
#include <pxr/base/tf/token.h>
#include <pxr/imaging/hd/sceneDelegate.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <functional>
#include <mutex>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

struct SharedPrototypeEntry {
  CCL_NS::Geometry *geom = nullptr;
  size_t refCount = 0;
};

struct SharedPrototypeKey {
  const CCL_NS::Scene *scene = nullptr;
  std::string key;

  bool operator==(const SharedPrototypeKey &other) const
  {
    return scene == other.scene && key == other.key;
  }
};

struct SharedPrototypeKeyHash {
  size_t operator()(const SharedPrototypeKey &k) const noexcept
  {
    const size_t h1 = std::hash<const CCL_NS::Scene *>{}(k.scene);
    const size_t h2 = std::hash<std::string>{}(k.key);
    return h1 ^ (h2 + 0x9e3779b97f4a7c15ULL + (h1 << 6) + (h1 >> 2));
  }
};

std::mutex gSharedPrototypeMutex;
std::unordered_map<SharedPrototypeKey, SharedPrototypeEntry, SharedPrototypeKeyHash>
    gSharedPrototypes;

const TfToken kCryptomatteAssetPrimvar("cryptomatte_asset");

bool InstancerDiagnosticsEnabled()
{
  const std::string value = TfGetenv("HDCYCLES_INSTANCER_DIAGNOSTICS");
  return !value.empty() && value[0] != '0';
}

template<typename Samples> bool SamplesHaveStableCardinality(const Samples &samples)
{
  for (size_t i = 1; i < samples.count; ++i) {
    if (samples.values[i].size() != samples.values[0].size()) {
      return false;
    }
  }
  return true;
}

template<typename Quaternion>
VtVec4fArray QuaternionsToVec4f(const VtArray<Quaternion> &quaternions)
{
  VtVec4fArray rotations(quaternions.size());
  for (size_t i = 0; i < quaternions.size(); ++i) {
    const auto imaginary = quaternions[i].GetImaginary();
    rotations[i] = GfVec4f(float(quaternions[i].GetReal()),
                           float(imaginary[0]),
                           float(imaginary[1]),
                           float(imaginary[2]));
  }
  return rotations;
}

bool UnboxRotations(const VtValue &boxed, VtVec4fArray *rotations)
{
  if (boxed.IsHolding<VtVec4fArray>()) {
    *rotations = boxed.Get<VtVec4fArray>();
  }
  else if (boxed.IsHolding<VtArray<GfQuath>>()) {
    *rotations = QuaternionsToVec4f(boxed.Get<VtArray<GfQuath>>());
  }
  else if (boxed.IsHolding<VtArray<GfQuatf>>()) {
    *rotations = QuaternionsToVec4f(boxed.Get<VtArray<GfQuatf>>());
  }
  else if (boxed.IsHolding<VtArray<GfQuatd>>()) {
    *rotations = QuaternionsToVec4f(boxed.Get<VtArray<GfQuatd>>());
  }
  else {
    rotations->clear();
    return false;
  }
  return !rotations->empty();
}

template<unsigned int Capacity>
bool UnboxRotations(const HdTimeSampleArray<VtValue, Capacity> &boxed,
                    HdTimeSampleArray<VtVec4fArray, Capacity> *rotations)
{
  bool valid = true;
  rotations->Resize(static_cast<unsigned int>(boxed.count));
  rotations->times = boxed.times;
  for (size_t i = 0; i < boxed.count; ++i) {
    valid = UnboxRotations(boxed.values[i], &rotations->values[i]) && valid;
  }
  return valid;
}

template<typename Samples>
void IncludeMotionRange(const Samples &samples,
                        bool *hasMotion,
                        float *openTime,
                        float *closeTime)
{
  if (samples.count <= 1) {
    return;
  }

  if (!*hasMotion) {
    *hasMotion = true;
    *openTime = samples.times[0];
    *closeTime = samples.times[samples.count - 1];
    return;
  }

  *hasMotion = true;
  *openTime = std::min(*openTime, samples.times[0]);
  *closeTime = std::max(*closeTime, samples.times[samples.count - 1]);
}

bool DisplayColorsAreFinite(const VtVec3fArray &colors)
{
  for (const GfVec3f &color : colors) {
    if (!std::isfinite(color[0]) || !std::isfinite(color[1]) || !std::isfinite(color[2])) {
      return false;
    }
  }
  return true;
}

bool UnboxAssetNames(const VtValue &value, std::vector<std::string> *names)
{
  names->clear();
  if (value.IsHolding<VtArray<std::string>>()) {
    const VtArray<std::string> &values = value.Get<VtArray<std::string>>();
    names->assign(values.begin(), values.end());
  }
  else if (value.IsHolding<VtArray<TfToken>>()) {
    for (const TfToken &token : value.Get<VtArray<TfToken>>()) {
      names->push_back(token.GetString());
    }
  }
  else if (value.IsHolding<VtIntArray>()) {
    for (const int id : value.Get<VtIntArray>()) {
      names->push_back(std::to_string(id));
    }
  }
  else {
    return false;
  }
  return true;
}

}  // namespace

HdCyclesInstancer::HdCyclesInstancer(HdSceneDelegate *delegate,
                                     const SdfPath &instancerId
#if PXR_VERSION <= 2011
                                     ,
                                     const SdfPath &parentId
#endif
                                     )
    : HdInstancer(delegate,
                  instancerId
#if PXR_VERSION <= 2011
                  ,
                  parentId
#endif
      )
{
}

HdCyclesInstancer::~HdCyclesInstancer() {}

#if PXR_VERSION > 2011
void HdCyclesInstancer::Sync(HdSceneDelegate *sceneDelegate,
                             HdRenderParam * /*renderParam*/,
                             HdDirtyBits *dirtyBits)
{
  _UpdateInstancer(sceneDelegate, dirtyBits);

  if (HdChangeTracker::IsAnyPrimvarDirty(*dirtyBits, GetId())) {
    SyncPrimvars();
  }
}
#endif

void HdCyclesInstancer::SyncPrimvars()
{
  HdSceneDelegate *const sceneDelegate = GetDelegate();
  const HdDirtyBits dirtyBits =
      sceneDelegate->GetRenderIndex().GetChangeTracker().GetInstancerDirtyBits(GetId());
  bool hasDisplayColor = false;
  bool hasCryptomatteAsset = false;

  for (const HdPrimvarDescriptor &desc :
       sceneDelegate->GetPrimvarDescriptors(GetId(), HdInterpolationInstance))
  {
    if (InstancerDiagnosticsEnabled()) {
      const VtValue value = sceneDelegate->Get(GetId(), desc.name);
      std::fprintf(stderr,
                   "HDCYCLES_INSTANCER_DIAGNOSTICS primvar instancer=%s name=%s type=%s\n",
                   GetId().GetText(),
                   desc.name.GetText(),
                   value.GetTypeName().c_str());
      std::fflush(stderr);
    }

    if (desc.name == HdTokens->displayColor) {
      hasDisplayColor = true;
      const VtValue value = sceneDelegate->Get(GetId(), desc.name);
      if (value.IsHolding<VtVec3fArray>()) {
        const VtVec3fArray &colors = value.Get<VtVec3fArray>();
        if (DisplayColorsAreFinite(colors)) {
          _displayColor = colors;
        }
        else {
          _displayColor.clear();
          TF_WARN("Ignoring non-finite PointInstancer displayColor for %s", GetId().GetText());
        }
      }
      else {
        _displayColor.clear();
        TF_WARN("Ignoring invalid PointInstancer displayColor for %s", GetId().GetText());
      }
      continue;
    }

    if (desc.name == kCryptomatteAssetPrimvar) {
      hasCryptomatteAsset = true;
      const VtValue value = sceneDelegate->Get(GetId(), desc.name);
      if (!UnboxAssetNames(value, &_cryptomatteAssetNames)) {
        _cryptomatteAssetNames.clear();
        TF_WARN("Ignoring invalid PointInstancer cryptomatte_asset for %s", GetId().GetText());
      }
      continue;
    }

    if (!HdChangeTracker::IsPrimvarDirty(dirtyBits, GetId(), desc.name)) {
      continue;
    }

    const VtValue value = sceneDelegate->Get(GetId(), desc.name);
    if (value.IsEmpty()) {
      continue;
    }

#if PXR_VERSION < 2311
    if (desc.name == HdInstancerTokens->translate) {
      _translate = value.Get<VtVec3fArray>();
    }
    else if (desc.name == HdInstancerTokens->rotate) {
      UnboxRotations(value, &_rotate);
    }
    else if (desc.name == HdInstancerTokens->scale) {
      _scale = value.Get<VtVec3fArray>();
    }
    else if (desc.name == HdInstancerTokens->instanceTransform) {
      _instanceTransform = value.Get<VtMatrix4dArray>();
    }
#else
    if (desc.name == HdInstancerTokens->instanceTranslations) {
      _translate = value.Get<VtVec3fArray>();
    }
    else if (desc.name == HdInstancerTokens->instanceRotations) {
      UnboxRotations(value, &_rotate);
    }
    else if (desc.name == HdInstancerTokens->instanceScales) {
      _scale = value.Get<VtVec3fArray>();
    }
    else if (desc.name == HdInstancerTokens->instanceTransforms) {
      _instanceTransform = value.Get<VtMatrix4dArray>();
    }
    else if (value.IsHolding<VtFloatArray>() || value.IsHolding<VtIntArray>() ||
             value.IsHolding<VtVec3fArray>())
    {
      _customPrimvars[desc.name] = value;
    }
#endif
  }

  if (!hasDisplayColor) {
    _displayColor.clear();
  }
  if (!hasCryptomatteAsset) {
    _cryptomatteAssetNames.clear();
  }

  sceneDelegate->GetRenderIndex().GetChangeTracker().MarkInstancerClean(GetId());
}

VtMatrix4dArray HdCyclesInstancer::ComputeInstanceTransforms(const SdfPath &prototypeId)
{
#if PXR_VERSION <= 2011
  SyncPrimvars();
#endif

  return ComputeInstanceTransformsForValues(
      prototypeId,
      _translate,
      _rotate,
      _scale,
      _instanceTransform,
      GetDelegate()->GetInstancerTransform(GetId()));
}

VtVec3fArray HdCyclesInstancer::ComputeInstanceColors(const SdfPath &prototypeId)
{
#if PXR_VERSION <= 2011
  SyncPrimvars();
#endif

  const VtIntArray instanceIndices = GetDelegate()->GetInstanceIndices(GetId(), prototypeId);
  auto *const parent = static_cast<HdCyclesInstancer *>(
      GetDelegate()->GetRenderIndex().GetInstancer(GetParentId()));

  if (!_displayColor.empty()) {
    VtVec3fArray localColors;
    localColors.reserve(instanceIndices.size());
    for (const int index : instanceIndices) {
      if (index < 0 || static_cast<size_t>(index) >= _displayColor.size()) {
        TF_WARN("Ignoring PointInstancer display color index %d for %s",
                index,
                GetId().GetText());
        return {};
      }
      localColors.push_back(_displayColor[index]);
    }

    if (!parent) {
      return localColors;
    }

    const size_t parentCount = parent->ComputeInstanceTransforms(GetId()).size();
    VtVec3fArray colors;
    colors.reserve(parentCount * localColors.size());
    for (size_t parentIndex = 0; parentIndex < parentCount; ++parentIndex) {
      for (const GfVec3f &color : localColors) {
        colors.push_back(color);
      }
    }
    return colors;
  }

  if (!parent) {
    return {};
  }

  const VtMatrix4dArray parentTransforms = parent->ComputeInstanceTransforms(GetId());
  const VtVec3fArray parentColors = parent->ComputeInstanceColors(GetId());
  if (parentColors.empty()) {
    return {};
  }
  if (parentColors.size() != parentTransforms.size()) {
    TF_WARN("Ignoring nested PointInstancer display colors with mismatched parent cardinality "
            "for %s",
            GetId().GetText());
    return {};
  }

  VtVec3fArray colors;
  colors.reserve(parentColors.size() * instanceIndices.size());
  for (const GfVec3f &parentColor : parentColors) {
    for (size_t localIndex = 0; localIndex < instanceIndices.size(); ++localIndex) {
      colors.push_back(parentColor);
    }
  }
  return colors;
}

std::unordered_map<TfToken, VtValue, TfToken::HashFunctor>
HdCyclesInstancer::ComputeInstanceCustomPrimvars(const SdfPath &prototypeId)
{
  std::unordered_map<TfToken, VtValue, TfToken::HashFunctor> result;
  const VtIntArray instanceIndices = GetDelegate()->GetInstanceIndices(GetId(), prototypeId);
  auto *const parent = static_cast<HdCyclesInstancer *>(
      GetDelegate()->GetRenderIndex().GetInstancer(GetParentId()));

  if (parent) {
    const auto parentPrimvars = parent->ComputeInstanceCustomPrimvars(GetId());
    for (const auto &kv : parentPrimvars) {
      if (kv.second.IsHolding<VtFloatArray>()) {
        const auto &src = kv.second.UncheckedGet<VtFloatArray>();
        VtFloatArray dst;
        dst.reserve(src.size() * instanceIndices.size());
        for (const float v : src) {
          for (size_t j = 0; j < instanceIndices.size(); ++j) dst.push_back(v);
        }
        result[kv.first] = VtValue(dst);
      }
      else if (kv.second.IsHolding<VtIntArray>()) {
        const auto &src = kv.second.UncheckedGet<VtIntArray>();
        VtIntArray dst;
        dst.reserve(src.size() * instanceIndices.size());
        for (const int v : src) {
          for (size_t j = 0; j < instanceIndices.size(); ++j) dst.push_back(v);
        }
        result[kv.first] = VtValue(dst);
      }
      else if (kv.second.IsHolding<VtVec3fArray>()) {
        const auto &src = kv.second.UncheckedGet<VtVec3fArray>();
        VtVec3fArray dst;
        dst.reserve(src.size() * instanceIndices.size());
        for (const GfVec3f &v : src) {
          for (size_t j = 0; j < instanceIndices.size(); ++j) dst.push_back(v);
        }
        result[kv.first] = VtValue(dst);
      }
    }
  }

  const size_t parentCount = parent ? parent->ComputeInstanceTransforms(GetId()).size() : 1;
  for (const auto &kv : _customPrimvars) {
    if (kv.second.IsHolding<VtFloatArray>()) {
      const auto &src = kv.second.UncheckedGet<VtFloatArray>();
      VtFloatArray local;
      local.reserve(instanceIndices.size());
      bool ok = true;
      for (const int idx : instanceIndices) {
        if (idx < 0 || static_cast<size_t>(idx) >= src.size()) { ok = false; break; }
        local.push_back(src[idx]);
      }
      if (!ok) continue;
      VtFloatArray dst;
      dst.reserve(parentCount * local.size());
      for (size_t p = 0; p < parentCount; ++p)
        for (const float v : local) dst.push_back(v);
      result[kv.first] = VtValue(dst);
    }
    else if (kv.second.IsHolding<VtIntArray>()) {
      const auto &src = kv.second.UncheckedGet<VtIntArray>();
      VtIntArray local;
      local.reserve(instanceIndices.size());
      bool ok = true;
      for (const int idx : instanceIndices) {
        if (idx < 0 || static_cast<size_t>(idx) >= src.size()) { ok = false; break; }
        local.push_back(src[idx]);
      }
      if (!ok) continue;
      VtIntArray dst;
      dst.reserve(parentCount * local.size());
      for (size_t p = 0; p < parentCount; ++p)
        for (const int v : local) dst.push_back(v);
      result[kv.first] = VtValue(dst);
    }
    else if (kv.second.IsHolding<VtVec3fArray>()) {
      const auto &src = kv.second.UncheckedGet<VtVec3fArray>();
      VtVec3fArray local;
      local.reserve(instanceIndices.size());
      bool ok = true;
      for (const int idx : instanceIndices) {
        if (idx < 0 || static_cast<size_t>(idx) >= src.size()) { ok = false; break; }
        local.push_back(src[idx]);
      }
      if (!ok) continue;
      VtVec3fArray dst;
      dst.reserve(parentCount * local.size());
      for (size_t p = 0; p < parentCount; ++p)
        for (const GfVec3f &v : local) dst.push_back(v);
      result[kv.first] = VtValue(dst);
    }
  }
  return result;
}

std::vector<std::string> HdCyclesInstancer::ComputeInstanceAssetNames(
    const SdfPath &prototypeId)
{
#if PXR_VERSION <= 2011
  SyncPrimvars();
#endif

  if (_cryptomatteAssetNames.empty()) {
    return {};
  }

  const VtIntArray instanceIndices = GetDelegate()->GetInstanceIndices(GetId(), prototypeId);
  std::vector<std::string> localNames;
  localNames.reserve(instanceIndices.size());
  for (const int index : instanceIndices) {
    if (index < 0 || static_cast<size_t>(index) >= _cryptomatteAssetNames.size()) {
      TF_WARN("Ignoring PointInstancer cryptomatte_asset index %d for %s",
              index,
              GetId().GetText());
      return {};
    }
    localNames.push_back(_cryptomatteAssetNames[index]);
  }

  auto *const parent = static_cast<HdCyclesInstancer *>(
      GetDelegate()->GetRenderIndex().GetInstancer(GetParentId()));
  if (!parent) {
    return localNames;
  }

  const size_t parentCount = parent->ComputeInstanceTransforms(GetId()).size();
  std::vector<std::string> names;
  names.reserve(parentCount * localNames.size());
  for (size_t parentIndex = 0; parentIndex < parentCount; ++parentIndex) {
    names.insert(names.end(), localNames.begin(), localNames.end());
  }
  return names;
}

bool HdCyclesInstancer::SampleInstanceTransforms(const SdfPath &prototypeId,
                                                 TransformSamples *samples)
{
  samples->count = 0;

#if PXR_VERSION < 2311
  const TfToken translateToken = HdInstancerTokens->translate;
  const TfToken rotateToken = HdInstancerTokens->rotate;
  const TfToken scaleToken = HdInstancerTokens->scale;
  const TfToken transformToken = HdInstancerTokens->instanceTransform;
#else
  const TfToken translateToken = HdInstancerTokens->instanceTranslations;
  const TfToken rotateToken = HdInstancerTokens->instanceRotations;
  const TfToken scaleToken = HdInstancerTokens->instanceScales;
  const TfToken transformToken = HdInstancerTokens->instanceTransforms;
#endif

  HdTimeSampleArray<VtValue, 2> boxedTranslations;
  HdTimeSampleArray<VtValue, 2> boxedRotations;
  HdTimeSampleArray<VtValue, 2> boxedScales;
  HdTimeSampleArray<VtValue, 2> boxedInstanceTransforms;
  GetDelegate()->SamplePrimvar(GetId(), translateToken, &boxedTranslations);
  GetDelegate()->SamplePrimvar(GetId(), rotateToken, &boxedRotations);
  GetDelegate()->SamplePrimvar(GetId(), scaleToken, &boxedScales);
  GetDelegate()->SamplePrimvar(GetId(), transformToken, &boxedInstanceTransforms);

  if (InstancerDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_INSTANCER_DIAGNOSTICS motion_samples instancer=%s "
                 "translations=%zu rotations=%zu scales=%zu transforms=%zu "
                 "rotation_type=%s\n",
                 GetId().GetText(),
                 boxedTranslations.count,
                 boxedRotations.count,
                 boxedScales.count,
                 boxedInstanceTransforms.count,
                 boxedRotations.count > 0 ? boxedRotations.values[0].GetTypeName().c_str() : "none");
    std::fflush(stderr);
  }

  HdTimeSampleArray<VtVec3fArray, 2> translations;
  HdTimeSampleArray<VtVec4fArray, 2> rotations;
  HdTimeSampleArray<VtVec3fArray, 2> scales;
  HdTimeSampleArray<VtMatrix4dArray, 2> instanceTransforms;
  if (!translations.UnboxFrom(boxedTranslations)) {
    translations.count = 0;
  }
  if (!UnboxRotations(boxedRotations, &rotations)) {
    rotations.count = 0;
  }
  if (!scales.UnboxFrom(boxedScales)) {
    scales.count = 0;
  }
  if (!instanceTransforms.UnboxFrom(boxedInstanceTransforms)) {
    instanceTransforms.count = 0;
  }

  if (!SamplesHaveStableCardinality(translations) ||
      !SamplesHaveStableCardinality(rotations) ||
      !SamplesHaveStableCardinality(scales) ||
      !SamplesHaveStableCardinality(instanceTransforms))
  {
    TF_WARN("Ignoring instance motion with changing primvar count for %s", GetId().GetText());
    return false;
  }

  HdTimeSampleArray<GfMatrix4d, 2> instancerTransforms;
  GetDelegate()->SampleInstancerTransform(GetId(), &instancerTransforms);

  auto *const parent = static_cast<HdCyclesInstancer *>(
      GetDelegate()->GetRenderIndex().GetInstancer(GetParentId()));
  HdCyclesInstancer *grandparent = nullptr;
  if (parent) {
    grandparent = static_cast<HdCyclesInstancer *>(
        GetDelegate()->GetRenderIndex().GetInstancer(parent->GetParentId()));
  }
  HdCyclesInstancer *greatGrandparent = nullptr;
  if (grandparent) {
    greatGrandparent = static_cast<HdCyclesInstancer *>(
        GetDelegate()->GetRenderIndex().GetInstancer(grandparent->GetParentId()));
  }
  if (greatGrandparent) {
    TF_WARN("Ignoring nested instance motion deeper than three levels for %s",
            GetId().GetText());
    return false;
  }
  TransformSamples parentSamples;
  if (parent && !parent->SampleInstanceTransforms(GetId(), &parentSamples)) {
    TF_WARN("Ignoring nested instance motion with invalid parent samples for %s",
            GetId().GetText());
    return false;
  }

  bool hasMotion = false;
  float openTime = 0.0f;
  float closeTime = 0.0f;
  IncludeMotionRange(translations, &hasMotion, &openTime, &closeTime);
  IncludeMotionRange(rotations, &hasMotion, &openTime, &closeTime);
  IncludeMotionRange(scales, &hasMotion, &openTime, &closeTime);
  IncludeMotionRange(instanceTransforms, &hasMotion, &openTime, &closeTime);
  IncludeMotionRange(instancerTransforms, &hasMotion, &openTime, &closeTime);
  IncludeMotionRange(parentSamples, &hasMotion, &openTime, &closeTime);
  if (!hasMotion || openTime == closeTime) {
    return true;
  }

  const size_t expectedTransformCount = ComputeInstanceTransforms(prototypeId).size();
  samples->Resize(2);
  samples->times[0] = openTime;
  samples->times[1] = closeTime;
  for (size_t i = 0; i < samples->count; ++i) {
    const float time = samples->times[i];
    const GfMatrix4d instancerTransform =
        instancerTransforms.count > 0
            ? instancerTransforms.Resample(time)
            : GetDelegate()->GetInstancerTransform(GetId());
    VtMatrix4dArray parentTransforms;
    const VtMatrix4dArray *parentTransformsOverride = nullptr;
    if (parent) {
      parentTransforms = parentSamples.count > 0 ?
                             parentSamples.Resample(time) :
                             parent->ComputeInstanceTransforms(GetId());
      parentTransformsOverride = &parentTransforms;
    }

    VtMatrix4dArray sampledTransforms = ComputeInstanceTransformsForValues(
        prototypeId,
        translations.count > 0 ? translations.Resample(time) : _translate,
        rotations.count > 0 ? rotations.Resample(time) : _rotate,
        scales.count > 0 ? scales.Resample(time) : _scale,
        instanceTransforms.count > 0 ? instanceTransforms.Resample(time) : _instanceTransform,
        instancerTransform,
        parentTransformsOverride);
    if (sampledTransforms.size() != expectedTransformCount) {
      TF_WARN("Ignoring instance motion sample count %zu for %zu instances on %s",
              sampledTransforms.size(),
              expectedTransformCount,
              GetId().GetText());
      samples->count = 0;
      return false;
    }
    if (InstancerDiagnosticsEnabled()) {
      std::fprintf(stderr,
                   "HDCYCLES_INSTANCER_DIAGNOSTICS motion_result instancer=%s "
                   "time=%g parent_samples=%zu parent_transforms=%zu result=%zu expected=%zu\n",
                   GetId().GetText(),
                   time,
                   parentSamples.count,
                   parentTransforms.size(),
                   sampledTransforms.size(),
                   expectedTransformCount);
      std::fflush(stderr);
    }
    samples->values[i] = std::move(sampledTransforms);
  }
  return true;
}

VtMatrix4dArray HdCyclesInstancer::ComputeInstanceTransformsForValues(
    const SdfPath &prototypeId,
    const VtVec3fArray &translations,
    const VtVec4fArray &rotations,
    const VtVec3fArray &scales,
    const VtMatrix4dArray &instanceTransforms,
    const GfMatrix4d &instancerTransform,
    const VtMatrix4dArray *parentTransformsOverride)
{
  const VtIntArray instanceIndices = GetDelegate()->GetInstanceIndices(GetId(), prototypeId);

  const size_t localTransformCount = instanceIndices.size();
  VtMatrix4dArray parentTransforms;

  auto *const parent = static_cast<HdCyclesInstancer *>(
      GetDelegate()->GetRenderIndex().GetInstancer(GetParentId()));
  if (parentTransformsOverride) {
    parentTransforms = *parentTransformsOverride;
  }
  else if (parent) {
    parentTransforms = parent->ComputeInstanceTransforms(GetId());
  }

  const VtMatrix4dArray resultTransforms = ComputeInstanceTransformMatrices(
      instanceIndices, translations, rotations, scales, instanceTransforms,
      instancerTransform, (parentTransformsOverride || parent) ? &parentTransforms : nullptr);

  if (InstancerDiagnosticsEnabled()) {
    FILE *stream = stderr;
    const std::string diagnosticsFile = TfGetenv("HDCYCLES_INSTANCER_DIAGNOSTICS_FILE");
    if (!diagnosticsFile.empty()) {
      if (FILE *file = std::fopen(diagnosticsFile.c_str(), "a")) {
        stream = file;
      }
    }

    std::fprintf(stream,
                 "HDCYCLES_INSTANCER_DIAGNOSTICS instancer=%s prototype=%s parent=%s "
                 "indices=%zu local=%zu parent_transforms=%zu result=%zu\n",
                 GetId().GetText(),
                 prototypeId.GetText(),
                 GetParentId().GetText(),
                 instanceIndices.size(),
                 localTransformCount,
                 parentTransforms.size(),
                 resultTransforms.size());
    for (size_t i = 0; i < resultTransforms.size(); ++i) {
      const GfVec3d translation = resultTransforms[i].ExtractTranslation();
      std::fprintf(stream,
                   "HDCYCLES_INSTANCER_DIAGNOSTICS instancer=%s result_transform=%zu "
                   "translation=(%g,%g,%g)\n",
                   GetId().GetText(),
                   i,
                   translation[0],
                   translation[1],
                   translation[2]);
    }
    std::fflush(stream);
    if (stream != stderr) {
      std::fclose(stream);
    }
  }

  return resultTransforms;
}

CCL_NS::Geometry *HdCyclesInstancer::AcquireSharedPrototype(const CCL_NS::Scene *scene,
                                                            const std::string &prototypeKey)
{
  if (!scene || prototypeKey.empty()) {
    return nullptr;
  }
  std::lock_guard<std::mutex> lock(gSharedPrototypeMutex);
  auto it = gSharedPrototypes.find(SharedPrototypeKey{scene, prototypeKey});
  if (it == gSharedPrototypes.end() || !it->second.geom) {
    return nullptr;
  }
  ++it->second.refCount;
  return it->second.geom;
}

void HdCyclesInstancer::RegisterSharedPrototype(const CCL_NS::Scene *scene,
                                                const std::string &prototypeKey,
                                                CCL_NS::Geometry *geom)
{
  if (!scene || prototypeKey.empty() || !geom) {
    return;
  }
  std::lock_guard<std::mutex> lock(gSharedPrototypeMutex);
  SharedPrototypeEntry &entry = gSharedPrototypes[SharedPrototypeKey{scene, prototypeKey}];
  entry.geom = geom;
  entry.refCount = 1;
}

bool HdCyclesInstancer::ReleaseSharedPrototype(const CCL_NS::Scene *scene,
                                               const std::string &prototypeKey,
                                               CCL_NS::Geometry *geom)
{
  if (!scene || prototypeKey.empty()) {
    return true;
  }
  std::lock_guard<std::mutex> lock(gSharedPrototypeMutex);
  const SharedPrototypeKey key{scene, prototypeKey};
  auto it = gSharedPrototypes.find(key);
  if (it == gSharedPrototypes.end() || (geom && it->second.geom != geom)) {
    return true;
  }
  if (it->second.refCount > 1) {
    --it->second.refCount;
    return false;
  }
  gSharedPrototypes.erase(it);
  return true;
}

size_t HdCyclesInstancer::GetSharedPrototypeCount(const CCL_NS::Scene *scene)
{
  std::lock_guard<std::mutex> lock(gSharedPrototypeMutex);
  size_t count = 0;
  for (const auto &kv : gSharedPrototypes) {
    if (kv.first.scene == scene) {
      ++count;
    }
  }
  return count;
}

void HdCyclesInstancer::ClearSharedPrototypesForScene(const CCL_NS::Scene *scene)
{
  std::lock_guard<std::mutex> lock(gSharedPrototypeMutex);
  for (auto it = gSharedPrototypes.begin(); it != gSharedPrototypes.end();) {
    if (it->first.scene == scene) {
      it = gSharedPrototypes.erase(it);
    }
    else {
      ++it;
    }
  }
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
