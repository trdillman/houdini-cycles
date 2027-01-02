/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include "config.h"
#include "kernel/types.h"
#include "scene/light.h"
#include "scene/object.h"
#include <pxr/imaging/hd/light.h>
#include <pxr/imaging/hd/sceneDelegate.h>
#include <algorithm>
#include <cfloat>

HDCYCLES_NAMESPACE_OPEN_SCOPE

/* USD defaults are read on every sync, so removing authored attributes restores
 * them. Shadow color/distance and lobe factors require the native lighting patch. */
inline uint32_t ApplyUsdLightControls(HdSceneDelegate *delegate, const SdfPath &id,
                                      const TfToken &kind, Light *light, Object *object,
                                      float metersPerUnit,
                                      float filterDiffuse = 1.0f,
                                      float filterSpecular = 1.0f)
{
  const auto input = [&](const std::string &name) {
    VtValue value = delegate->GetLightParamValue(id, TfToken(name));
    return value.IsEmpty() ? delegate->GetLightParamValue(id, TfToken("inputs:" + name)) : value;
  };
  const auto number = [](const VtValue &value, float fallback) {
    return VtValue::Cast<float>(value).GetWithDefault(fallback);
  };
  const bool dome = kind == HdPrimTypeTokens->domeLight;
  uint32_t mask = PATH_RAY_VISIBILITY_OBJECT_ALL;
  VtValue camera = input("cycles:light:visible_camera");
  if (camera.IsEmpty()) camera = input("karma:light:renderlightgeo");
  if (camera.IsEmpty()) camera = delegate->GetLightParamValue(id, TfToken("inputs:visibleInPrimaryRay"));
  const bool cameraVisible = camera.IsHolding<bool>() ? camera.UncheckedGet<bool>() :
                            camera.IsHolding<int>() ? camera.UncheckedGet<int>() != 0 : false;
  if (!cameraVisible) mask &= ~PATH_RAY_VISIBILITY_CAMERA;
  const char *names[] = {"diffuse", "glossy", "transmission", "volume_scatter"};
  const uint32_t bits[] = {PATH_RAY_VISIBILITY_DIFFUSE, PATH_RAY_VISIBILITY_GLOSSY,
                          PATH_RAY_VISIBILITY_TRANSMIT, PATH_RAY_VISIBILITY_VOLUME_SCATTER};
  for (int i = 0; i < 4; ++i) {
    const VtValue value = input(std::string("cycles:light:visible_") + names[i]);
    if (!value.GetWithDefault(true)) mask &= ~bits[i];
  }
  const float diffuse = std::max(0.0f, number(input("diffuse"), 1) * filterDiffuse);
  const float specular = std::max(0.0f, number(input("specular"), 1) * filterSpecular);
  if (diffuse == 0) mask &= ~PATH_RAY_VISIBILITY_DIFFUSE;
  if (specular == 0) mask &= ~PATH_RAY_VISIBILITY_GLOSSY;
  const float distance = number(
      input("shadow:distance").IsEmpty() ? delegate->GetLightParamValue(id, HdLightTokens->shadowDistance)
                                         : input("shadow:distance"), -1);
  if (light) {
    light->set_diffuse_factor(diffuse);
    light->set_specular_factor(specular);
    // A non-shadowing light still needs bounce-ray energy. A white shadow tint
    // adds the occluded part through NEE without losing that energy or its MIS.
    light->set_cast_shadow(true);
    light->set_shadow_distance(distance < 0 ? FLT_MAX : distance * metersPerUnit);
  }
  object->set_light_diffuse_factor(!light && !dome ? diffuse : 1.0f);
  object->set_light_specular_factor(!light && !dome ? specular : 1.0f);
  VtValue shadowColorVal = input("shadow:color");
  if (shadowColorVal.IsEmpty()) shadowColorVal = delegate->GetLightParamValue(id, HdLightTokens->shadowColor);
  GfVec3f color = shadowColorVal.GetWithDefault(GfVec3f(0));
  VtValue shadowEnableVal = input("shadow:enable");
  if (shadowEnableVal.IsEmpty()) shadowEnableVal = delegate->GetLightParamValue(id, HdLightTokens->shadowEnable);
  if (!shadowEnableVal.GetWithDefault(true)) color = GfVec3f(1);
  object->set_shadow_color(make_float3(std::max(0.0f, color[0]), std::max(0.0f, color[1]),
                                      std::max(0.0f, color[2])));
  return mask;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
