/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "light.h"
#include "instancer.h"
#include "light_controls.h"
#include "light_color_space.h"
#include "light_graph_support.h"
#include "material.h"
#include "dome_texture.h"
#include "session.h"
#include "scene_sync_recovery.h"
#include "lpe_tags.h"
#include "session/session.h"
#include "kernel/types.h"
#include "kernel/svm/math_util.h"
#include "scene/light.h"
#include "scene/mesh.h"
#include "scene/object.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "util/hash.h"
#include "util/transform.h"

#include <pxr/imaging/hd/sceneDelegate.h>
#include <pxr/imaging/hd/lightSchema.h>
#include <pxr/usd/sdf/assetPath.h>

#include <algorithm>
#include <cstdint>
#include <exception>

HDCYCLES_NAMESPACE_OPEN_SCOPE

extern Transform convert_transform(const GfMatrix4d &matrix);

// clang-format off
TF_DEFINE_PRIVATE_TOKENS(_tokens,
    (visibleInPrimaryRay)
);
// clang-format on

/* Texture-lookup space to world space for a dome light's latitude-longitude image.
 * USD domes are Y-up with +Z at the image centre and +X a quarter turn to its left, while
 * Cycles' equirectangular lookup is Z-up with +X at the image centre. DomeLight_1 adds a
 * pole-axis offset, which Hydra supplies separately from the light's transform. */
static Transform DomeTextureTransform(HdSceneDelegate *sceneDelegate,
                                      const SdfPath &id,
                                      Transform lightTfm)
{
  transform_set_column(&lightTfm, 3, zero_float3());  // Remove translation

  const VtValue offset = sceneDelegate->GetLightParamValue(id, HdLightTokens->domeOffset);
  if (offset.IsHolding<GfMatrix4d>()) {
    lightTfm = lightTfm * convert_transform(offset.UncheckedGet<GfMatrix4d>());
  }

  return lightTfm * make_transform(0.0f, 1.0f, 0.0f, 0.0f,
                                   0.0f, 0.0f, 1.0f, 0.0f,
                                   1.0f, 0.0f, 0.0f, 0.0f);
}

static VtValue GetLightInputValue(HdSceneDelegate *sceneDelegate,
                                  const SdfPath &id,
                                  const TfToken &hydraName,
                                  const TfToken &usdInputName)
{
  VtValue value = sceneDelegate->GetLightParamValue(id, hydraName);
  if (value.IsEmpty()) {
    value = sceneDelegate->GetLightParamValue(id, usdInputName);
  }
  return value;
}

static bool TryReadUint64Value(const VtValue &value, uint64_t &out)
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

static bool TryReadIntValue(const VtValue &value, int &out)
{
  if (value.IsHolding<int>()) {
    out = value.UncheckedGet<int>();
    return true;
  }
  if (value.IsHolding<uint32_t>()) {
    out = static_cast<int>(value.UncheckedGet<uint32_t>());
    return true;
  }
  if (value.IsHolding<int64_t>()) {
    out = static_cast<int>(value.UncheckedGet<int64_t>());
    return true;
  }
  if (value.IsHolding<uint64_t>()) {
    out = static_cast<int>(value.UncheckedGet<uint64_t>());
    return true;
  }
  return false;
}

static uint64_t ReadLightLinkSetMask(HdSceneDelegate *sceneDelegate,
                                     const SdfPath &id,
                                     const char *maskAttr,
                                     const char *maskInputAttr,
                                     const char *legacyMaskAttr,
                                     const char *legacyMaskInputAttr,
                                     const char *setAttr,
                                     const char *setInputAttr,
                                     const char *legacySetAttr,
                                     const char *legacySetInputAttr)
{
  VtValue value = GetLightInputValue(sceneDelegate, id, TfToken(maskAttr), TfToken(maskInputAttr));
  if (value.IsEmpty()) {
    value = GetLightInputValue(
        sceneDelegate, id, TfToken(legacyMaskAttr), TfToken(legacyMaskInputAttr));
  }
  uint64_t mask = 0;
  if (TryReadUint64Value(value, mask)) {
    return mask;
  }

  value = GetLightInputValue(sceneDelegate, id, TfToken(setAttr), TfToken(setInputAttr));
  if (value.IsEmpty()) {
    value = GetLightInputValue(
        sceneDelegate, id, TfToken(legacySetAttr), TfToken(legacySetInputAttr));
  }
  int setIndex = 0;
  if (TryReadIntValue(value, setIndex)) {
    setIndex = std::clamp(setIndex, 0, 63);
    return setIndex == 0 ? LIGHT_LINK_MASK_ALL : (uint64_t(1) << setIndex);
  }

  return LIGHT_LINK_MASK_ALL;
}

static float3 ReadLightFloat3(const VtValue &value, const float3 fallback)
{
  if (value.IsHolding<GfVec3f>()) {
    const GfVec3f v = value.UncheckedGet<GfVec3f>();
    return make_float3(v[0], v[1], v[2]);
  }
  if (value.IsHolding<GfVec3d>()) {
    const GfVec3d v = value.UncheckedGet<GfVec3d>();
    return make_float3(static_cast<float>(v[0]), static_cast<float>(v[1]), static_cast<float>(v[2]));
  }
  return fallback;
}

static float ReadLightFloat(const VtValue &value, const float fallback)
{
  if (value.IsHolding<float>()) {
    return value.UncheckedGet<float>();
  }
  if (value.IsHolding<double>()) {
    return static_cast<float>(value.UncheckedGet<double>());
  }
  if (value.IsHolding<int>()) {
    return static_cast<float>(value.UncheckedGet<int>());
  }
  return fallback;
}

static VtValue LookdevValue(HdSceneDelegate *delegate, const SdfPath &id, const char *name)
{
  return GetLightInputValue(delegate, id, TfToken(name), TfToken(std::string("inputs:") + name));
}

static float LookdevFloat(HdSceneDelegate *delegate, const SdfPath &id,
                         const char *name, const float fallback)
{
  return ReadLightFloat(LookdevValue(delegate, id, name), fallback);
}

static std::string LookdevString(HdSceneDelegate *delegate, const SdfPath &id, const char *name)
{
  const VtValue value = LookdevValue(delegate, id, name);
  if (value.IsHolding<std::string>()) {
    return value.UncheckedGet<std::string>();
  }
  return value.IsHolding<TfToken>() ? value.UncheckedGet<TfToken>().GetString() : std::string();
}

/* Geometry positions retain the USD axes in this delegate. SkyTextureNode expects
 * Z-up directions, while a USD stage may be Y-up. This is a lookup-to-world
 * transform: its inverse maps stage directions into the native sky frame. */
static Transform SkyTextureTransform(const Transform &lightTfm, const bool zUp)
{
  Transform rotation = lightTfm;
  transform_set_column(&rotation, 3, zero_float3());
  return zUp ? rotation : rotation * make_transform(1, 0, 0, 0,
                                                    0, 0, 1, 0,
                                                    0, -1, 0, 0);
}

static void PopulateLookdevVolume(ShaderGraph *graph, HdSceneDelegate *delegate,
                                 const SdfPath &id, const bool zUp)
{
  const VtValue enabled = LookdevValue(delegate, id, "cycles:fog:enabled");
  const bool heightFog = enabled.IsHolding<bool>() && enabled.UncheckedGet<bool>();
  const float unit = std::max(1.0e-6f,
      LookdevFloat(delegate, id, "cycles:lookdev:meters_per_unit", 1.0f));
  const float density = std::max(0.0f, LookdevFloat(delegate, id,
      heightFog ? "cycles:fog:density" : "cycles:world:volume_density", 0.0f)) / unit;
  if (density == 0.0f) {
    return;
  }
  ScatterVolumeNode *scatter = graph->create_node<ScatterVolumeNode>();
  scatter->set_density(density);
  scatter->set_color(heightFog ? ReadLightFloat3(
      LookdevValue(delegate, id, "cycles:fog:color"), make_float3(0.75f, 0.82f, 0.9f)) :
      one_float3());
  graph->connect(scatter->output("Volume"), graph->output()->input("Volume"));
  if (!heightFog) {
    return;
  }

  // rho(P) = density * exp(-max(P.up - height, 0) * falloff).
  // This is an actual participating medium, with no surface/opaque proxy mesh.
  GeometryNode *geometry = graph->create_node<GeometryNode>();
  SeparateXYZNode *separate = graph->create_node<SeparateXYZNode>();
  graph->connect(geometry->output("Position"), separate->input("Vector"));
  MathNode *height = graph->create_node<MathNode>();
  height->set_math_type(NODE_MATH_SUBTRACT);
  height->set_value2(std::max(0.0f, LookdevFloat(delegate, id, "cycles:fog:height", 20.0f)) * unit);
  graph->connect(separate->output(zUp ? "Z" : "Y"), height->input("Value1"));
  MathNode *above = graph->create_node<MathNode>();
  above->set_math_type(NODE_MATH_MAXIMUM);
  above->set_value2(0.0f);
  graph->connect(height->output("Value"), above->input("Value1"));
  MathNode *falloff = graph->create_node<MathNode>();
  falloff->set_math_type(NODE_MATH_MULTIPLY);
  falloff->set_value2(-std::max(0.0f,
      LookdevFloat(delegate, id, "cycles:fog:falloff", 0.1f)) / unit);
  graph->connect(above->output("Value"), falloff->input("Value1"));
  MathNode *exponential = graph->create_node<MathNode>();
  exponential->set_math_type(NODE_MATH_EXPONENT);
  graph->connect(falloff->output("Value"), exponential->input("Value1"));
  MathNode *scale = graph->create_node<MathNode>();
  scale->set_math_type(NODE_MATH_MULTIPLY);
  scale->set_value2(density);
  graph->connect(exponential->output("Value"), scale->input("Value1"));
  graph->connect(scale->output("Value"), scatter->input("Density"));
}

static SdfPath ParseLightMaterialPath(HdSceneDelegate *sceneDelegate, const SdfPath &id)
{
  VtValue value = GetLightInputValue(sceneDelegate,
                                     id,
                                     TfToken("cycles:light:material"),
                                     TfToken("inputs:cycles:light:material"));
  if (value.IsHolding<SdfPath>()) {
    return value.UncheckedGet<SdfPath>();
  }
  if (value.IsHolding<TfToken>()) {
    const std::string s = value.UncheckedGet<TfToken>().GetString();
    return s.empty() ? SdfPath() : SdfPath(s);
  }
  if (value.IsHolding<std::string>()) {
    const std::string &s = value.UncheckedGet<std::string>();
    return s.empty() ? SdfPath() : SdfPath(s);
  }
  return sceneDelegate->GetMaterialId(id);
}

static void MultiplyIntoColorInput(ShaderGraph *graph,
                                   ShaderNode *outputNode,
                                   ShaderOutput *newColorOutput,
                                   const bool isDomeLight,
                                   const float3 domeStrength,
                                   const bool alreadyHasColorLink)
{
  ShaderInput *const outputNodeInput = outputNode->input("Color");
  if (outputNodeInput == nullptr || newColorOutput == nullptr) {
    return;
  }

  if (alreadyHasColorLink && outputNodeInput->link != nullptr) {
    VectorMathNode *mathNode = graph->create_node<VectorMathNode>();
    mathNode->set_math_type(NODE_VECTOR_MATH_MULTIPLY);

    graph->connect(newColorOutput, mathNode->input("Vector1"));
    graph->connect(outputNodeInput->link, mathNode->input("Vector2"));
    graph->disconnect(outputNodeInput);
    graph->connect(mathNode->output("Vector"), outputNodeInput);
  }
  else if (isDomeLight) {
    VectorMathNode *mathNode = graph->create_node<VectorMathNode>();
    mathNode->set_math_type(NODE_VECTOR_MATH_MULTIPLY);
    mathNode->set_vector2(domeStrength);

    graph->connect(newColorOutput, mathNode->input("Vector1"));
    graph->connect(mathNode->output("Vector"), outputNodeInput);
  }
  else {
    graph->connect(newColorOutput, outputNodeInput);
  }
}

HdCyclesLight::HdCyclesLight(const SdfPath &sprimId, const TfToken &lightType)
    : HdLight(sprimId), _lightType(lightType)
{
}

HdCyclesLight::~HdCyclesLight() = default;

HdDirtyBits HdCyclesLight::GetInitialDirtyBitsMask() const
{
  return DirtyBits::DirtyTransform | DirtyBits::DirtyParams | DirtyBits::DirtyInstancer;
}

void HdCyclesLight::Sync(HdSceneDelegate *sceneDelegate,
                         HdRenderParam *renderParam,
                         HdDirtyBits *dirtyBits)
{
  auto *session = static_cast<HdCyclesSession *>(renderParam);
  if (*dirtyBits != DirtyBits::Clean) {
    session->sceneSyncErrors.Clear(GetId().GetString());
  }
  try {
    SyncImpl(sceneDelegate, renderParam, dirtyBits);
  }
  catch (const std::exception &exception) {
    const SceneLock lock(renderParam);
    const std::string message = "Light " + GetId().GetString() + ": " + exception.what();
    if (_defaultShader) {
      _defaultShader->set_graph(make_unique<ShaderGraph>());
      _defaultShader->tag_update(lock.scene);
    }
    if (_light) {
      _light->set_strength(zero_float3());
      _light->set_is_enabled(false);
      _light->tag_update(lock.scene);
    }
    hdcycles::RecordSceneSyncFailure(session->sceneSyncErrors, GetId().GetString(),
                                    session->session->progress, message);
    std::fprintf(stderr, "HDCYCLES_MATERIAL_REJECTED %s\n", message.c_str());
    std::fflush(stderr);
    TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED %s", message.c_str());
    *dirtyBits = DirtyBits::Clean;
  }
}

void HdCyclesLight::SyncImpl(HdSceneDelegate *sceneDelegate,
                             HdRenderParam *renderParam,
                             HdDirtyBits *dirtyBits)
{
  if (*dirtyBits == DirtyBits::Clean) {
    return;
  }

#if PXR_VERSION >= 2102
  _UpdateInstancer(sceneDelegate, dirtyBits);
  HdInstancer::_SyncInstancerAndParents(sceneDelegate->GetRenderIndex(), GetInstancerId());
#endif
  Initialize(renderParam);

  const SceneLock lock(renderParam);

  VtValue value;
  const auto prim = GetLightPrim(sceneDelegate, GetId());
  _lightContainer = SceneLinearLight(prim.dataSource,
      HdLightSchema::GetFromParent(prim.dataSource).GetContainer());
  _filters.Sync(static_cast<HdCyclesSession *>(renderParam), sceneDelegate, GetId(),
                _lightType, _lightContainer);
  // Filters may have changed independently of the light's authored parameters.
  // Rebuild from source values, never from the previously filtered strength.
  *dirtyBits |= DirtyBits::DirtyParams;
  const SdfPath &id = GetId();
  bool shaderGraphChanged = false;

  if (*dirtyBits & DirtyBits::DirtyTransform) {
#if PXR_VERSION >= 2011
    _lightTransform = sceneDelegate->GetTransform(id);
#else
    _lightTransform = sceneDelegate->GetLightParamValue(id, HdTokens->transform).Get<GfMatrix4d>();
#endif
  }
  // Shader graph authoring uses the prototype frame. Instances receive their
  // composed transforms only after the shared graph is synchronized.
  _object->set_tfm(transform_scale(make_float3(
      static_cast<HdCyclesSession *>(renderParam)->GetStageMetersPerUnit())) *
      convert_transform(_lightTransform));

  if (_tubeMesh) {
    SyncCylinder(sceneDelegate, lock.scene,
                  static_cast<HdCyclesSession *>(renderParam)->GetStageMetersPerUnit());
    static_cast<HdCyclesSession *>(renderParam)->lightLinks.SetLightLinks(
        lock.scene, id.GetString(), _instances,
        GetLightTypedValue<TfToken>(_lightContainer, HdTokens->lightLink),
        GetLightTypedValue<TfToken>(_lightContainer, HdTokens->shadowLink));
    static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();
    *dirtyBits = DirtyBits::Clean;
    return;
  }

  if (*dirtyBits & DirtyBits::DirtyParams) {
    float3 strength = make_float3(1.0f, 1.0f, 1.0f);

    value = sceneDelegate->GetLightParamValue(id, HdLightTokens->color);
    if (!value.IsEmpty()) {
      const auto color = value.Get<GfVec3f>();
      strength = make_float3(color[0], color[1], color[2]);
    }
    if (_lightContainer) {
      const GfVec3f color = GetLightTypedValue<GfVec3f>(
          _lightContainer, HdLightTokens->color, GfVec3f(strength.x, strength.y, strength.z));
      strength = make_float3(color[0], color[1], color[2]);
    }

    value = sceneDelegate->GetLightParamValue(id, HdLightTokens->exposure);
    if (!value.IsEmpty()) {
      strength *= exp2(value.Get<float>());
    }

    value = sceneDelegate->GetLightParamValue(id, HdLightTokens->intensity);
    if (!value.IsEmpty()) {
      strength *= value.Get<float>();
    }

    if (_lightType == HdPrimTypeTokens->domeLight) {
      const VtValue worldColor = LookdevValue(sceneDelegate, id, "cycles:world:background_color");
      if (!worldColor.IsEmpty()) {
        strength = ReadLightFloat3(worldColor, one_float3()) *
                   std::max(0.0f, LookdevFloat(sceneDelegate, id, "cycles:world:strength", 1.0f));
      }
      else if (LookdevString(sceneDelegate, id, "cycles:sky:model") == "nishita") {
        strength = make_float3(std::max(0.0f,
            LookdevFloat(sceneDelegate, id, "cycles:sky:intensity", 1.0f)));
      }
    }

    if (sceneDelegate->GetLightParamValue(id, HdLightTokens->enableColorTemperature)
            .GetWithDefault(false)) {
      const float kelvin = ReadLightFloat(
          sceneDelegate->GetLightParamValue(id, HdLightTokens->colorTemperature), 6500.0f);
      strength *= max(lock.scene->shader_manager->rec709_to_scene_linear(
                          svm_math_blackbody_color_rec709(kelvin)), zero_float3());
    }
    strength = _filters.ApplyColor(strength);

    if (_lightType == HdPrimTypeTokens->distantLight) {
      /* Unclear why, but approximately matches Karma. */
      strength *= 4.0f;
    }
    else if (_lightType != HdPrimTypeTokens->domeLight) {
      /* Convert from intensity to radiant flux. */
      strength *= M_PI_F;
    }

    value = sceneDelegate->GetLightParamValue(id, HdLightTokens->normalize);
    _light->set_normalize(value.IsHolding<bool>() && value.UncheckedGet<bool>());

    // Prefer the authored USD input over an adapter's synthetic legacy default.
    // On DomeLight, UsdImaging injects a synthetic visibleInPrimaryRay=true even
    // when unauthored, which breaks transparent-background alpha compositing.
    value = sceneDelegate->GetLightParamValue(id, TfToken("inputs:visibleInPrimaryRay"));
    if (value.IsEmpty() && _lightType != HdPrimTypeTokens->domeLight) {
      value = sceneDelegate->GetLightParamValue(id, _tokens->visibleInPrimaryRay);
    }
    if (!value.IsEmpty()) {
      if (value.Get<bool>()) {
        _instanceVisibility |= PATH_RAY_VISIBILITY_CAMERA;
      }
      else {
        _instanceVisibility &= ~PATH_RAY_VISIBILITY_CAMERA;
      }
    }

    value = GetLightInputValue(sceneDelegate, id, HdLightTokens->shadowEnable,
                               TfToken("inputs:shadow:enable"));
    if (!value.IsEmpty()) {
      _light->set_cast_shadow(value.Get<bool>());
    }

    if (_lightType == HdPrimTypeTokens->distantLight) {
      value = sceneDelegate->GetLightParamValue(id, HdLightTokens->angle);
      if (!value.IsEmpty()) {
        static_cast<SunLight *>(_light)->set_angle(GfDegreesToRadians(value.Get<float>()));
      }
    }
    else if (_lightType == HdPrimTypeTokens->diskLight) {
      value = sceneDelegate->GetLightParamValue(id, HdLightTokens->radius);
      if (!value.IsEmpty()) {
        AreaLight *area_light = static_cast<AreaLight *>(_light);
        const float size = value.Get<float>() * 2.0f;
        area_light->set_sizeu(size);
        area_light->set_sizev(size);
      }
    }
    else if (_lightType == HdPrimTypeTokens->rectLight) {
      AreaLight *area_light = static_cast<AreaLight *>(_light);
      value = sceneDelegate->GetLightParamValue(id, HdLightTokens->width);
      if (!value.IsEmpty()) {
        area_light->set_sizeu(value.Get<float>());
      }

      value = sceneDelegate->GetLightParamValue(id, HdLightTokens->height);
      if (!value.IsEmpty()) {
        area_light->set_sizev(value.Get<float>());
      }
    }
    else if (_lightType == HdPrimTypeTokens->sphereLight) {
      value = sceneDelegate->GetLightParamValue(id, TfToken("treatAsPoint"));
      SpotLight *spot_light = static_cast<SpotLight *>(_light);
      if (!value.IsEmpty() && value.Get<bool>()) {
        spot_light->set_radius(0.0f);
      }
      else {
        value = sceneDelegate->GetLightParamValue(id, HdLightTokens->radius);
        if (!value.IsEmpty()) {
          spot_light->set_radius(value.Get<float>());
        }
      }

      bool shaping = false;

      value = sceneDelegate->GetLightParamValue(id, HdLightTokens->shapingConeAngle);
      if (!value.IsEmpty()) {
        spot_light->set_angle(GfDegreesToRadians(value.Get<float>()) * 2.0f);
        shaping = true;
      }

      value = sceneDelegate->GetLightParamValue(id, HdLightTokens->shapingConeSoftness);
      if (!value.IsEmpty()) {
        spot_light->set_smooth(value.Get<float>());
        shaping = true;
      }

      _light->set_light_type(shaping ? LIGHT_SPOT : LIGHT_POINT);
    }

    const bool visible = sceneDelegate->GetVisible(id);
    // Disable invisible lights by zeroing the strength
    // So 'LightManager::test_enabled_lights' updates the enabled flag correctly
    if (!visible) {
      strength = zero_float3();
    }

    _light->set_strength(strength);
    _light->set_is_enabled(visible);

    _object->set_lightgroup(ustring(LpeTagString(LightLpeTagValue(sceneDelegate, id))));

    // Spec light controls: spread (radians), is_portal (AreaLight only), max_bounces.
    if (_lightType == HdPrimTypeTokens->rectLight || _lightType == HdPrimTypeTokens->diskLight) {
      AreaLight *area_light = static_cast<AreaLight *>(_light);
      value = GetLightInputValue(sceneDelegate,
                                 id,
                                 TfToken("cycles:light:spread"),
                                 TfToken("inputs:cycles:light:spread"));
      if (!value.IsEmpty()) {
        float spread = M_PI_F;
        if (value.IsHolding<float>()) {
          spread = value.UncheckedGet<float>();
        }
        else if (value.IsHolding<double>()) {
          spread = static_cast<float>(value.UncheckedGet<double>());
        }
        area_light->set_spread(std::clamp(spread, 0.0f, M_PI_F));
      }

      value = GetLightInputValue(sceneDelegate,
                                 id,
                                 TfToken("cycles:light:is_portal"),
                                 TfToken("inputs:cycles:light:is_portal"));
      if (value.IsHolding<bool>()) {
        area_light->set_is_portal(value.UncheckedGet<bool>());
      }
    }

    value = GetLightInputValue(sceneDelegate,
                               id,
                               TfToken("cycles:light:max_bounces"),
                               TfToken("inputs:cycles:light:max_bounces"));
    if (value.IsHolding<int>()) {
      _light->set_max_bounces(std::max(0, value.UncheckedGet<int>()));
    }

    const uint64_t lightSetMask = ReadLightLinkSetMask(sceneDelegate,
                                                       id,
                                                       "cycles:light:light_set_membership",
                                                       "inputs:cycles:light:light_set_membership",
                                                       "cycles:light_set_membership",
                                                       "inputs:cycles:light_set_membership",
                                                       "cycles:light:light_set",
                                                       "inputs:cycles:light:light_set",
                                                       "cycles:light_set",
                                                       "inputs:cycles:light_set");
    _object->set_light_set_membership(lightSetMask);

    const uint64_t shadowSetMask = ReadLightLinkSetMask(
        sceneDelegate,
        id,
        "cycles:light:shadow_set_membership",
        "inputs:cycles:light:shadow_set_membership",
        "cycles:shadow_set_membership",
        "inputs:cycles:shadow_set_membership",
        "cycles:light:shadow_set",
        "inputs:cycles:light:shadow_set",
        "cycles:shadow_set",
        "inputs:cycles:shadow_set");
    _object->set_shadow_set_membership(shadowSetMask);

    // Light material binding: if a USD Material sprim is explicitly referenced via
    // cycles:light:material or HdSceneDelegate::GetMaterialId, bind its Cycles shader directly.
    Shader *externalShader = nullptr;
    const SdfPath materialId = ParseLightMaterialPath(sceneDelegate, id);
    if (!materialId.IsEmpty()) {
      const auto *const material = static_cast<const HdCyclesMaterial *>(
          sceneDelegate->GetRenderIndex().GetSprim(HdPrimTypeTokens->material, materialId));
      if (material && material->GetCyclesShader()) {
        externalShader = material->GetCyclesShader();
      }
    }

    if (_lightType == HdPrimTypeTokens->domeLight) {
      /* Preserve the dome's native image/color/intensity graph even with a bound world. */
      PopulateShaderGraph(sceneDelegate);
    }
    _domeMaterialSource = _lightType == HdPrimTypeTokens->domeLight ? externalShader : nullptr;
    Shader *boundShader = externalShader;
    if (_domeMaterialSource) {
      if (!_domeMaterialShader) _domeMaterialShader = lock.scene->create_node<Shader>();
      bind_dome_material_graph(_domeMaterialShader, _domeMaterialSource,
                               *_defaultShader->graph, lock.scene);
      boundShader = _domeMaterialShader;
    }
    else if (_domeMaterialShader) {
      unbind_dome_material_graph(_domeMaterialShader);
    }
    if (!boundShader) {
      boundShader = _defaultShader;
      if (_lightType != HdPrimTypeTokens->domeLight) PopulateShaderGraph(sceneDelegate);
    }
    if (_light->get_shader() != boundShader) {
      array<Node *> used_shaders;
      used_shaders.push_back_slow(boundShader);
      _light->set_used_shaders(used_shaders);
      boundShader->tag_used(lock.scene);
    }
    shaderGraphChanged = true;
  }
  // Transform-baked dome coordinates must refresh a bound world as well as defaults.
  else if (_object->tfm_is_modified() &&
           (_lightType == HdPrimTypeTokens->domeLight ||
            (_light->get_shader() == _defaultShader &&
             _light->get_shader()->has_surface_spatial_varying)))
  {
    PopulateShaderGraph(sceneDelegate);
    if (_domeMaterialSource) {
      bind_dome_material_graph(_domeMaterialShader, _domeMaterialSource,
                               *_defaultShader->graph, lock.scene);
    }
    shaderGraphChanged = true;
  }

  _instanceVisibility = ApplyUsdLightControls(sceneDelegate, id, _lightType, _light, _object,
      static_cast<HdCyclesSession *>(renderParam)->GetStageMetersPerUnit(),
      _filters.ApplyMultiplier(TfToken("diffuse"), 1),
      _filters.ApplyMultiplier(TfToken("specular"), 1));
  SyncInstances(sceneDelegate, lock.scene,
                static_cast<HdCyclesSession *>(renderParam)->GetStageMetersPerUnit());
  static_cast<HdCyclesSession *>(renderParam)->lightLinks.SetLightLinks(
      lock.scene, id.GetString(), _instances,
      GetLightTypedValue<TfToken>(_lightContainer, HdTokens->lightLink),
      GetLightTypedValue<TfToken>(_lightContainer, HdTokens->shadowLink));
  bool sceneContentChanged = shaderGraphChanged;
  for (Object *instance : _instances) {
    if (instance->is_modified()) {
      instance->tag_update(lock.scene);
      sceneContentChanged = true;
    }
  }

  if (_light->is_modified()) {
    _light->tag_update(lock.scene);
    sceneContentChanged = true;
  }

  if (sceneContentChanged) {
    static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();
  }

  *dirtyBits = DirtyBits::Clean;
}

void HdCyclesLight::SyncInstances(HdSceneDelegate *sceneDelegate, Scene *scene,
                                  float metersPerUnit)
{
  auto *instancer = static_cast<HdCyclesInstancer *>(
      sceneDelegate->GetRenderIndex().GetInstancer(GetInstancerId()));
  VtMatrix4dArray transforms;
  if (instancer) transforms = instancer->ComputeInstanceTransforms(GetId());
  else transforms.push_back(GfMatrix4d(1.0));
  const size_t count = transforms.size();
  const size_t storage = std::max(size_t(1), count);
  while (_instances.size() > storage) {
    scene->delete_node(_instances.back());
    _instances.pop_back();
  }
  while (_instances.size() < storage) {
    Object *instance = scene->create_node<Object>();
    instance->name = GetId().GetString() + "_instance_" + std::to_string(_instances.size());
    _instances.push_back(instance);
  }
  for (size_t i = 0; i < storage; ++i) {
    Object *instance = _instances[i];
    if (instance != _object) {
      // Copy native socket properties, including light/link groups and any
      // future delegate controls, without copying transform or motion arrays.
      for (const SocketType &socket : _object->type->inputs) {
        if (socket.name != ustring("tfm") && socket.name != ustring("motion")) {
          instance->set_value(socket, *_object, socket);
        }
      }
      instance->attributes = _object->attributes;
    }
    instance->set_visibility(count ? _instanceVisibility : 0);
    instance->set_random_id(hash_uint2(hash_string(GetId().GetText()), uint(i)));
    if (i < count) {
      instance->set_tfm(transform_scale(make_float3(metersPerUnit)) *
                        convert_transform(_lightTransform * transforms[i]));
    }
  }
}

void HdCyclesLight::SyncCylinder(HdSceneDelegate *sceneDelegate, Scene *scene,
                                 float metersPerUnit)
{
  const SdfPath &id = GetId();
  const auto scalar = [&](const TfToken &name, float fallback) {
    return ReadLightFloat(sceneDelegate->GetLightParamValue(id, name), fallback);
  };
  constexpr int sides = 128;
  const float radius = std::max(0.0f, scalar(HdLightTokens->radius, .5f));
  const float halfLength = .5f * std::max(0.0f, scalar(HdLightTokens->length, 1.0f));
  // The USD cylinder emits only from its side, with its axis along local X.
  // This is actual emissive geometry, with no cap triangles or analytic proxy.
  _tubeMesh->clear(true);
  _tubeMesh->resize_mesh(2*sides, 2*sides);
  auto *positions = _tubeMesh->get_position_for_write();
  auto &triangles = _tubeMesh->get_triangles();
  auto &shaderIndices = _tubeMesh->get_shader();
  auto &smooth = _tubeMesh->get_smooth();
  for (int i = 0; i < sides; ++i) {
    const float angle = M_2PI_F * float(i) / sides;
    positions[2*i] = make_float3(-halfLength, radius*cosf(angle), radius*sinf(angle));
    positions[2*i+1] = make_float3(halfLength, radius*cosf(angle), radius*sinf(angle));
    const int a = 2*i, b = 2*((i+1)%sides);
    const int indices[6] = {a,b,a+1,b,b+1,a+1};
    for (int j = 0; j < 6; ++j) triangles[6*i+j] = indices[j];
    shaderIndices[2*i] = shaderIndices[2*i+1] = 0;
    smooth[2*i] = smooth[2*i+1] = true;
  }
  _tubeMesh->tag_position_modified();
  _tubeMesh->tag_triangles_modified();
  _tubeMesh->tag_shader_modified();
  _tubeMesh->tag_smooth_modified();
  _tubeMesh->add_vertex_normals();
  VtValue camera = GetLightInputValue(sceneDelegate, id, TfToken("cycles:light:visible_camera"),
                                     TfToken("inputs:cycles:light:visible_camera"));
  if (camera.IsEmpty()) camera = GetLightInputValue(sceneDelegate, id,
      TfToken("inputs:visibleInPrimaryRay"), _tokens->visibleInPrimaryRay);
  if (camera.IsHolding<bool>() && camera.UncheckedGet<bool>()) _instanceVisibility |= PATH_RAY_VISIBILITY_CAMERA;
  else _instanceVisibility &= ~PATH_RAY_VISIBILITY_CAMERA;
  VtValue group = GetLightInputValue(sceneDelegate, id, TfToken("cycles:light:lightgroup"),
                                    TfToken("inputs:cycles:light:lightgroup"));
  _object->set_lightgroup(ustring(group.IsHolding<TfToken>() ? group.UncheckedGet<TfToken>().GetString() :
                                 group.GetWithDefault(std::string())));
  _object->set_is_geometry_light(true);
  _instanceVisibility = ApplyUsdLightControls(sceneDelegate, id, _lightType, nullptr, _object,
      metersPerUnit, _filters.ApplyMultiplier(TfToken("diffuse"), 1),
      _filters.ApplyMultiplier(TfToken("specular"), 1));
  SyncInstances(sceneDelegate, scene, metersPerUnit);
  float3 strength = ReadLightFloat3(sceneDelegate->GetLightParamValue(id, HdLightTokens->color), one_float3());
  strength *= scalar(HdLightTokens->intensity, 1.0f) * exp2f(scalar(HdLightTokens->exposure, 0.0f));
  if (sceneDelegate->GetLightParamValue(id, HdLightTokens->enableColorTemperature)
          .GetWithDefault(false)) {
    strength *= max(scene->shader_manager->rec709_to_scene_linear(
        svm_math_blackbody_color_rec709(scalar(HdLightTokens->colorTemperature, 6500))), zero_float3());
  }
  strength = _filters.ApplyColor(strength);
  if (!sceneDelegate->GetVisible(id) || radius == 0 || halfLength == 0) strength = zero_float3();
  const VtValue normalize = sceneDelegate->GetLightParamValue(id, HdLightTokens->normalize);
  if (normalize.GetWithDefault(false)) {
    // Use the first instance's actual transformed triangle area. Native mesh
    // lights share one radiance across instances, as in the reference delegate.
    float area = 0;
    const Transform tfm = _object->get_tfm();
    for (int i = 0; i < 2*sides; ++i) {
      const float3 a = transform_point(&tfm, positions[triangles[3*i]]);
      const float3 b = transform_point(&tfm, positions[triangles[3*i+1]]);
      const float3 c = transform_point(&tfm, positions[triangles[3*i+2]]);
      area += .5f * len(cross(b-a, c-a));
    }
    strength = area > 0 ? strength/area : zero_float3();
  }
  auto graph = make_unique<ShaderGraph>();
  auto *emit = graph->create_node<EmissionNode>();
  emit->set_color(strength);
  graph->connect(emit->output("Emission"), graph->output()->input("Surface"));
  const bool spatial = _filters.BuildNodes(graph.get(), emit, _lightContainer);
  FinalizeHdCyclesShaderTextures(scene, graph.get(), id);
  _defaultShader->set_graph(std::move(graph));
  _defaultShader->has_surface_spatial_varying = spatial;
  const VtValue mis = GetLightInputValue(sceneDelegate, id, TfToken("cycles:light:use_mis"),
                                        TfToken("inputs:cycles:light:use_mis"));
  _defaultShader->set_emission_sampling_method(mis.GetWithDefault(true) ? EMISSION_SAMPLING_AUTO : EMISSION_SAMPLING_NONE);
  _defaultShader->tag_update(scene);
  _tubeMesh->tag_update(scene, true);
  for (Object *instance : _instances) instance->tag_update(scene);
}

void HdCyclesLight::PopulateShaderGraph(HdSceneDelegate *sceneDelegate)
{
  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  ShaderNode *outputNode = nullptr;

  if (_lightType == HdPrimTypeTokens->domeLight) {
    BackgroundNode *bgNode = graph->create_node<BackgroundNode>();
    // Bake strength into shader graph, since only the shader is used for background lights
    bgNode->set_color(_light->get_strength());

    graph->connect(bgNode->output("Background"), graph->output()->input("Surface"));

    outputNode = bgNode;
  }
  else if (sceneDelegate != nullptr) {
    VtValue value;
    const SdfPath &id = GetId();
    value = sceneDelegate->GetLightParamValue(id, TfToken("falloff"));
    if (!value.IsEmpty()) {
      const std::string strVal = value.Get<string>();
      if (strVal == "Constant" || strVal == "Linear" || strVal == "Quadratic") {
        LightFalloffNode *lfoNode = graph->create_node<LightFalloffNode>();
        lfoNode->set_strength(1.f);
        graph->connect(lfoNode->output(strVal.c_str()), graph->output()->input("Surface"));
        outputNode = lfoNode;
      }
    }
  }

  if (outputNode == nullptr) {
    EmissionNode *emissionNode = graph->create_node<EmissionNode>();
    emissionNode->set_color(one_float3());
    emissionNode->set_strength(1.0f);

    graph->connect(emissionNode->output("Emission"), graph->output()->input("Surface"));

    outputNode = emissionNode;
  }

  VtValue value;
  const SdfPath &id = GetId();
  bool hasSpatialVarying = false;
  bool hasColorLink = false;
  const bool isDomeLight = (_lightType == HdPrimTypeTokens->domeLight);

  if (sceneDelegate != nullptr) {
    if (isDomeLight) {
      const bool zUp = LookdevString(sceneDelegate, id, "cycles:lookdev:up_axis") == "Z";
      if (LookdevString(sceneDelegate, id, "cycles:sky:model") == "nishita") {
        SkyTextureNode *sky = graph->create_node<SkyTextureNode>();
        sky->set_sky_type(NODE_SKY_SINGLE_SCATTERING);
        sky->set_sun_disc(true);
        sky->set_sun_elevation(GfDegreesToRadians(
            LookdevFloat(sceneDelegate, id, "cycles:sky:elevation", 35.0f)));
        sky->set_sun_rotation(GfDegreesToRadians(
            LookdevFloat(sceneDelegate, id, "cycles:sky:azimuth", 45.0f)));
        sky->set_sun_size(GfDegreesToRadians(
            LookdevFloat(sceneDelegate, id, "cycles:sky:sun_size", 0.545f)));
        sky->set_air_density(LookdevFloat(sceneDelegate, id, "cycles:sky:air", 1.0f));
        sky->set_aerosol_density(LookdevFloat(sceneDelegate, id, "cycles:sky:dust", 1.0f));
        sky->set_ozone_density(LookdevFloat(sceneDelegate, id, "cycles:sky:ozone", 1.0f));
        TextureCoordinateNode *coordinates = graph->create_node<TextureCoordinateNode>();
        coordinates->set_ob_tfm(SkyTextureTransform(_object->get_tfm(), zUp));
        coordinates->set_use_transform(true);
        graph->connect(coordinates->output("Object"), sky->input("Vector"));
        MultiplyIntoColorInput(graph.get(), outputNode, sky->output("Color"), true,
                               _light->get_strength(), hasColorLink);
        hasColorLink = true;
        hasSpatialVarying = true;
      }
      PopulateLookdevVolume(graph.get(), sceneDelegate, id, zUp);
    }
    value = sceneDelegate->GetLightParamValue(id, HdLightTokens->shapingIesFile);
    if (value.IsHolding<SdfAssetPath>()) {
      std::string filename = value.UncheckedGet<SdfAssetPath>().GetResolvedPath();
      if (filename.empty()) {
        filename = value.UncheckedGet<SdfAssetPath>().GetAssetPath();
      }

      TextureCoordinateNode *coordNode = graph->create_node<TextureCoordinateNode>();
      coordNode->set_ob_tfm(_object->get_tfm());
      coordNode->set_use_transform(true);

      IESLightNode *iesNode = graph->create_node<IESLightNode>();
      iesNode->set_filename(ustring(ResolveLightPackagedFile(filename)));

      graph->connect(coordNode->output("Normal"), iesNode->input("Vector"));
      graph->connect(iesNode->output("Fac"), outputNode->input("Strength"));

      hasSpatialVarying = true;
    }

    value = sceneDelegate->GetLightParamValue(id, HdLightTokens->textureFile);
    const std::string worldTexture = LookdevString(sceneDelegate, id, "cycles:world:texture_path");
    if (isDomeLight && !worldTexture.empty() &&
        (!value.IsHolding<SdfAssetPath>() ||
         value.UncheckedGet<SdfAssetPath>().GetAssetPath().empty())) {
      value = VtValue(SdfAssetPath(worldTexture));
    }
    if (value.IsHolding<SdfAssetPath>()) {
      std::string filename = value.UncheckedGet<SdfAssetPath>().GetResolvedPath();
      if (filename.empty()) {
        filename = value.UncheckedGet<SdfAssetPath>().GetAssetPath();
      }
      ImageSlotTextureNode *textureNode = nullptr;
      if (!filename.empty() && isDomeLight) {
        TextureCoordinateNode *coordNode = graph->create_node<TextureCoordinateNode>();
        const bool zUp = LookdevString(sceneDelegate, id, "cycles:lookdev:up_axis") == "Z";
        const float rotation = GfDegreesToRadians(
            LookdevFloat(sceneDelegate, id, "cycles:world:rotation", 0.0f));
        // Rotation is about the stage's up axis, in addition to the authored dome transform.
        Transform rotated = _object->get_tfm() * transform_rotate(
            rotation, zUp ? make_float3(0, 0, 1) : make_float3(0, 1, 0));
        if (zUp) {
          // Native USD dome lookup is Y-up. Lookdev worlds follow stage up.
          rotated = rotated * transform_rotate(0.5f * M_PI_F, make_float3(1, 0, 0));
        }
        coordNode->set_ob_tfm(DomeTextureTransform(sceneDelegate, id, rotated));
        coordNode->set_use_transform(true);

        textureNode = graph->create_node<EnvironmentTextureNode>();
        static_cast<EnvironmentTextureNode *>(textureNode)->set_filename(ustring(filename));

        graph->connect(coordNode->output("Object"), textureNode->input("Vector"));

        hasSpatialVarying = true;
      }
      else if (!filename.empty()) {
        GeometryNode *coordNode = graph->create_node<GeometryNode>();

        textureNode = graph->create_node<ImageTextureNode>();
        static_cast<ImageTextureNode *>(textureNode)->set_filename(ustring(filename));

        graph->connect(coordNode->output("Parametric"), textureNode->input("Vector"));
      }

      if (textureNode != nullptr) {
        MultiplyIntoColorInput(graph.get(),
                               outputNode,
                               textureNode->output("Color"),
                               isDomeLight,
                               _light->get_strength(),
                               hasColorLink);
        hasColorLink = true;
      }
    }

    // Explicit procedural light shader inputs (cycles:light:procedural = "checker" | "noise" | "gradient")
    value = GetLightInputValue(sceneDelegate,
                               id,
                               TfToken("cycles:light:procedural"),
                               TfToken("inputs:cycles:light:procedural"));
    std::string proceduralType;
    if (value.IsHolding<TfToken>()) {
      proceduralType = value.UncheckedGet<TfToken>().GetString();
    }
    else if (value.IsHolding<std::string>()) {
      proceduralType = value.UncheckedGet<std::string>();
    }

    if (!proceduralType.empty()) {
      const VtValue scaleVal = GetLightInputValue(sceneDelegate,
                                                  id,
                                                  TfToken("cycles:light:scale"),
                                                  TfToken("inputs:cycles:light:scale"));
      const float scale = ReadLightFloat(scaleVal, 4.0f);

      ShaderOutput *coordOutput = nullptr;
      if (isDomeLight) {
        Transform tfm = _object->get_tfm();
        transform_set_column(&tfm, 3, zero_float3());
        TextureCoordinateNode *coordNode = graph->create_node<TextureCoordinateNode>();
        coordNode->set_ob_tfm(tfm);
        coordNode->set_use_transform(true);
        coordOutput = coordNode->output("Object");
        hasSpatialVarying = true;
      }
      else {
        GeometryNode *coordNode = graph->create_node<GeometryNode>();
        coordOutput = coordNode->output("Parametric");
      }

      ShaderNode *procNode = nullptr;
      if (proceduralType == "checker") {
        const VtValue c1Val = GetLightInputValue(sceneDelegate,
                                                 id,
                                                 TfToken("cycles:light:color1"),
                                                 TfToken("inputs:cycles:light:color1"));
        const VtValue c2Val = GetLightInputValue(sceneDelegate,
                                                 id,
                                                 TfToken("cycles:light:color2"),
                                                 TfToken("inputs:cycles:light:color2"));
        CheckerTextureNode *checker = graph->create_node<CheckerTextureNode>();
        checker->set_color1(ReadLightFloat3(c1Val, make_float3(1.0f, 1.0f, 1.0f)));
        checker->set_color2(ReadLightFloat3(c2Val, make_float3(0.0f, 0.0f, 0.0f)));
        checker->set_scale(scale);
        procNode = checker;
      }
      else if (proceduralType == "noise") {
        NoiseTextureNode *noise = graph->create_node<NoiseTextureNode>();
        noise->set_scale(scale);
        procNode = noise;
      }
      else if (proceduralType == "gradient") {
        GradientTextureNode *gradient = graph->create_node<GradientTextureNode>();
        gradient->set_gradient_type(NODE_BLEND_LINEAR);
        procNode = gradient;
      }

      if (procNode != nullptr) {
        graph->connect(coordOutput, procNode->input("Vector"));
        MultiplyIntoColorInput(graph.get(),
                               outputNode,
                               procNode->output("Color"),
                               isDomeLight,
                               _light->get_strength(),
                               hasColorLink);
        hasColorLink = true;
      }
    }

    // Explicit shader color tint input (cycles:light:shader_color)
    value = GetLightInputValue(sceneDelegate,
                               id,
                               TfToken("cycles:light:shader_color"),
                               TfToken("inputs:cycles:light:shader_color"));
    if (!value.IsEmpty()) {
      const float3 tint = ReadLightFloat3(value, one_float3());
      ShaderInput *const outputNodeInput = outputNode->input("Color");
      if (outputNodeInput != nullptr) {
        if (hasColorLink && outputNodeInput->link != nullptr) {
          VectorMathNode *mathNode = graph->create_node<VectorMathNode>();
          mathNode->set_math_type(NODE_VECTOR_MATH_MULTIPLY);
          mathNode->set_vector2(tint);
          graph->connect(outputNodeInput->link, mathNode->input("Vector1"));
          graph->disconnect(outputNodeInput);
          graph->connect(mathNode->output("Vector"), outputNodeInput);
        }
        else if (isDomeLight) {
          outputNodeInput->set(tint * _light->get_strength());
        }
        else {
          outputNodeInput->set(tint);
        }
      }
    }

    // Explicit shader strength multiplier (cycles:light:shader_strength)
    value = GetLightInputValue(sceneDelegate,
                               id,
                               TfToken("cycles:light:shader_strength"),
                               TfToken("inputs:cycles:light:shader_strength"));
    if (!value.IsEmpty()) {
      const float strengthMult = std::max(0.0f, ReadLightFloat(value, 1.0f));
      ShaderInput *const strengthInput = outputNode->input("Strength");
      if (strengthInput != nullptr) {
        if (strengthInput->link != nullptr) {
          MathNode *mathNode = graph->create_node<MathNode>();
          mathNode->set_math_type(NODE_MATH_MULTIPLY);
          mathNode->set_value2(strengthMult);
          graph->connect(strengthInput->link, mathNode->input("Value1"));
          graph->disconnect(strengthInput);
          graph->connect(mathNode->output("Value"), strengthInput);
        }
        else {
          strengthInput->set(outputNode->get_float(strengthInput->socket_type) * strengthMult);
        }
      }
    }
  }

  if (sceneDelegate && outputNode->input("Color")) {
    hasSpatialVarying |= _filters.BuildNodes(graph.get(), outputNode, _lightContainer,
        isDomeLight ? DomeTextureTransform(sceneDelegate, id, _object->get_tfm()) :
                      transform_identity());
  }
  Shader *const shader = _defaultShader;
  FinalizeHdCyclesShaderTextures(
      const_cast<Scene *>(static_cast<const Scene *>(_light->get_owner())), graph.get(), id);
  shader->set_graph(std::move(graph));
  shader->tag_update((Scene *)_light->get_owner());

  shader->has_surface_spatial_varying = hasSpatialVarying;
}

void HdCyclesLight::Finalize(HdRenderParam *renderParam)
{
  static_cast<HdCyclesSession *>(renderParam)->sceneSyncErrors.Clear(GetId().GetString());
  if (!_light && !_tubeMesh) {
    return;
  }

  const SceneLock lock(renderParam);
  const bool keep_nodes = static_cast<const HdCyclesSession *>(renderParam)->keep_nodes;
  if (_domeMaterialShader) unbind_dome_material_graph(_domeMaterialShader);
  _domeMaterialSource = nullptr;
  static_cast<HdCyclesSession *>(renderParam)->lightLinks.RemoveLight(lock.scene, GetId().GetString());

  if (!keep_nodes) {
    for (Object *instance : _instances) lock.scene->delete_node(instance);
    if (_light) lock.scene->delete_node(_light);
    if (_domeMaterialShader) lock.scene->delete_node(_domeMaterialShader);
    if (_tubeMesh) lock.scene->delete_node(_tubeMesh);
  }

  _instances.clear();
  _light = nullptr;
  _domeMaterialShader = nullptr;
  _tubeMesh = nullptr;
  _object = nullptr;
}

void HdCyclesLight::Initialize(HdRenderParam *renderParam)
{
  if (_light || _tubeMesh) {
    return;
  }

  const SceneLock lock(renderParam);

  _object = lock.scene->create_node<Object>();
  _instances.push_back(_object);
  _object->name = GetId().GetString();

  if (_lightType == HdPrimTypeTokens->cylinderLight) {
    _tubeMesh = lock.scene->create_node<Mesh>();
    _tubeMesh->name = GetId().GetString();
    _object->set_geometry(_tubeMesh);
    _instanceVisibility = PATH_RAY_VISIBILITY_OBJECT_ALL & ~PATH_RAY_VISIBILITY_CAMERA;
    _object->set_visibility(_instanceVisibility);
    _defaultShader = lock.scene->create_node<Shader>();
    array<Node *> shaders(1);
    shaders[0] = _defaultShader;
    _tubeMesh->set_used_shaders(shaders);
    return;
  }

  if (_lightType == HdPrimTypeTokens->domeLight) {
    _light = lock.scene->create_node<BackgroundLight>();
  }
  else if (_lightType == HdPrimTypeTokens->distantLight) {
    _light = lock.scene->create_node<SunLight>();
  }
  else if (_lightType == HdPrimTypeTokens->diskLight) {
    _light = lock.scene->create_node<AreaLight>();
    static_cast<AreaLight *>(_light)->set_ellipse(true);
  }
  else if (_lightType == HdPrimTypeTokens->rectLight) {
    _light = lock.scene->create_node<AreaLight>();
    static_cast<AreaLight *>(_light)->set_ellipse(false);
  }
  else if (_lightType == HdPrimTypeTokens->sphereLight) {
    /* We can't know in advance if this is spot light or point light, so we set to derived class
     * SpotLight and change the type later. */
    _light = lock.scene->create_node<SpotLight>();
  }

  _light->set_use_mis(true);
  _light->name = GetId().GetString();

  _object->set_geometry(_light);
  _object->set_random_id(hash_uint2(hash_string(_light->name.c_str()), 0));
  _instanceVisibility = PATH_RAY_VISIBILITY_OBJECT_ALL & ~PATH_RAY_VISIBILITY_CAMERA;
  _object->set_visibility(_instanceVisibility);

  Shader *const shader = lock.scene->create_node<Shader>();
  _defaultShader = shader;
  array<Node *> used_shaders;
  used_shaders.push_back_slow(shader);
  _light->set_used_shaders(used_shaders);

  // Create default shader graph
  PopulateShaderGraph(nullptr);
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
