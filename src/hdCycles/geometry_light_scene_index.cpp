/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-License-Identifier: Apache-2.0 */

/* Adapted from hcycles-cycles 8f2b049e38bd703d75c3b214f71c2d7c955f6026.
 * Changes: geometry-only scene index, initial population and API edit lifecycle. */
#include "geometry_light_scene_index.h"
#include <pxr/imaging/hd/collectionsSchema.h>
#include <pxr/imaging/hd/lightSchema.h>
#include <pxr/imaging/hd/retainedDataSource.h>
#include <pxr/imaging/hd/tokens.h>
#include <algorithm>

PXR_NAMESPACE_OPEN_SCOPE
namespace {
const TfToken childName("__cyclesGeometryLight");

HdContainerDataSourceHandle GeometryLight(const HdSceneIndexPrim &prim)
{
  return HdPrimTypeIsGprim(prim.primType) ?
      HdLightSchema::GetFromParent(prim.dataSource).GetContainer() : nullptr;
}
}

HdSceneIndexBaseRefPtr HdCyclesGeometryLightSceneIndex::New(const HdSceneIndexBaseRefPtr &input)
{
  return TfCreateRefPtr(new HdCyclesGeometryLightSceneIndex(input));
}

HdCyclesGeometryLightSceneIndex::HdCyclesGeometryLightSceneIndex(const HdSceneIndexBaseRefPtr &input)
    : HdSingleInputFilteringSceneIndexBase(input)
{
  SdfPathVector pending{SdfPath::AbsoluteRootPath()};
  while (!pending.empty()) {
    const SdfPath path = pending.back();
    pending.pop_back();
    if (GeometryLight(input->GetPrim(path))) _lights.insert(path);
    const auto children = input->GetChildPrimPaths(path);
    pending.insert(pending.end(), children.begin(), children.end());
  }
}

HdSceneIndexPrim HdCyclesGeometryLightSceneIndex::GetPrim(const SdfPath &path) const
{
  if (path.IsPrimPath() && path.GetNameToken() == childName) {
    const auto parent = _GetInputSceneIndex()->GetPrim(path.GetParentPath());
    if (const auto light = GeometryLight(parent)) {
      const auto collections = HdCollectionsSchema::GetFromParent(parent.dataSource).GetContainer();
      return {HdPrimTypeTokens->light, collections ?
          HdRetainedContainerDataSource::New(HdLightSchema::GetSchemaToken(), light,
              HdCollectionsSchema::GetSchemaToken(), collections) :
          HdRetainedContainerDataSource::New(HdLightSchema::GetSchemaToken(), light)};
    }
  }
  return _GetInputSceneIndex()->GetPrim(path);
}

SdfPathVector HdCyclesGeometryLightSceneIndex::GetChildPrimPaths(const SdfPath &path) const
{
  auto children = _GetInputSceneIndex()->GetChildPrimPaths(path);
  if (GeometryLight(_GetInputSceneIndex()->GetPrim(path))) {
    const SdfPath child = path.AppendChild(childName);
    if (std::find(children.begin(), children.end(), child) == children.end()) children.push_back(child);
  }
  return children;
}

void HdCyclesGeometryLightSceneIndex::_PrimsAdded(
    const HdSceneIndexBase &, const HdSceneIndexObserver::AddedPrimEntries &entries)
{
  auto added = entries;
  HdSceneIndexObserver::RemovedPrimEntries removed;
  for (const auto &entry : entries) {
    if (GeometryLight(_GetInputSceneIndex()->GetPrim(entry.primPath))) {
      _lights.insert(entry.primPath);
      added.emplace_back(entry.primPath.AppendChild(childName), HdPrimTypeTokens->light);
    }
    else if (_lights.erase(entry.primPath)) removed.emplace_back(entry.primPath.AppendChild(childName));
  }
  _SendPrimsAdded(added);
  _SendPrimsRemoved(removed);
}

void HdCyclesGeometryLightSceneIndex::_PrimsRemoved(
    const HdSceneIndexBase &, const HdSceneIndexObserver::RemovedPrimEntries &entries)
{
  for (const auto &entry : entries) {
    for (auto it = _lights.lower_bound(entry.primPath);
         it != _lights.end() && it->HasPrefix(entry.primPath);) it = _lights.erase(it);
  }
  _SendPrimsRemoved(entries);
}

void HdCyclesGeometryLightSceneIndex::_PrimsDirtied(
    const HdSceneIndexBase &, const HdSceneIndexObserver::DirtiedPrimEntries &entries)
{
  const HdDataSourceLocatorSet childLocators{HdLightSchema::GetDefaultLocator(),
                                           HdCollectionsSchema::GetDefaultLocator()};
  auto dirtied = entries;
  HdSceneIndexObserver::AddedPrimEntries added;
  HdSceneIndexObserver::RemovedPrimEntries removed;
  for (const auto &entry : entries) {
    const bool before = _lights.count(entry.primPath) != 0;
    const bool after = GeometryLight(_GetInputSceneIndex()->GetPrim(entry.primPath)) != nullptr;
    const SdfPath child = entry.primPath.AppendChild(childName);
    if (after && !before) {
      _lights.insert(entry.primPath);
      added.emplace_back(child, HdPrimTypeTokens->light);
      dirtied.emplace_back(entry.primPath, HdDataSourceLocatorSet{HdDataSourceLocator()});
    }
    else if (before && !after) {
      _lights.erase(entry.primPath);
      removed.emplace_back(child);
      dirtied.emplace_back(entry.primPath, HdDataSourceLocatorSet{HdDataSourceLocator()});
    }
    else if (after && entry.dirtyLocators.Intersects(childLocators)) {
      dirtied.emplace_back(child, childLocators);
    }
    /* HdsiLightLinkingSceneIndex dirties the synthetic child when a collection
     * changes. The downstream filter forwards this back to the owning gprim. */
  }
  _SendPrimsRemoved(removed);
  _SendPrimsAdded(added);
  _SendPrimsDirtied(dirtied);
}

PXR_NAMESPACE_CLOSE_SCOPE
