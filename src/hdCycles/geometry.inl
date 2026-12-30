/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "geometry.h"
#include "instancer.h"
#include "material.h"
#include "session.h"
#include "scene/film.h"
#include "scene/geometry.h"
#include "scene/object.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "util/hash.h"

#include <pxr/base/tf/getenv.h>
#include <pxr/imaging/hd/sceneDelegate.h>
#include <pxr/imaging/hd/timeSampleArray.h>

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>

HDCYCLES_NAMESPACE_OPEN_SCOPE

extern Transform convert_transform(const GfMatrix4d &matrix);

namespace {

const TfToken kCryptomatteAssetPrimvar("cryptomatte_asset");
const TfToken kCyclesMotionBlurPrimvar("cycles_motion_blur");
const TfToken kCyclesObjectIdPrimvar("cycles_object_id");
const TfToken kCyclesReceiverLightSetPrimvar("cycles_receiver_light_set");
const TfToken kCyclesObjectReceiverLightSetPrimvar("cycles:object:receiver_light_set");
const TfToken kCyclesBlockerShadowSetPrimvar("cycles_blocker_shadow_set");
const TfToken kCyclesObjectBlockerShadowSetPrimvar("cycles:object:blocker_shadow_set");
const TfToken kCyclesLightSetMembershipPrimvar("cycles_light_set_membership");
const TfToken kCyclesObjectLightSetMembershipPrimvar("cycles:object:light_set_membership");
const TfToken kCyclesShadowSetMembershipPrimvar("cycles_shadow_set_membership");
const TfToken kCyclesObjectShadowSetMembershipPrimvar("cycles:object:shadow_set_membership");

bool ReadConstantBoolPrimvar(HdSceneDelegate *sceneDelegate,
                             const SdfPath &id,
                             const TfToken &name,
                             const HdInterpolation interpolation,
                             const bool fallback)
{
  if (interpolation != HdInterpolationConstant && interpolation != HdInterpolationUniform) {
    return fallback;
  }
  const VtValue value = sceneDelegate->Get(id, name);
  return value.IsHolding<bool>() ? value.UncheckedGet<bool>() : fallback;
}

int ReadConstantIntPrimvar(HdSceneDelegate *sceneDelegate,
                           const SdfPath &id,
                           const TfToken &name,
                           const HdInterpolation interpolation,
                           const int fallback)
{
  if (interpolation != HdInterpolationConstant && interpolation != HdInterpolationUniform) {
    return fallback;
  }
  const VtValue value = sceneDelegate->Get(id, name);
  return value.IsHolding<int>() ? value.UncheckedGet<int>() : fallback;
}

bool TryExtractUint64(const VtValue &value, uint64_t &out)
{
  if (value.IsHolding<uint64_t>()) {
    out = value.UncheckedGet<uint64_t>();
    return true;
  }
  if (value.IsHolding<int64_t>()) {
    out = static_cast<uint64_t>(value.UncheckedGet<int64_t>());
    return true;
  }
  if (value.IsHolding<uint32_t>()) {
    out = static_cast<uint64_t>(value.UncheckedGet<uint32_t>());
    return true;
  }
  if (value.IsHolding<int>()) {
    out = static_cast<uint64_t>(value.UncheckedGet<int>());
    return true;
  }
  return false;
}

VtValue ReadObjectAttribute(HdSceneDelegate *sceneDelegate,
                            const SdfPath &id,
                            const TfToken &name,
                            const HdInterpolation interpolation)
{
  if (interpolation == HdInterpolationConstant || interpolation == HdInterpolationUniform) {
    const VtValue value = sceneDelegate->Get(id, name);
    if (!value.IsEmpty()) {
      return value;
    }
  }
  VtValue value = sceneDelegate->Get(id, name);
  if (value.IsEmpty()) {
    value = sceneDelegate->Get(id, TfToken(std::string("primvars:") + name.GetString()));
  }
  return value;
}

bool GeometryDisplacementDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_DISPLACEMENT_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

bool GeometryInstancerDiagnosticsEnabled()
{
  const std::string value = TfGetenv("HDCYCLES_INSTANCER_DIAGNOSTICS");
  return !value.empty() && value[0] != '0';
}

FILE *OpenGeometryInstancerDiagnosticsStream()
{
  const std::string diagnosticsFile = TfGetenv("HDCYCLES_INSTANCER_DIAGNOSTICS_FILE");
  if (!diagnosticsFile.empty()) {
    if (FILE *file = std::fopen(diagnosticsFile.c_str(), "a")) {
      return file;
    }
  }
  return stderr;
}

void CloseGeometryInstancerDiagnosticsStream(FILE *stream)
{
  std::fflush(stream);
  if (stream != stderr) {
    std::fclose(stream);
  }
}

const char *GeometryDisplacementMethodName(const DisplacementMethod method)
{
  switch (method) {
    case DISPLACE_BUMP:
      return "bump";
    case DISPLACE_TRUE:
      return "true";
    case DISPLACE_BOTH:
      return "both";
    default:
      return "unknown";
  }
}

}  // namespace

template<typename Base, typename CyclesBase>
HdCyclesGeometry<Base, CyclesBase>::HdCyclesGeometry(const SdfPath &rprimId
#if PXR_VERSION < 2102
                                                     ,
                                                     const SdfPath &instancerId
#endif
                                                     )
    : Base(rprimId
#if PXR_VERSION < 2102

           ,
           instancerId
#endif
           ),
      _geomTransform(1.0)
{
}

template<typename Base, typename CyclesBase>
void HdCyclesGeometry<Base, CyclesBase>::_InitRepr(const TfToken &reprToken,
                                                   HdDirtyBits *dirtyBits)
{
  TF_UNUSED(reprToken);
  TF_UNUSED(dirtyBits);
}

template<typename Base, typename CyclesBase>
HdDirtyBits HdCyclesGeometry<Base, CyclesBase>::GetInitialDirtyBitsMask() const
{
  return HdChangeTracker::DirtyPrimID | HdChangeTracker::DirtyTransform |
         HdChangeTracker::DirtyMaterialId | HdChangeTracker::DirtyVisibility |
         HdChangeTracker::DirtyInstancer;
}

template<typename Base, typename CyclesBase>
HdDirtyBits HdCyclesGeometry<Base, CyclesBase>::_PropagateDirtyBits(HdDirtyBits bits) const
{
  return bits;
}

template<typename Base, typename CyclesBase>
void HdCyclesGeometry<Base, CyclesBase>::Sync(HdSceneDelegate *sceneDelegate,
                                              HdRenderParam *renderParam,
                                              HdDirtyBits *dirtyBits,
                                              const TfToken &reprToken)
{
  TF_UNUSED(reprToken);

  if (*dirtyBits == HdChangeTracker::Clean) {
    return;
  }

  Initialize(renderParam);

#if PXR_VERSION >= 2102
  Base::_UpdateInstancer(sceneDelegate, dirtyBits);
  HdInstancer::_SyncInstancerAndParents(sceneDelegate->GetRenderIndex(), Base::GetInstancerId());
#endif
  Base::_UpdateVisibility(sceneDelegate, dirtyBits);

  const SceneLock lock(renderParam);

  if (*dirtyBits & HdChangeTracker::DirtyMaterialId) {
#if HD_API_VERSION >= 37 && PXR_VERSION >= 2105
    Base::SetMaterialId(sceneDelegate->GetMaterialId(Base::GetId()));
#else
    Base::_SetMaterialId(sceneDelegate->GetRenderIndex().GetChangeTracker(),
                         sceneDelegate->GetMaterialId(Base::GetId()));
#endif

    const auto *const material = static_cast<const HdCyclesMaterial *>(
        sceneDelegate->GetRenderIndex().GetSprim(HdPrimTypeTokens->material,
                                                 Base::GetMaterialId()));

    array<Node *> usedShaders(1);
    if (material && material->GetCyclesShader()) {
      usedShaders[0] = material->GetCyclesShader();
    }
    else {
      usedShaders[0] = lock.scene->default_surface;
    }

    for (size_t shaderIndex = 0; shaderIndex < usedShaders.size(); ++shaderIndex) {
      Shader *shader = static_cast<Shader *>(usedShaders[shaderIndex]);
      shader->tag_used(lock.scene);

      if (GeometryDisplacementDiagnosticsEnabled()) {
        const bool trueDisplacementEligible = shader->has_displacement &&
                                              shader->get_displacement_method() != DISPLACE_BUMP;
        std::fprintf(stderr,
                     "HDCYCLES_DISPLACEMENT_DIAGNOSTICS prim=%s material=%s geometry_shader_state index=%zu shader=%s has_displacement=%s displacement_method=%s true_displacement_eligible=%s\n",
                     Base::GetId().GetText(),
                     Base::GetMaterialId().GetText(),
                     shaderIndex,
                     shader->name.c_str(),
                     shader->has_displacement ? "true" : "false",
                     GeometryDisplacementMethodName(shader->get_displacement_method()),
                     trueDisplacementEligible ? "true" : "false");
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS prim=%s material=%s geometry_shader_state index=%zu shader=%s has_displacement=%s displacement_method=%s true_displacement_eligible=%s",
                  Base::GetId().GetText(),
                  Base::GetMaterialId().GetText(),
                  shaderIndex,
                  shader->name.c_str(),
                  shader->has_displacement ? "true" : "false",
                  GeometryDisplacementMethodName(shader->get_displacement_method()),
                  trueDisplacementEligible ? "true" : "false");
      }
    }

    _geom->set_used_shaders(usedShaders);
  }

  const SdfPath &id = Base::GetId();
  bool cryptomatteAssetDirty = false;
  bool cyclesObjectControlsDirty = false;

  if (*dirtyBits & HdChangeTracker::DirtyPrimvar) {
    const std::string previousAssetName = _cryptomatteAssetName;
    _cryptomatteAssetName.clear();
    const HdInterpolation interpolation = GetPrimvarInterpolation(
        sceneDelegate, kCryptomatteAssetPrimvar);
    if (interpolation == HdInterpolationConstant || interpolation == HdInterpolationUniform) {
      const VtValue value = sceneDelegate->Get(id, kCryptomatteAssetPrimvar);
      if (value.IsHolding<std::string>()) {
        _cryptomatteAssetName = value.UncheckedGet<std::string>();
      }
      else if (value.IsHolding<TfToken>()) {
        _cryptomatteAssetName = value.UncheckedGet<TfToken>().GetString();
      }
      else if (value.IsHolding<int>()) {
        _cryptomatteAssetName = std::to_string(value.UncheckedGet<int>());
      }
      else if (!value.IsEmpty()) {
        TF_WARN("Ignoring non-string/integer cryptomatte_asset primvar on %s", id.GetText());
      }
    }
    cryptomatteAssetDirty = interpolation != HdInterpolationCount ||
                            previousAssetName != _cryptomatteAssetName;
    if (Base::GetInstancerId().IsEmpty()) {
      for (Object *instance : _instances) {
        instance->set_asset_name(ustring(_cryptomatteAssetName));
      }
    }

    const bool previousUseMotionBlur = _useMotionBlur;
    const int previousObjectPassId = _objectPassId;
    const unsigned int previousReceiverLightSet = _receiverLightSet;
    const unsigned int previousBlockerShadowSet = _blockerShadowSet;
    const uint64_t previousLightSetMembership = _lightSetMembership;
    const uint64_t previousShadowSetMembership = _shadowSetMembership;
    _useMotionBlur = ReadConstantBoolPrimvar(
        sceneDelegate,
        id,
        kCyclesMotionBlurPrimvar,
        GetPrimvarInterpolation(sceneDelegate, kCyclesMotionBlurPrimvar),
        true);
    _objectPassId = std::max(
        0,
        ReadConstantIntPrimvar(sceneDelegate,
                               id,
                               kCyclesObjectIdPrimvar,
                               GetPrimvarInterpolation(sceneDelegate, kCyclesObjectIdPrimvar),
                               0));

    auto readLightSetIndex = [&](const TfToken &fullName, const TfToken &shortName) -> unsigned int {
      VtValue v = ReadObjectAttribute(
          sceneDelegate, id, fullName, GetPrimvarInterpolation(sceneDelegate, fullName));
      if (v.IsEmpty()) {
        v = ReadObjectAttribute(
            sceneDelegate, id, shortName, GetPrimvarInterpolation(sceneDelegate, shortName));
      }
      uint64_t raw = 0;
      if (TryExtractUint64(v, raw)) {
        return static_cast<unsigned int>(std::min<uint64_t>(raw, 63));
      }
      return 0;
    };

    auto readLightSetMask = [&](const TfToken &fullName, const TfToken &shortName) -> uint64_t {
      VtValue v = ReadObjectAttribute(
          sceneDelegate, id, fullName, GetPrimvarInterpolation(sceneDelegate, fullName));
      if (v.IsEmpty()) {
        v = ReadObjectAttribute(
            sceneDelegate, id, shortName, GetPrimvarInterpolation(sceneDelegate, shortName));
      }
      uint64_t raw = ~uint64_t(0);
      if (TryExtractUint64(v, raw)) {
        return raw;
      }
      return ~uint64_t(0);
    };

    _receiverLightSet = readLightSetIndex(kCyclesObjectReceiverLightSetPrimvar,
                                          kCyclesReceiverLightSetPrimvar);
    _blockerShadowSet = readLightSetIndex(kCyclesObjectBlockerShadowSetPrimvar,
                                          kCyclesBlockerShadowSetPrimvar);
    _lightSetMembership = readLightSetMask(kCyclesObjectLightSetMembershipPrimvar,
                                           kCyclesLightSetMembershipPrimvar);
    _shadowSetMembership = readLightSetMask(kCyclesObjectShadowSetMembershipPrimvar,
                                            kCyclesShadowSetMembershipPrimvar);

    cyclesObjectControlsDirty = previousUseMotionBlur != _useMotionBlur ||
                                previousObjectPassId != _objectPassId ||
                                previousReceiverLightSet != _receiverLightSet ||
                                previousBlockerShadowSet != _blockerShadowSet ||
                                previousLightSetMembership != _lightSetMembership ||
                                previousShadowSetMembership != _shadowSetMembership;
  }

  if (GeometryInstancerDiagnosticsEnabled()) {
    FILE *stream = OpenGeometryInstancerDiagnosticsStream();
    std::fprintf(stream,
                 "HDCYCLES_INSTANCER_DIAGNOSTICS geometry_sync_enter id=%s instancer=%s "
                 "dirty_bits=%u transform_dirty=%d instancer_dirty=%d\n",
                 id.GetText(),
                 Base::GetInstancerId().GetText(),
                 static_cast<unsigned int>(*dirtyBits),
                 HdChangeTracker::IsTransformDirty(*dirtyBits, id) ? 1 : 0,
                 HdChangeTracker::IsInstancerDirty(*dirtyBits, id) ? 1 : 0);
    CloseGeometryInstancerDiagnosticsStream(stream);
  }

  if (HdChangeTracker::IsTransformDirty(*dirtyBits, id)) {
    _geomTransform = sceneDelegate->GetTransform(id);
  }

  const bool instanceStateDirty = HdChangeTracker::IsTransformDirty(*dirtyBits, id) ||
                                  HdChangeTracker::IsInstancerDirty(*dirtyBits, id) ||
                                  cryptomatteAssetDirty || cyclesObjectControlsDirty;
  if (instanceStateDirty)
  {
    HdTimeSampleArray<GfMatrix4d, Object::MAX_MOTION_STEPS> transformSamples;
    sceneDelegate->SampleTransform(id, &transformSamples);

    if (GeometryInstancerDiagnosticsEnabled()) {
      FILE *stream = OpenGeometryInstancerDiagnosticsStream();
      std::fprintf(stream,
                   "HDCYCLES_INSTANCER_DIAGNOSTICS geometry_sync id=%s instancer=%s "
                   "dirty_bits=%u\n",
                   id.GetText(),
                   Base::GetInstancerId().GetText(),
                   static_cast<unsigned int>(*dirtyBits));
      CloseGeometryInstancerDiagnosticsStream(stream);
    }

    auto *const instancer = static_cast<HdCyclesInstancer *>(
        sceneDelegate->GetRenderIndex().GetInstancer(Base::GetInstancerId()));

    VtMatrix4dArray transforms;
    VtVec3fArray instanceColors;
    std::vector<std::string> instanceAssetNames;
    HdCyclesInstancer::TransformSamples instanceTransformSamples;
    if (instancer) {
      transforms = instancer->ComputeInstanceTransforms(id);
      instanceColors = instancer->ComputeInstanceColors(id);
      instanceAssetNames = instancer->ComputeInstanceAssetNames(id);
      instancer->SampleInstanceTransforms(id, &instanceTransformSamples);
    }
    else {
      // Default to a single instance with an identity transform
      transforms.push_back(GfMatrix4d(1.0));
    }

    const bool colorsAligned = !instanceColors.empty() &&
                               instanceColors.size() == transforms.size();
    if (!instanceColors.empty() && !colorsAligned) {
      TF_WARN("Ignoring PointInstancer displayColor count %zu for %zu instances on %s",
              instanceColors.size(),
              transforms.size(),
              id.GetText());
    }
    const bool assetNamesAligned = !instanceAssetNames.empty() &&
                                   instanceAssetNames.size() == transforms.size();
    if (!instanceAssetNames.empty() && !assetNamesAligned) {
      TF_WARN("Ignoring PointInstancer cryptomatte_asset count %zu for %zu instances on %s",
              instanceAssetNames.size(),
              transforms.size(),
              id.GetText());
    }

    if (GeometryInstancerDiagnosticsEnabled()) {
      const GfVec3d translation = _geomTransform.ExtractTranslation();
      FILE *stream = OpenGeometryInstancerDiagnosticsStream();
      std::fprintf(stream,
                   "HDCYCLES_INSTANCER_DIAGNOSTICS geometry_transforms id=%s "
                   "instancer_found=%d transforms=%zu geom_translation=(%g,%g,%g)\n",
                   id.GetText(),
                   instancer != nullptr ? 1 : 0,
                   transforms.size(),
                   translation[0],
                   translation[1],
                   translation[2]);
      CloseGeometryInstancerDiagnosticsStream(stream);
    }

    const size_t oldSize = _instances.size();
    _instanceCount = transforms.size();
    const size_t storageSize = _instanceCount == 0 ? 1 : _instanceCount;

    // Keep one hidden storage object for an empty instancer. Populate paths use
    // the first object as the geometry prototype, and Hydra can transiently
    // report zero transforms while a PointInstancer is being resynchronized.
    for (size_t i = storageSize; i < oldSize; ++i) {
      lock.scene->delete_node(_instances[i]);
    }
    _instances.resize(storageSize);
    for (size_t i = oldSize; i < storageSize; ++i) {
      _instances[i] = lock.scene->create_node<Object>();
      InitializeInstance(static_cast<int>(i));
    }

    const auto customPrimvars = instancer ? instancer->ComputeInstanceCustomPrimvars(id) :
                                            std::unordered_map<TfToken, VtValue, TfToken::HashFunctor>{};
    for (size_t i = 0; i < storageSize; ++i) {
      assert(_instances[i]->attributes.size() >= 1 &&
             _instances[i]->attributes.front().name() ==
                 HdAovTokens->instanceId.GetString());
      const float instanceId =
          instancer && _instanceCount > 0 ? static_cast<float>(i) : -1.0f;
      _instances[i]->attributes.resize(1);
      _instances[i]->attributes.front() =
          ParamValue(HdAovTokens->instanceId.GetString(), instanceId);
      for (const auto &kv : customPrimvars) {
        if (kv.second.IsHolding<VtFloatArray>()) {
          const auto &arr = kv.second.UncheckedGet<VtFloatArray>();
          if (i < arr.size()) {
            _instances[i]->attributes.emplace_back(kv.first.GetString(), arr[i]);
          }
        }
        else if (kv.second.IsHolding<VtIntArray>()) {
          const auto &arr = kv.second.UncheckedGet<VtIntArray>();
          if (i < arr.size()) {
            _instances[i]->attributes.emplace_back(kv.first.GetString(), static_cast<float>(arr[i]));
          }
        }
        else if (kv.second.IsHolding<VtVec3fArray>()) {
          const auto &arr = kv.second.UncheckedGet<VtVec3fArray>();
          if (i < arr.size()) {
            const float3 c = make_float3(arr[i][0], arr[i][1], arr[i][2]);
            _instances[i]->attributes.emplace_back(kv.first.GetString(), TypeColor, 1, &c);
          }
        }
      }
    }

    // Update transforms of all instances
    for (size_t i = 0; i < transforms.size(); ++i) {
      const float metersPerUnit =
          static_cast<HdCyclesSession *>(renderParam)->GetStageMetersPerUnit();

      const Transform tfm = transform_scale(make_float3(metersPerUnit)) *
                            convert_transform(_geomTransform * transforms[i]);
      _instances[i]->set_tfm(tfm);
      if (colorsAligned) {
        const GfVec3f &color = instanceColors[i];
        _instances[i]->set_color(make_float3(color[0], color[1], color[2]));
      }
      else {
        _instances[i]->set_color(make_float3(0.8f, 0.8f, 0.8f));
      }
      _instances[i]->set_asset_name(
          ustring(assetNamesAligned ? instanceAssetNames[i] : _cryptomatteAssetName));

      bool validInstanceMotion = instanceTransformSamples.count > 1;
      for (size_t step = 0; step < instanceTransformSamples.count; ++step) {
        validInstanceMotion =
            validInstanceMotion &&
            instanceTransformSamples.values[step].size() == transforms.size();
      }

      if (!_useMotionBlur) {
        array<Transform> noMotion;
        _instances[i]->set_motion(noMotion);
      }
      else if (validInstanceMotion) {
        array<Transform> motion(instanceTransformSamples.count);
        for (size_t step = 0; step < instanceTransformSamples.count; ++step) {
          const GfMatrix4d geomTransform =
              transformSamples.count > 0
                  ? transformSamples.Resample(instanceTransformSamples.times[step])
                  : _geomTransform;
          motion[step] = transform_scale(make_float3(metersPerUnit)) *
                         convert_transform(geomTransform *
                                           instanceTransformSamples.values[step][i]);
        }
        _instances[i]->set_motion(motion);
      }
      else {
        array<Transform> motion(transformSamples.count);
        for (size_t step = 0; step < transformSamples.count; ++step) {
          motion[step] = transform_scale(make_float3(metersPerUnit)) *
                         convert_transform(transformSamples.values[step] * transforms[i]);
        }
        _instances[i]->set_motion(motion);
      }
    }
  }

  // Apply this after storage recovery so newly-created instances receive the
  // correct ID and the empty-instancer placeholder can never become visible.
  for (Object *instance : _instances) {
    instance->set_pass_id(_objectPassId > 0 ? _objectPassId : Base::GetPrimId() + 1);
    instance->set_receiver_light_set(_receiverLightSet);
    instance->set_blocker_shadow_set(_blockerShadowSet);
    instance->set_light_set_membership(_lightSetMembership);
    instance->set_shadow_set_membership(_shadowSetMembership);
  }

  if (HdChangeTracker::IsVisibilityDirty(*dirtyBits, id) ||
      HdChangeTracker::IsPrimvarDirty(*dirtyBits, id, TfToken("cycles:object:is_shadow_catcher")) ||
      HdChangeTracker::IsPrimvarDirty(*dirtyBits, id, TfToken("cycles:object:is_holdout")) ||
      HdChangeTracker::IsPrimvarDirty(*dirtyBits, id, TfToken("cycles:object:visibility:camera")) ||
      HdChangeTracker::IsPrimvarDirty(*dirtyBits, id, TfToken("cycles:object:visibility:diffuse")) ||
      HdChangeTracker::IsPrimvarDirty(*dirtyBits, id, TfToken("cycles:object:visibility:glossy")) ||
      HdChangeTracker::IsPrimvarDirty(*dirtyBits, id, TfToken("cycles:object:visibility:transmission")) ||
      HdChangeTracker::IsPrimvarDirty(*dirtyBits, id, TfToken("cycles:object:visibility:shadow")) ||
      instanceStateDirty || (*dirtyBits & HdChangeTracker::DirtyPrimvar))
  {
    auto readBoolAttr = [&](const char *attrName, const char *shortName, const bool fallback) -> bool {
      const TfToken tokFull(attrName);
      const TfToken tokShort(shortName);
      const HdInterpolation interpFull = GetPrimvarInterpolation(sceneDelegate, tokFull);
      if (interpFull == HdInterpolationConstant || interpFull == HdInterpolationUniform) {
        return ReadConstantBoolPrimvar(sceneDelegate, id, tokFull, interpFull, fallback);
      }
      const HdInterpolation interpShort = GetPrimvarInterpolation(sceneDelegate, tokShort);
      if (interpShort == HdInterpolationConstant || interpShort == HdInterpolationUniform) {
        return ReadConstantBoolPrimvar(sceneDelegate, id, tokShort, interpShort, fallback);
      }
      VtValue v = sceneDelegate->Get(id, tokFull);
      if (v.IsEmpty()) {
        v = sceneDelegate->Get(id, tokShort);
      }
      if (v.IsEmpty()) {
        v = sceneDelegate->Get(id, TfToken(std::string("primvars:") + attrName));
      }
      if (v.IsHolding<bool>()) {
        return v.UncheckedGet<bool>();
      }
      if (v.IsHolding<int>()) {
        return v.UncheckedGet<int>() != 0;
      }
      return fallback;
    };

    const bool isShadowCatcher = readBoolAttr("cycles:object:is_shadow_catcher", "cycles_is_shadow_catcher", false);
    const bool isHoldout = readBoolAttr("cycles:object:is_holdout", "cycles_is_holdout", false);
    const bool visCamera = readBoolAttr("cycles:object:visibility:camera", "cycles_vis_camera", true);
    const bool visDiffuse = readBoolAttr("cycles:object:visibility:diffuse", "cycles_vis_diffuse", true);
    const bool visGlossy = readBoolAttr("cycles:object:visibility:glossy", "cycles_vis_glossy", true);
    const bool visTransmission = readBoolAttr("cycles:object:visibility:transmission", "cycles_vis_transmission", true);
    const bool visShadow = readBoolAttr("cycles:object:visibility:shadow", "cycles_vis_shadow", true);

    uint32_t visMask = PATH_RAY_ALL_VISIBILITY;
    if (!visCamera) {
      visMask &= ~PATH_RAY_CAMERA;
    }
    if (!visDiffuse) {
      visMask &= ~PATH_RAY_DIFFUSE;
    }
    if (!visGlossy) {
      visMask &= ~PATH_RAY_GLOSSY;
    }
    if (!visTransmission) {
      visMask &= ~PATH_RAY_TRANSMIT;
    }
    if (!visShadow) {
      visMask &= ~PATH_RAY_SHADOW;
    }

    for (Object *instance : _instances) {
      instance->set_is_shadow_catcher(isShadowCatcher);
      instance->set_use_holdout(isHoldout);
      instance->set_visibility(Base::IsVisible() && _instanceCount > 0 ? visMask : 0);
    }
    if (isShadowCatcher) {
      lock.scene->film->set_use_approximate_shadow_catcher(true);
      lock.scene->film->tag_modified();
    }
  }

  if (GeometryInstancerDiagnosticsEnabled()) {
    FILE *stream = OpenGeometryInstancerDiagnosticsStream();
    std::fprintf(stream,
                 "HDCYCLES_INSTANCER_DIAGNOSTICS geometry_instances id=%s prim_visible=%d "
                 "logical_instances=%zu storage_instances=%zu\n",
                 id.GetText(),
                 Base::IsVisible() ? 1 : 0,
                 _instanceCount,
                 _instances.size());
    for (size_t i = 0; i < _instances.size(); ++i) {
      const Transform objectTransform = _instances[i]->get_tfm();
      const float instanceId = _instances[i]->attributes.front().get_float(-1.0f);
      std::fprintf(stream,
                   "HDCYCLES_INSTANCER_DIAGNOSTICS geometry_object id=%s index=%zu "
                   "visibility=%u instance_id=%g pass_id=%d translation=(%g,%g,%g)\n",
                   id.GetText(),
                   i,
                   _instances[i]->get_visibility(),
                   instanceId,
                   _instances[i]->get_pass_id(),
                   objectTransform.x.w,
                   objectTransform.y.w,
                   objectTransform.z.w);
    }
    CloseGeometryInstancerDiagnosticsStream(stream);
  }

  // Must happen after material ID update, so that attribute decisions can be made
  // based on it (e.g. check whether an attribute is actually needed)
  bool rebuild = false;
  Populate(sceneDelegate, renderParam, *dirtyBits, rebuild);

  _geom->set_use_motion_blur(_useMotionBlur && _geom->get_motion_steps() > 1);

  if (_geom->is_modified() || rebuild) {
    _geom->tag_update(lock.scene, rebuild);
  }

  for (Object *instance : _instances) {
    instance->tag_update(lock.scene);
  }

  *dirtyBits = HdChangeTracker::Clean;
}

template<typename Base, typename CyclesBase>
void HdCyclesGeometry<Base, CyclesBase>::Finalize(HdRenderParam *renderParam)
{
  if (!_geom && _instances.empty()) {
    return;
  }

  const SceneLock lock(renderParam);
  const bool keep_nodes = static_cast<const HdCyclesSession *>(renderParam)->keep_nodes;

  if (!keep_nodes) {
    lock.scene->delete_node(_geom);
  }
  _geom = nullptr;

  if (!keep_nodes) {
    lock.scene->delete_nodes(set<Object *>(_instances.begin(), _instances.end()));
  }
  _instances.clear();
  _instances.shrink_to_fit();
}

template<typename Base, typename CyclesBase>
void HdCyclesGeometry<Base, CyclesBase>::Initialize(HdRenderParam *renderParam)
{
  if (_geom) {
    return;
  }

  const SceneLock lock(renderParam);

  // Create geometry
  _geom = lock.scene->create_node<CyclesBase>();
  _geom->name = Base::GetId().GetString();

  // Create default instance
  _instances.push_back(lock.scene->create_node<Object>());
  InitializeInstance(0);

  // Render Settings can arrive after delegate construction. Once an rprim owns
  // Cycles scene pointers, replacing the session would leave those pointers
  // dangling even if the geometry has not completed its first Sync yet.
  static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();
}

template<typename Base, typename CyclesBase>
void HdCyclesGeometry<Base, CyclesBase>::InitializeInstance(int index)
{
  Object *instance = _instances[index];
  instance->name = _geom->name;
  instance->set_asset_name(ustring(_cryptomatteAssetName));
  instance->set_geometry(_geom);

  instance->attributes.emplace_back(HdAovTokens->instanceId.GetString(),
                                    _instances.size() == 1 ? -1.0f : static_cast<float>(index));

  instance->set_color(make_float3(0.8f, 0.8f, 0.8f));
  instance->set_random_id(hash_uint2(hash_string(_geom->name.c_str()), index));
}

template<typename Base, typename CyclesBase>
HdInterpolation HdCyclesGeometry<Base, CyclesBase>::GetPrimvarInterpolation(
    HdSceneDelegate *sceneDelegate, const TfToken &name) const
{
  for (int i = 0; i < HdInterpolationCount; ++i) {
    for (const HdPrimvarDescriptor &desc :
         Base::GetPrimvarDescriptors(sceneDelegate, static_cast<HdInterpolation>(i)))
    {
      if (desc.name == name) {
        return static_cast<HdInterpolation>(i);
      }
    }
  }

  return HdInterpolationCount;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
