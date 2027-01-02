/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include <pxr/imaging/hd/dataSource.h>
#include <pxr/imaging/hd/sceneIndex.h>
#include <string>
#include <vector>

PXR_NAMESPACE_OPEN_SCOPE
class HdSceneDelegate;
PXR_NAMESPACE_CLOSE_SCOPE

CCL_NAMESPACE_BEGIN
class ShaderInput;
class ShaderOutput;
CCL_NAMESPACE_END

HDCYCLES_NAMESPACE_OPEN_SCOPE

struct LightProjection { CCL_NS::ShaderOutput *uv, *z, *valid; };
LightProjection BuildLightProjectionNodes(CCL_NS::ShaderGraph *graph,
                                          float halfAngleDeg,
                                          float uscale,
                                          float vscale,
                                          float uoffset,
                                          float voffset,
                                          CCL_NS::ShaderOutput *local = nullptr);
std::vector<float> SampleRamp(std::vector<float> positions,
                              const std::vector<float> &values,
                              int channels,
                              const std::vector<std::string> &bases);
unsigned int KarmaTraceSetBits(const PXR_NS::VtValue &names);
std::vector<PXR_NS::VtArray<PXR_NS::TfToken>> ComputeLightInstanceCategories(
    PXR_NS::HdSceneDelegate *delegate,
    const PXR_NS::SdfPath &instancer,
    const PXR_NS::SdfPath &prototype);
void LightGraphWarning(const std::string &message, const std::string &key = std::string());
PXR_NS::HdSceneIndexPrim GetLightPrim(PXR_NS::HdSceneDelegate *delegate,
                                    const PXR_NS::SdfPath &id);
std::string ResolveLightPackagedFile(const std::string &filename);
PXR_NS::SdfPathVector LightFilterPaths(const PXR_NS::HdContainerDataSourceHandle &light);
CCL_NS::ShaderNode *AddKarmaLightAOV(CCL_NS::ShaderGraph *graph, const std::string &name);
CCL_NS::ShaderOutput *AddKarmaLightFaceValue(CCL_NS::ShaderGraph *graph,
                                           const std::string &name);

template<typename T>
typename PXR_NS::HdTypedSampledDataSource<T>::Handle GetLightTypedDataSource(
    const PXR_NS::HdContainerDataSourceHandle &container, const PXR_NS::TfToken &name)
{
  return container ? PXR_NS::HdTypedSampledDataSource<T>::Cast(container->Get(name)) : nullptr;
}

template<typename T>
T GetLightTypedValue(const PXR_NS::HdContainerDataSourceHandle &container,
                    const PXR_NS::TfToken &name,
                    const T &fallback = T())
{
  if (container) {
    const auto base = container->Get(name);
    if (const auto typed = PXR_NS::HdTypedSampledDataSource<T>::Cast(base)) {
      return typed->GetTypedValue(0.0f);
    }
    if (const auto sampled = PXR_NS::HdSampledDataSource::Cast(base)) {
      const PXR_NS::VtValue value = sampled->GetValue(0.0f);
      if (value.IsHolding<T>()) {
        return value.UncheckedGet<T>();
      }
    }
  }
  return fallback;
}

template<typename T>
T GetKarmaLightValue(const PXR_NS::HdContainerDataSourceHandle &light,
                     const PXR_NS::TfToken &name,
                     const T &fallback = T())
{
  const PXR_NS::TfToken old(name.GetString().substr(sizeof("inputs:") - 1));
  return GetLightTypedValue<T>(light, old, GetLightTypedValue<T>(light, name, fallback));
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
