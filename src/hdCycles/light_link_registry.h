/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include "config.h"
#include <pxr/base/tf/token.h>
#include <pxr/base/vt/array.h>
#include <array>
#include <cstdint>
#include <map>
#include <string>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

/* Collection categories come from HdsiLightLinkingSceneIndex. All operations
 * run under the session's scene lock. Object pointers are weak and pruned
 * against Scene::objects before use. */
class LightLinkRegistry {
 public:
  void Reset();
  std::vector<int> SetFilterLinks(CCL_NS::Scene *scene,
                                  const std::string &light,
                                  const PXR_NS::TfToken &sprimType,
                                  const std::vector<PXR_NS::TfToken> &categories);
  void SetLightLinks(CCL_NS::Scene *scene,
                     const std::string &light,
                     const std::vector<CCL_NS::Object *> &objects,
                     const PXR_NS::TfToken &lightCategory,
                     const PXR_NS::TfToken &shadowCategory);
  void RemoveLight(CCL_NS::Scene *scene, const std::string &light);
  void SetObjectCategories(CCL_NS::Scene *scene,
                           CCL_NS::Object *object,
                           const PXR_NS::VtArray<PXR_NS::TfToken> &categories,
                           uint32_t receiver,
                           uint32_t blocker,
                           uint64_t lightMembership,
                           uint64_t shadowMembership);

 private:
  void Refresh(CCL_NS::Scene *scene);
  struct ObjectCategories {
    PXR_NS::VtArray<PXR_NS::TfToken> categories;
    uint32_t receiver = 0, blocker = 0;
    uint64_t lightMembership = ~uint64_t(0), shadowMembership = ~uint64_t(0);
  };
  struct LightCategories {
    std::vector<CCL_NS::Object *> objects;
    PXR_NS::TfToken light, shadow;
    std::vector<std::array<uint64_t, 2>> defaults;
  };
  std::map<CCL_NS::Object *, ObjectCategories> _objects;
  std::map<std::string, LightCategories> _lights;
  std::map<std::string, std::vector<PXR_NS::TfToken>> _filters;
  std::map<PXR_NS::TfToken, int> _filterBits;
  bool _applied = false;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
