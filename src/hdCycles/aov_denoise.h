/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * Modified for Houdini Cycles: per-RenderVar denoising selection.
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include "config.h"
#include <pxr/base/js/json.h>
#include <pxr/base/js/value.h>
#include <pxr/base/vt/types.h>
#include <pxr/base/vt/array.h>
#include <pxr/imaging/hd/renderPassState.h>

#include <algorithm>
#include <string>
#include <sstream>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

inline std::vector<std::string> ParseKarmaDenoiseAovs(const std::string &json)
{
  std::vector<std::string> result;
  JsParseError error;
  const JsValue root = JsParseString(json, &error);
  if (!root.IsArray()) return result;
  for (const JsValue &filter : root.GetJsArray()) {
    if (!filter.IsArray()) continue;
    const JsArray &entry = filter.GetJsArray();
    if (entry.size() < 2 || !entry[0].IsString() || entry[0].GetString() != "denoise" ||
        !entry[1].IsObject()) continue;
    const JsObject &args = entry[1].GetJsObject();
    const auto it = args.find("aovs");
    if (it == args.end() || !it->second.IsArray()) continue;
    for (const JsValue &aov : it->second.GetJsArray()) {
      if (aov.IsString()) result.push_back(aov.GetString());
    }
  }
  return result;
}

inline std::vector<std::string> DenoiseAovNames(const VtValue &value)
{
  if (value.IsHolding<std::string>() || value.IsHolding<TfToken>()) {
    const std::string text = value.IsHolding<std::string>() ?
        value.UncheckedGet<std::string>() : value.UncheckedGet<TfToken>().GetString();
    std::istringstream input(text);
    std::vector<std::string> result;
    for (std::string name; input >> name;) result.push_back(name);
    return result;
  }
  if (value.IsHolding<VtStringArray>()) {
    const auto &names = value.UncheckedGet<VtStringArray>();
    return {names.begin(), names.end()};
  }
  if (value.IsHolding<VtTokenArray>()) {
    std::vector<std::string> result;
    for (const auto &name : value.UncheckedGet<VtTokenArray>()) result.push_back(name.GetString());
    return result;
  }
  return {};
}

inline std::string DenoiseAovSetting(const HdRenderPassAovBinding &binding, const char *key)
{
  const auto it = binding.aovSettings.find(TfToken(key));
  if (it == binding.aovSettings.end()) return {};
  if (it->second.IsHolding<std::string>()) return it->second.UncheckedGet<std::string>();
  if (it->second.IsHolding<TfToken>()) return it->second.UncheckedGet<TfToken>().GetString();
  return {};
}

inline bool DenoiseAovNamed(const HdRenderPassAovBinding &binding,
                          const std::vector<std::string> &names,
                          const std::string &suffix = {})
{
  for (const std::string &name : {binding.aovName.GetString(),
                                DenoiseAovSetting(binding, "driver:parameters:aov:husk:name"),
                                DenoiseAovSetting(binding, "driver:parameters:aov:name")}) {
    if (!name.empty() && std::find(names.begin(), names.end(), name + suffix) != names.end()) return true;
  }
  return false;
}

inline bool AovWantsDenoise(const HdRenderPassAovBinding &binding,
                          const std::vector<std::string> &names)
{
  const auto it = binding.aovSettings.find(TfToken("driver:parameters:aov:cycles:denoise"));
  if (it != binding.aovSettings.end()) return VtValue::Cast<bool>(it->second).GetWithDefault(false);
  return DenoiseAovNamed(binding, names);
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
