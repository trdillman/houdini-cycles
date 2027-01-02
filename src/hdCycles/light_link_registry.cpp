/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-License-Identifier: Apache-2.0 */

/* Collection-to-set mapping adapted from hcycles-cycles
 * 8f2b049e38bd703d75c3b214f71c2d7c955f6026, hydra/session.cpp.
 * Changes: bounded scene-owned registry with explicit object lifetimes. */
#include "light_link_registry.h"
#include "scene/scene.h"
#include "scene/object.h"
#include "kernel/types.h"
#include <pxr/base/tf/diagnostic.h>
#include <algorithm>
#include <set>
#include <unordered_set>

HDCYCLES_NAMESPACE_OPEN_SCOPE

void LightLinkRegistry::Reset()
{
  _objects.clear();
  _lights.clear();
  _filters.clear();
  _filterBits.clear();
  _applied = false;
}

std::vector<int> LightLinkRegistry::SetFilterLinks(Scene *scene,
                                                   const std::string &light,
                                                   const TfToken &sprimType,
                                                   const std::vector<TfToken> &categories)
{
  (void)sprimType;
  if (std::any_of(categories.begin(), categories.end(), [](const TfToken &c) {
        return !c.IsEmpty();
      })) {
    _filters[light] = categories;
  }
  else {
    _filters.erase(light);
  }
  std::set<TfToken> used;
  for (const auto &[path, list] : _filters) {
    for (const TfToken &category : list) {
      if (!category.IsEmpty()) {
        used.insert(category);
      }
    }
  }
  for (auto it = _filterBits.begin(); it != _filterBits.end();) {
    it = used.count(it->first) ? std::next(it) : _filterBits.erase(it);
  }
  uint32_t taken = 0;
  for (const auto &[category, bit] : _filterBits) {
    taken |= 1u << bit;
  }
  for (const TfToken &category : used) {
    if (!_filterBits.count(category)) {
      int bit = 0;
      while (bit < 32 && (taken & (1u << bit))) {
        ++bit;
      }
      if (bit == 32) {
        TF_RUNTIME_ERROR("Cycles supports at most 32 light-filter link collections");
        break;
      }
      _filterBits[category] = bit;
      taken |= 1u << bit;
    }
  }
  Refresh(scene);
  std::vector<int> result;
  for (const TfToken &category : categories) {
    const auto it = _filterBits.find(category);
    result.push_back(it == _filterBits.end() ? -1 : it->second);
  }
  return result;
}

void LightLinkRegistry::SetLightLinks(Scene *scene,
                                      const std::string &light,
                                      const std::vector<Object *> &objects,
                                      const TfToken &lightCategory,
                                      const TfToken &shadowCategory)
{
  LightCategories record;
  record.objects = objects;
  record.light = lightCategory;
  record.shadow = shadowCategory;
  for (Object *object : objects) {
    record.defaults.push_back({object->get_light_set_membership(),
                               object->get_shadow_set_membership()});
  }
  _lights[light] = std::move(record);
  Refresh(scene);
}

void LightLinkRegistry::RemoveLight(Scene *scene, const std::string &light)
{
  _lights.erase(light);
  SetFilterLinks(scene, light, TfToken(), {});
}

void LightLinkRegistry::SetObjectCategories(Scene *scene,
                                            Object *object,
                                            const VtArray<TfToken> &categories,
                                            const uint32_t receiver,
                                            const uint32_t blocker,
                                            const uint64_t lightMembership,
                                            const uint64_t shadowMembership)
{
  _objects[object] = {categories, receiver, blocker, lightMembership, shadowMembership};
  Refresh(scene);
}

void LightLinkRegistry::Refresh(Scene *scene)
{
  if (!scene) {
    return;
  }
  const std::unordered_set<Object *> live(scene->objects.begin(), scene->objects.end());
  for (auto it = _objects.begin(); it != _objects.end();) {
    it = live.count(it->first) ? std::next(it) : _objects.erase(it);
  }
  std::array<std::set<TfToken>, 2> linked;
  for (const auto &[path, light] : _lights) {
    if (!light.light.IsEmpty()) {
      linked[0].insert(light.light);
    }
    if (!light.shadow.IsEmpty()) {
      linked[1].insert(light.shadow);
    }
  }
  const bool apply = !linked[0].empty() || !linked[1].empty();
  /* Set zero of blockers must block all shadow-linked lights: the dedicated
   * light kernel stops searching for shadow-linked lights at these objects. */
  std::array<std::map<std::vector<TfToken>, uint32_t>, 2> sets;
  sets[0][{}] = 0;
  sets[1][std::vector<TfToken>(linked[1].begin(), linked[1].end())] = 0;
  const auto setOf = [&](int kind, const VtArray<TfToken> &categories) {
    std::vector<TfToken> selected;
    for (const TfToken &category : categories) {
      if (linked[kind].count(category)) {
        selected.push_back(category);
      }
    }
    std::sort(selected.begin(), selected.end());
    selected.erase(std::unique(selected.begin(), selected.end()), selected.end());
    const auto [it, inserted] = sets[kind].emplace(selected, uint32_t(sets[kind].size()));
    return it->second;
  };
  for (const auto &[object, record] : _objects) {
    uint32_t bits = 0;
    for (const TfToken &category : record.categories) {
      if (const auto it = _filterBits.find(category); it != _filterBits.end()) {
        bits |= 1u << it->second;
      }
    }
    object->set_filter_link_bits(bits);
    object->set_receiver_light_set(apply ? setOf(0, record.categories) : record.receiver);
    object->set_blocker_shadow_set(apply ? setOf(1, record.categories) : record.blocker);
    if (!apply && _applied) {
      object->set_light_set_membership(record.lightMembership);
      object->set_shadow_set_membership(record.shadowMembership);
    }
    if (object->is_modified()) {
      object->tag_update(scene);
    }
  }
  const auto membership = [&](int kind, const TfToken &category) {
    if (category.IsEmpty()) {
      return ~uint64_t(0);
    }
    uint64_t bits = 0;
    for (const auto &[categories, index] : sets[kind]) {
      if (index < LIGHT_LINK_SET_MAX &&
          std::binary_search(categories.begin(), categories.end(), category)) {
        bits |= uint64_t(1) << index;
      }
    }
    return bits;
  };
  for (const auto &[path, light] : _lights) {
    for (size_t i = 0; i < light.objects.size(); ++i) {
      Object *object = light.objects[i];
      if (!live.count(object)) {
        continue;
      }
      object->set_light_set_membership(apply ? membership(0, light.light) : light.defaults[i][0]);
      object->set_shadow_set_membership(apply ? membership(1, light.shadow) : light.defaults[i][1]);
      if (object->is_modified()) {
        object->tag_update(scene);
      }
    }
  }
  if (sets[0].size() > LIGHT_LINK_SET_MAX || sets[1].size() > LIGHT_LINK_SET_MAX) {
    TF_RUNTIME_ERROR("Cycles light/shadow collection sets exceed %d", LIGHT_LINK_SET_MAX);
  }
  _applied = apply;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
