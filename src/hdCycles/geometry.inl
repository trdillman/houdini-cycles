/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "geometry.h"
#include "instancer.h"
#include "material.h"
#include "light_graph_support.h"
#include "session.h"
#include "lpe_tags.h"
#include "scene/film.h"
#include "scene/geometry.h"
#include "scene/object.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "util/hash.h"

#include <pxr/base/tf/getenv.h>
#include <pxr/imaging/hd/basisCurves.h>
#include <pxr/imaging/hd/mesh.h>
#include <pxr/imaging/hd/lightSchema.h>
#include <pxr/imaging/hd/points.h>
#include <pxr/imaging/hd/sceneDelegate.h>
#include <pxr/imaging/hd/timeSampleArray.h>

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <type_traits>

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
const TfToken kCyclesPrototypeKeyPrimvar("cycles:prototype_key");
const TfToken kCyclesPrimvarPrototypeKeyPrimvar("primvars:cycles:prototype_key");

bool GpuSharedProtoDiagnosticsEnabled()
{
  const std::string value = TfGetenv("HDCYCLES_GPU_DIAGNOSTICS");
  return !value.empty() && value[0] != '0';
}

void LogSharedPrototypeReused(const std::string &key,
                              const SdfPath &primId,
                              const SdfPath &instancerId,
                              const size_t sharedCount)
{
  if (!GpuSharedProtoDiagnosticsEnabled()) {
    return;
  }

  char message[2048];
  std::snprintf(message,
                sizeof(message),
                "HDCYCLES_INSTANCER_DIAG event=shared_prototype_reused key=%s prim=%s "
                "instancer=%s shared_count=%zu\n",
                key.c_str(),
                primId.GetText(),
                instancerId.GetText(),
                sharedCount);

  std::fputs(message, stderr);
  std::fflush(stderr);

  const std::string path = TfGetenv("HDCYCLES_GPU_DIAGNOSTICS_FILE");
  if (!path.empty()) {
    if (FILE *file = std::fopen(path.c_str(), "a")) {
      std::fputs(message, file);
      std::fflush(file);
      std::fclose(file);
    }
  }
}

void MixHash(uint64_t &h, const uint64_t v)
{
  h ^= v;
  h *= 1099511628211ULL;
}

uint64_t HashPoints(HdSceneDelegate *sceneDelegate, const SdfPath &id, bool &hasPoints)
{
  hasPoints = false;
  const VtValue pointsVal = sceneDelegate->Get(id, HdTokens->points);
  if (!pointsVal.IsHolding<VtVec3fArray>()) {
    return 0;
  }
  const VtVec3fArray &pts = pointsVal.UncheckedGet<VtVec3fArray>();
  hasPoints = !pts.empty();
  uint64_t h = 14695981039346656037ULL;
  MixHash(h, static_cast<uint64_t>(pts.size()));
  for (const GfVec3f &p : pts) {
    uint32_t x = 0;
    uint32_t y = 0;
    uint32_t z = 0;
    std::memcpy(&x, &p[0], sizeof(uint32_t));
    std::memcpy(&y, &p[1], sizeof(uint32_t));
    std::memcpy(&z, &p[2], sizeof(uint32_t));
    MixHash(h, x);
    MixHash(h, y);
    MixHash(h, z);
  }
  return h;
}

std::string ReadExplicitPrototypeKey(HdSceneDelegate *sceneDelegate, const SdfPath &id)
{
  auto extract = [](const VtValue &val) -> std::string {
    if (val.IsHolding<TfToken>()) {
      return val.UncheckedGet<TfToken>().GetString();
    }
    if (val.IsHolding<std::string>()) {
      return val.UncheckedGet<std::string>();
    }
    return std::string();
  };

  std::string key = extract(sceneDelegate->Get(id, kCyclesPrototypeKeyPrimvar));
  if (key.empty()) {
    key = extract(sceneDelegate->Get(id, kCyclesPrimvarPrototypeKeyPrimvar));
  }
  return key;
}

std::string ExtractCanonicalPrototypePath(const SdfPath &id, const SdfPath &instancerId)
{
  std::string idStr = id.GetString();
  const size_t forInstPos = idStr.rfind("/ForInstancer");
  if (forInstPos != std::string::npos) {
    idStr.resize(forInstPos);
  }
  const std::string marker = "/Prototypes/";
  const size_t markerPos = idStr.find(marker);
  if (markerPos != std::string::npos) {
    return idStr.substr(markerPos);
  }

  const std::string instStr = instancerId.GetString();
  if (!instStr.empty() && idStr.rfind(instStr + "/", 0) == 0) {
    return idStr.substr(instStr.size());
  }

  return std::string();
}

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
std::string HdCyclesGeometry<Base, CyclesBase>::ComputeSharedPrototypeKey(
    HdSceneDelegate *sceneDelegate,
    const SdfPath &id,
    const SdfPath &instancerId,
    const SdfPath &materialId,
    const Shader *shader) const
{
  if (instancerId.IsEmpty()) {
    return std::string();
  }
  // Light state changes independently of topology and bound materials. Keep
  // geometry-light emission graphs private to each authored prototype.
  if (HdLightSchema::GetFromParent(GetLightPrim(sceneDelegate, id).dataSource)) {
    return {};
  }

  const std::string explicitKey = ReadExplicitPrototypeKey(sceneDelegate, id);
  std::string baseKey;
  if (!explicitKey.empty()) {
    baseKey = "explicit:" + explicitKey;
  }
  else {
    const std::string canonicalPath = ExtractCanonicalPrototypePath(id, instancerId);
    if (canonicalPath.empty()) {
      return std::string();
    }
    baseKey = "path:" + canonicalPath;
  }

  uint64_t sig = 14695981039346656037ULL;
  // A prototype path is only a hint. Sharing must also preserve authored attributes.
  for (int i = 0; i < HdInterpolationCount; ++i) {
    const auto interpolation = static_cast<HdInterpolation>(i);
    if (!sceneDelegate->GetExtComputationPrimvarDescriptors(id, interpolation).empty()) {
      return {};
    }
    for (const auto &desc : sceneDelegate->GetPrimvarDescriptors(id, interpolation)) {
      if (desc.name == HdTokens->points) {
        continue;
      }
      const VtValue value = sceneDelegate->Get(id, desc.name);
      if (!value.CanHash()) {
        return {};
      }
      MixHash(sig, i);
      MixHash(sig, desc.name.Hash());
      MixHash(sig, desc.role.Hash());
      MixHash(sig, value.GetHash());
    }
  }
  bool hasPoints = false;
  if constexpr (std::is_same_v<Base, HdMesh>) {
    const HdMeshTopology topo = sceneDelegate->GetMeshTopology(id);
    MixHash(sig, static_cast<uint64_t>(topo.ComputeHash()));
    if (!topo.GetGeomSubsets().empty()) {
      return {};
    }
    const auto style = sceneDelegate->GetDisplayStyle(id);
    MixHash(sig, style.refineLevel);
    MixHash(sig, style.flatShadingEnabled);
    MixHash(sig, sceneDelegate->GetSubdivTags(id).ComputeHash());
    MixHash(sig, static_cast<uint64_t>(topo.GetScheme().Hash()));
    MixHash(sig, static_cast<uint64_t>(topo.GetOrientation().Hash()));
    MixHash(sig, HashPoints(sceneDelegate, id, hasPoints));
    baseKey += "|type=mesh";
  }
  else if constexpr (std::is_same_v<Base, HdBasisCurves>) {
    const HdBasisCurvesTopology topo = sceneDelegate->GetBasisCurvesTopology(id);
    MixHash(sig, static_cast<uint64_t>(topo.ComputeHash()));
    MixHash(sig, static_cast<uint64_t>(topo.GetCurveType().Hash()));
    MixHash(sig, static_cast<uint64_t>(topo.GetCurveBasis().Hash()));
    MixHash(sig, static_cast<uint64_t>(topo.GetCurveWrap().Hash()));
    MixHash(sig, HashPoints(sceneDelegate, id, hasPoints));
    baseKey += "|type=curves";
  }
  else if constexpr (std::is_same_v<Base, HdPoints>) {
    const uint64_t ptsHash = HashPoints(sceneDelegate, id, hasPoints);
    if (!hasPoints && explicitKey.empty()) {
      return std::string();
    }
    MixHash(sig, ptsHash);
    baseKey += "|type=points";
  }
  else {
    // Volumes and other prims may reference external files; require explicit opt-in key.
    if (explicitKey.empty()) {
      return std::string();
    }
    baseKey += "|type=other";
  }

  char sigBuf[32];
  std::snprintf(sigBuf, sizeof(sigBuf), "%016llx", static_cast<unsigned long long>(sig));
  const uintptr_t shaderAddr = reinterpret_cast<uintptr_t>(shader);
  char shaderBuf[32];
  std::snprintf(shaderBuf, sizeof(shaderBuf), "%llx", static_cast<unsigned long long>(shaderAddr));

  return baseKey + "|mat=" + materialId.GetString() + "|shader=" + shaderBuf + "|topo=" + sigBuf;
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

#if PXR_VERSION >= 2102
  Base::_UpdateInstancer(sceneDelegate, dirtyBits);
  HdInstancer::_SyncInstancerAndParents(sceneDelegate->GetRenderIndex(), Base::GetInstancerId());
#endif
  Base::_UpdateVisibility(sceneDelegate, dirtyBits);

  const SceneLock lock(renderParam);
  const bool keep_nodes = static_cast<const HdCyclesSession *>(renderParam)->keep_nodes;
  const SdfPath &id = Base::GetId();
  const bool materialDirty = (*dirtyBits & HdChangeTracker::DirtyMaterialId) != 0;

  array<Node *> usedShaders(1);
  Shader *resolvedShader = lock.scene->default_surface;
  if (materialDirty) {
#if HD_API_VERSION >= 37 && PXR_VERSION >= 2105
    Base::SetMaterialId(sceneDelegate->GetMaterialId(id));
#else
    Base::_SetMaterialId(sceneDelegate->GetRenderIndex().GetChangeTracker(),
                         sceneDelegate->GetMaterialId(id));
#endif

    const auto *const material = static_cast<const HdCyclesMaterial *>(
        sceneDelegate->GetRenderIndex().GetSprim(HdPrimTypeTokens->material,
                                                 Base::GetMaterialId()));

    if (material && material->GetCyclesShader()) {
      usedShaders[0] = material->GetCyclesShader();
    }
    else {
      usedShaders[0] = lock.scene->default_surface;
    }
    resolvedShader = static_cast<Shader *>(usedShaders[0]);
  }
  else {
    const auto *const material = static_cast<const HdCyclesMaterial *>(
        sceneDelegate->GetRenderIndex().GetSprim(HdPrimTypeTokens->material,
                                                 Base::GetMaterialId()));
    if (material && material->GetCyclesShader()) {
      resolvedShader = material->GetCyclesShader();
    }
    usedShaders[0] = resolvedShader;
  }

  bool forcePopulate = false;
  const bool instanced = !Base::GetInstancerId().IsEmpty();
  const bool keyAffectingDirty = !_geom || materialDirty ||
                                 (*dirtyBits & (HdChangeTracker::DirtyTopology |
                                                HdChangeTracker::DirtyPoints |
                                                HdChangeTracker::DirtyWidths |
                                                HdChangeTracker::DirtyNormals |
                                                HdChangeTracker::DirtyDisplayStyle |
                                                HdChangeTracker::DirtySubdivTags |
                                                HdChangeTracker::DirtyPrimvar)) != 0;

  auto initNewGeomLocked = [&]() {
    if (_geom) {
      return;
    }
    _geom = lock.scene->create_node<CyclesBase>();
    _geom->name = id.GetString();
    if (_instances.empty()) {
      _instances.push_back(lock.scene->create_node<Object>());
      InitializeInstance(0);
    }
    else {
      for (Object *instance : _instances) {
        instance->set_geometry(_geom);
      }
    }
    static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();
  };

  if (instanced && keyAffectingDirty) {
    const std::string candidateKey = ComputeSharedPrototypeKey(
        sceneDelegate, id, Base::GetInstancerId(), Base::GetMaterialId(), resolvedShader);

    if (!_geom) {
      if (!candidateKey.empty()) {
        if (Geometry *existing = HdCyclesInstancer::AcquireSharedPrototype(lock.scene,
                                                                           candidateKey))
        {
          _geom = static_cast<CyclesBase *>(existing);
          _sharedPrototypeKey = candidateKey;
          _sharedPrototypeScene = lock.scene;
          _isSharedPrototype = true;
          _isSharedPrototypeReused = true;

          _instances.push_back(lock.scene->create_node<Object>());
          InitializeInstance(0);
          static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();

          LogSharedPrototypeReused(_sharedPrototypeKey,
                                   id,
                                   Base::GetInstancerId(),
                                   HdCyclesInstancer::GetSharedPrototypeCount(lock.scene));
        }
        else {
          initNewGeomLocked();
          HdCyclesInstancer::RegisterSharedPrototype(lock.scene, candidateKey, _geom);
          _sharedPrototypeKey = candidateKey;
          _sharedPrototypeScene = lock.scene;
          _isSharedPrototype = true;
          _isSharedPrototypeReused = false;
        }
      }
      else {
        initNewGeomLocked();
      }
    }
    else if (_isSharedPrototype && candidateKey != _sharedPrototypeKey) {
      // Material, topology, or explicit prototype key diverged on this prototype.
      const bool lastRef = HdCyclesInstancer::ReleaseSharedPrototype(
          _sharedPrototypeScene ? _sharedPrototypeScene : lock.scene,
          _sharedPrototypeKey,
          _geom);
      if (lastRef && !keep_nodes) {
        lock.scene->delete_node(_geom);
      }
      _geom = nullptr;
      _sharedPrototypeKey.clear();
      _sharedPrototypeScene = nullptr;
      _isSharedPrototype = false;
      _isSharedPrototypeReused = false;

      if (!candidateKey.empty()) {
        if (Geometry *existing = HdCyclesInstancer::AcquireSharedPrototype(lock.scene,
                                                                           candidateKey))
        {
          _geom = static_cast<CyclesBase *>(existing);
          _sharedPrototypeKey = candidateKey;
          _sharedPrototypeScene = lock.scene;
          _isSharedPrototype = true;
          _isSharedPrototypeReused = true;

          LogSharedPrototypeReused(_sharedPrototypeKey,
                                   id,
                                   Base::GetInstancerId(),
                                   HdCyclesInstancer::GetSharedPrototypeCount(lock.scene));
        }
        else {
          _geom = lock.scene->create_node<CyclesBase>();
          _geom->name = id.GetString();
          HdCyclesInstancer::RegisterSharedPrototype(lock.scene, candidateKey, _geom);
          _sharedPrototypeKey = candidateKey;
          _sharedPrototypeScene = lock.scene;
          _isSharedPrototype = true;
          _isSharedPrototypeReused = false;
          forcePopulate = true;
        }
      }
      else {
        _geom = lock.scene->create_node<CyclesBase>();
        _geom->name = id.GetString();
        forcePopulate = true;
      }

      if (_instances.empty()) {
        _instances.push_back(lock.scene->create_node<Object>());
        InitializeInstance(0);
      }
      else {
        for (Object *instance : _instances) {
          instance->set_geometry(_geom);
        }
      }
      static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();
    }
  }
  else if (!_geom) {
    _geom = lock.scene->create_node<CyclesBase>();
    _geom->name = id.GetString();
    if (_instances.empty()) {
      _instances.push_back(lock.scene->create_node<Object>());
      InitializeInstance(0);
    }
    else {
      for (Object *instance : _instances) {
        instance->set_geometry(_geom);
      }
    }
    static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();
  }

  if (!_isSharedPrototypeReused) {
    static_cast<HdCyclesSession *>(renderParam)->materialOverride.RestoreGeometryShaders(
        lock.scene, _geom);
  }
  if (materialDirty || forcePopulate) {
    for (size_t shaderIndex = 0; shaderIndex < usedShaders.size(); ++shaderIndex) {
      Shader *shader = static_cast<Shader *>(usedShaders[shaderIndex]);
      shader->tag_used(lock.scene);

      if (GeometryDisplacementDiagnosticsEnabled()) {
        const bool trueDisplacementEligible = shader->has_displacement &&
                                              shader->get_displacement_method() != DISPLACE_BUMP;
        std::fprintf(stderr,
                     "HDCYCLES_DISPLACEMENT_DIAGNOSTICS prim=%s material=%s geometry_shader_state index=%zu shader=%s has_displacement=%s displacement_method=%s true_displacement_eligible=%s\n",
                     id.GetText(),
                     Base::GetMaterialId().GetText(),
                     shaderIndex,
                     shader->name.c_str(),
                     shader->has_displacement ? "true" : "false",
                     GeometryDisplacementMethodName(shader->get_displacement_method()),
                     trueDisplacementEligible ? "true" : "false");
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS prim=%s material=%s geometry_shader_state index=%zu shader=%s has_displacement=%s displacement_method=%s true_displacement_eligible=%s",
                  id.GetText(),
                  Base::GetMaterialId().GetText(),
                  shaderIndex,
                  shader->name.c_str(),
                  shader->has_displacement ? "true" : "false",
                  GeometryDisplacementMethodName(shader->get_displacement_method()),
                  trueDisplacementEligible ? "true" : "false");
      }
    }

    if (!_isSharedPrototypeReused) {
      _geom->set_used_shaders(usedShaders);
    }
  }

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

    if (instanceColors.empty()) {
      const auto color = sceneDelegate->Get(id, HdTokens->displayColor);
      if (color.IsHolding<VtVec3fArray>() && color.GetArraySize() == 1) {
        instanceColors = VtVec3fArray(transforms.size(), color.UncheckedGet<VtVec3fArray>()[0]);
      }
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
  const VtValue lpeTags = GeometryLpeTagValue(sceneDelegate, id);
  for (size_t i = 0; i < _instances.size(); ++i) {
    _instances[i]->set_lightgroup(ustring(LpeTagString(lpeTags, i)));
  }
  const auto traceNames = [&](const char *name) {
    VtValue value = sceneDelegate->Get(id, TfToken(name));
    if (value.IsEmpty()) {
      value = sceneDelegate->Get(id, TfToken(std::string("primvars:") + name));
    }
    return value;
  };
  const unsigned int sssTraceSet = KarmaTraceSetBits(traceNames("karma:object:sss_traceset"));
  const unsigned int traceSets = sssTraceSet |
      KarmaTraceSetBits(traceNames("karma:object:custom_tracesets")) |
      KarmaTraceSetBits(traceNames("karma:object:tracesets"));
  for (Object *instance : _instances) {
    instance->set_pass_id(_objectPassId > 0 ? _objectPassId : Base::GetPrimId() + 1);
    instance->set_receiver_light_set(_receiverLightSet);
    instance->set_blocker_shadow_set(_blockerShadowSet);
    instance->set_light_set_membership(_lightSetMembership);
    instance->set_shadow_set_membership(_shadowSetMembership);
    // The shader and object share the same trace-name allocator. Always clear
    // removed names, including the SSS set's implicit object membership.
    instance->set_trace_set_membership(traceSets);
    instance->set_sss_trace_set(sssTraceSet);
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
    const bool hideOnMaterialOverride = readBoolAttr(
        "cycles:object:hide_on_material_override", "cycles_hide_on_material_override", false);
    const bool isGeometryLight = readBoolAttr("cycles:object:is_geometry_light", "cycles_is_geometry_light", false);
    VtValue priorityValue = sceneDelegate->Get(id, TfToken("cycles:object:dielectric_priority"));
    if (priorityValue.IsEmpty()) {
      priorityValue = sceneDelegate->Get(id, TfToken("cycles_dielectric_priority"));
    }
    if (priorityValue.IsEmpty()) {
      priorityValue = sceneDelegate->Get(id, TfToken("primvars:cycles:object:dielectric_priority"));
    }
    const int dielectricPriority = priorityValue.IsHolding<int>() ?
                                       priorityValue.UncheckedGet<int>() : -1;
    auto readRayVisibility = [&](const char *ray, const char *legacyRay) -> bool {
      const std::string canonical = std::string("cycles:object:visibility:") + ray;
      const std::string shortName = std::string("cycles_vis_") + ray;
      const std::string legacy = std::string("cycles:object:visible_") + legacyRay;
      return readBoolAttr(canonical.c_str(), shortName.c_str(),
                          readBoolAttr(legacy.c_str(), legacy.c_str(), true));
    };
    const bool visCamera = readRayVisibility("camera", "camera");
    const bool visDiffuse = readRayVisibility("diffuse", "diffuse");
    const bool visGlossy = readRayVisibility("glossy", "glossy");
    const bool visTransmission = readRayVisibility("transmission", "transmission");
    const bool visShadow = readRayVisibility("shadow", "shadow");
    const bool visVolumeScatter = readRayVisibility("volume_scatter", "volume_scatter");
    const bool visRaycast = readRayVisibility("raycast", "raycast");

    // Cycles 5.3 keeps path classification separate from ray visibility.
    // Include the Raycast node class too, so camera panes can opt out of it.
    uint32_t visMask = PATH_RAY_VISIBILITY_OBJECT_ALL;
    if (!visCamera) {
      visMask &= ~PATH_RAY_VISIBILITY_CAMERA;
    }
    if (!visDiffuse) {
      visMask &= ~PATH_RAY_VISIBILITY_DIFFUSE;
    }
    if (!visGlossy) {
      visMask &= ~PATH_RAY_VISIBILITY_GLOSSY;
    }
    if (!visTransmission) {
      visMask &= ~PATH_RAY_VISIBILITY_TRANSMIT;
    }
    if (!visShadow) {
      visMask &= ~PATH_RAY_VISIBILITY_SHADOW;
    }
    if (!visVolumeScatter) {
      visMask &= ~PATH_RAY_VISIBILITY_VOLUME_SCATTER;
    }
    if (!visRaycast) {
      visMask &= ~PATH_RAY_VISIBILITY_RAYCAST;
    }

    for (Object *instance : _instances) {
      instance->set_is_shadow_catcher(isShadowCatcher);
      instance->set_use_holdout(isHoldout);
      instance->set_is_geometry_light(isGeometryLight);
      instance->set_dielectric_priority(dielectricPriority);
      instance->set_visibility(Base::IsVisible() && _instanceCount > 0 ? visMask : 0);
      static_cast<HdCyclesSession *>(renderParam)->materialOverride.SetObjectVisibility(
          lock.scene, instance, instance->get_visibility(), hideOnMaterialOverride);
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
  if (!_isSharedPrototypeReused) {
    const HdDirtyBits populateDirtyBits =
        forcePopulate ? (*dirtyBits | HdChangeTracker::AllDirty) : *dirtyBits;
    Populate(sceneDelegate, renderParam, populateDirtyBits, rebuild);
    // Mesh Populate adds face-subset material slots. Capture after that step,
    // with the source bindings restored before any topology or material edit.
    static_cast<HdCyclesSession *>(renderParam)->materialOverride.SetGeometryShaders(
        lock.scene, _geom, _geom->get_used_shaders());

    _geom->set_use_motion_blur(_useMotionBlur && _geom->get_motion_steps() > 1);

    if (_geom->is_modified() || rebuild) {
      _geom->tag_update(lock.scene, rebuild);
    }
  }

  _geometryLight.Sync(static_cast<HdCyclesSession *>(renderParam), lock.scene,
      sceneDelegate, id, GetLightPrim(sceneDelegate, id).dataSource, _geom, _instances);

  const auto objectCategories = sceneDelegate->GetCategories(id);
  const auto instanceCategories = ComputeLightInstanceCategories(
      sceneDelegate, Base::GetInstancerId(), id);
  for (size_t i = 0; i < _instances.size(); ++i) {
    Object *instance = _instances[i];
    VtArray<TfToken> categories = objectCategories;
    if (i < instanceCategories.size()) {
      for (const TfToken &category : instanceCategories[i]) categories.push_back(category);
    }
    static_cast<HdCyclesSession *>(renderParam)->lightLinks.SetObjectCategories(
        lock.scene, instance, categories, _receiverLightSet, _blockerShadowSet,
        _lightSetMembership, _shadowSetMembership);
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
  _geometryLight.Finalize(static_cast<HdCyclesSession *>(renderParam), lock.scene, Base::GetId());

  if (_geom) {
    bool shouldDeleteGeom = !keep_nodes;
    if (_isSharedPrototype) {
      const bool lastRef = HdCyclesInstancer::ReleaseSharedPrototype(
          _sharedPrototypeScene ? _sharedPrototypeScene : lock.scene,
          _sharedPrototypeKey,
          _geom);
      shouldDeleteGeom = shouldDeleteGeom && lastRef;
    }
    if (shouldDeleteGeom) {
      lock.scene->delete_node(_geom);
    }
  }
  _geom = nullptr;
  _sharedPrototypeKey.clear();
  _sharedPrototypeScene = nullptr;
  _isSharedPrototype = false;
  _isSharedPrototypeReused = false;

  if (!keep_nodes && !_instances.empty()) {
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
  instance->name = Base::GetId().GetString();
  instance->set_asset_name(ustring(_cryptomatteAssetName));
  instance->set_geometry(_geom);

  instance->attributes.emplace_back(HdAovTokens->instanceId.GetString(),
                                    _instances.size() == 1 ? -1.0f : static_cast<float>(index));

  instance->set_color(make_float3(0.8f, 0.8f, 0.8f));
  instance->set_random_id(hash_uint2(hash_string(instance->name.c_str()), index));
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
