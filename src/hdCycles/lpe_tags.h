// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "config.h"
#include <pxr/base/vt/types.h>
#include <pxr/imaging/hd/sceneDelegate.h>

#include <cstddef>
#include <string>

HDCYCLES_NAMESPACE_OPEN_SCOPE

inline std::string LpeTagString(const VtValue &value, size_t instance = 0)
{
  if (value.IsHolding<std::string>()) return value.UncheckedGet<std::string>();
  if (value.IsHolding<TfToken>()) return value.UncheckedGet<TfToken>().GetString();
  if (value.IsHolding<VtStringArray>()) {
    const auto &tags = value.UncheckedGet<VtStringArray>();
    return tags.empty() ? "" : tags.size() == 1 ? tags[0] : instance < tags.size() ? tags[instance] : "";
  }
  if (value.IsHolding<VtTokenArray>()) {
    const auto &tags = value.UncheckedGet<VtTokenArray>();
    return tags.empty() ? "" : tags.size() == 1 ? tags[0].GetString() :
                             instance < tags.size() ? tags[instance].GetString() : "";
  }
  return "";
}

inline VtValue GeometryLpeTagValue(HdSceneDelegate *delegate, const SdfPath &id)
{
  for (const char *name : {"karma:object:lpetag", "cycles:object:lpetag", "cycles:object:lightgroup",
                           "cycles:lightgroup", "cycles:light_group"}) {
    for (const std::string &key : {std::string(name), "primvars:" + std::string(name)}) {
      const VtValue value = delegate->Get(id, TfToken(key));
      if (!value.IsEmpty()) return value;
    }
  }
  return VtValue();
}

inline VtValue LightLpeTagValue(HdSceneDelegate *delegate, const SdfPath &id)
{
  for (const char *name : {"karma:light:lpetag", "karma:object:lpetag", "cycles:light:lpetag",
                           "cycles:light:lightgroup", "cycles:light_group"}) {
    for (const std::string &key : {std::string(name), "inputs:" + std::string(name)}) {
      VtValue value = delegate->GetLightParamValue(id, TfToken(key));
      if (value.IsEmpty()) value = delegate->Get(id, TfToken(key));
      if (!value.IsEmpty()) return value;
    }
  }
  return VtValue();
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
