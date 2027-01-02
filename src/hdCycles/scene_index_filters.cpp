// SPDX-License-Identifier: Apache-2.0
#include "scene_index_filters.h"
#include "geometry_light_scene_index.h"

#include <pxr/imaging/hd/overlayContainerDataSource.h>
#include <pxr/imaging/hd/primvarsSchema.h>
#include <pxr/imaging/hd/retainedDataSource.h>
#include <pxr/imaging/hd/sceneIndexPluginRegistry.h>
#include <pxr/imaging/hd/tokens.h>
#include <pxr/imaging/hd/lightSchema.h>
#include <pxr/imaging/hdsi/implicitSurfaceSceneIndex.h>
#include <pxr/imaging/hdsi/lightLinkingSceneIndex.h>

PXR_NAMESPACE_OPEN_SCOPE

TF_DEFINE_PRIVATE_TOKENS(
    _tokens,
    ((sceneIndexPluginName, "HdCyclesSceneIndexPlugin"))
    ((cyclesNamespace, "cycles"))
);

HdSceneIndexBaseRefPtr HdCyclesSceneIndexFilter::New(
    const HdSceneIndexBaseRefPtr &inputSceneIndex,
    const HdContainerDataSourceHandle &inputArgs) {
  return TfCreateRefPtr(new HdCyclesSceneIndexFilter(inputSceneIndex, inputArgs));
}

HdCyclesSceneIndexFilter::HdCyclesSceneIndexFilter(
    const HdSceneIndexBaseRefPtr &inputSceneIndex,
    const HdContainerDataSourceHandle &inputArgs)
    : HdSingleInputFilteringSceneIndexBase(inputSceneIndex) {
  (void)inputArgs;
  SdfPathVector pending{SdfPath::AbsoluteRootPath()};
  while (!pending.empty()) {
    const SdfPath path = pending.back();
    pending.pop_back();
    _RefreshFilterDependencies(path);
    const auto children = _GetInputSceneIndex()->GetChildPrimPaths(path);
    pending.insert(pending.end(), children.begin(), children.end());
  }
}

void HdCyclesSceneIndexFilter::_RefreshFilterDependencies(const SdfPath &path) {
  if (const auto old = _lightFilters.find(path); old != _lightFilters.end()) {
    for (const SdfPath &filter : old->second) {
      _filterUsers[filter].erase(path);
    }
    _lightFilters.erase(old);
  }
  const auto prim = _GetInputSceneIndex()->GetPrim(path);
  const auto light = HdLightSchema::GetFromParent(prim.dataSource).GetContainer();
  const auto source = light ? HdSampledDataSource::Cast(light->Get(HdTokens->filters)) : nullptr;
  const VtValue value = source ? source->GetValue(0.0f) : VtValue();
  SdfPathVector filters;
  if (value.IsHolding<SdfPathVector>()) {
    filters = value.UncheckedGet<SdfPathVector>();
  }
  else if (value.IsHolding<VtArray<SdfPath>>()) {
    const auto &array = value.UncheckedGet<VtArray<SdfPath>>();
    filters.assign(array.begin(), array.end());
  }
  SdfPath resolvedPrefix;
  if (!path.IsEmpty() && path.GetPathElementCount() >= 2) {
    // Compute the first path element (e.g. "/scene" for "/scene/World/Light0").
    SdfPath cursor = path;
    while (cursor.GetPathElementCount() > 1) {
      cursor = cursor.GetParentPath();
    }
    resolvedPrefix = cursor;
  }
  SdfPathVector tracked;
  for (const SdfPath &filter : filters) {
    if (filter.IsEmpty()) {
      continue;
    }
    tracked.push_back(filter);
    // Track the prefix-resolved path even before the filter prim has been
    // added so _PrimsAdded ordering cannot drop dirty/removal propagation.
    if (filter.IsAbsolutePath() && !resolvedPrefix.IsEmpty() &&
        !filter.HasPrefix(resolvedPrefix) &&
        !_GetInputSceneIndex()->GetPrim(filter).dataSource) {
      tracked.push_back(
          resolvedPrefix.AppendPath(filter.MakeRelativePath(SdfPath::AbsoluteRootPath())));
    }
  }
  for (const SdfPath &filter : tracked) {
    _filterUsers[filter].insert(path);
  }
  if (!tracked.empty()) {
    _lightFilters[path] = std::move(tracked);
  }
}

HdSceneIndexPrim HdCyclesSceneIndexFilter::GetPrim(const SdfPath &primPath) const {
  HdSceneIndexPrim prim = _GetInputSceneIndex()->GetPrim(primPath);
  if (!prim.dataSource) {
    return prim;
  }

  // Pass-through with Cycles schema normalization hook:
  // Volume prims: ensure heterogeneous step-rate & velocity grid metadata remain accessible.
  // Instancer prims: preserve per-instance primvars (int, float, color3f) for HdCyclesInstancer.
  return prim;
}

SdfPathVector HdCyclesSceneIndexFilter::GetChildPrimPaths(const SdfPath &primPath) const {
  return _GetInputSceneIndex()->GetChildPrimPaths(primPath);
}

void HdCyclesSceneIndexFilter::_PrimsAdded(
    const HdSceneIndexBase &sender,
    const HdSceneIndexObserver::AddedPrimEntries &entries) {
  (void)sender;
  std::set<SdfPath> users;
  for (const auto &entry : entries) {
    _RefreshFilterDependencies(entry.primPath);
    for (const auto &[filter, lights] : _filterUsers) {
      if (entry.primPath.HasPrefix(filter) || filter.HasPrefix(entry.primPath)) {
        users.insert(lights.begin(), lights.end());
      }
    }
  }
  _SendPrimsAdded(entries);
  if (!users.empty()) {
    HdSceneIndexObserver::DirtiedPrimEntries dirtied;
    for (const SdfPath &user : users) {
      if (_GetInputSceneIndex()->GetPrim(user).dataSource) {
        dirtied.emplace_back(user, HdDataSourceLocatorSet{HdDataSourceLocator()});
      }
    }
    if (!dirtied.empty()) {
      _SendPrimsDirtied(dirtied);
    }
  }
}

void HdCyclesSceneIndexFilter::_PrimsRemoved(
    const HdSceneIndexBase &sender,
    const HdSceneIndexObserver::RemovedPrimEntries &entries) {
  (void)sender;
  std::set<SdfPath> users;
  for (const auto &entry : entries) {
    for (auto it = _filterUsers.begin(); it != _filterUsers.end();) {
      if (it->first.HasPrefix(entry.primPath)) {
        users.insert(it->second.begin(), it->second.end());
        it = _filterUsers.erase(it);
      }
      else {
        ++it;
      }
    }
    for (auto it = _lightFilters.begin(); it != _lightFilters.end();) {
      it = it->first.HasPrefix(entry.primPath) ? _lightFilters.erase(it) : std::next(it);
    }
  }
  _SendPrimsRemoved(entries);
  HdSceneIndexObserver::DirtiedPrimEntries dirtied;
  for (const SdfPath &user : users) {
    if (_GetInputSceneIndex()->GetPrim(user).dataSource) {
      dirtied.emplace_back(user, HdDataSourceLocatorSet{HdDataSourceLocator()});
    }
  }
  _SendPrimsDirtied(dirtied);
}

void HdCyclesSceneIndexFilter::_PrimsDirtied(
    const HdSceneIndexBase &sender,
    const HdSceneIndexObserver::DirtiedPrimEntries &entries) {
  (void)sender;
  std::set<SdfPath> users;
  for (const auto &entry : entries) {
    _RefreshFilterDependencies(entry.primPath);
    if (entry.primPath.GetNameToken() == TfToken("__cyclesGeometryLight")) {
      users.insert(entry.primPath.GetParentPath());
    }

    for (const auto &[filter, lights] : _filterUsers) {
      if (entry.primPath.HasPrefix(filter) || filter.HasPrefix(entry.primPath)) {
        users.insert(lights.begin(), lights.end());
      }
    }
  }
  auto dirtied = entries;
  for (const SdfPath &user : users) {
    dirtied.emplace_back(user, HdDataSourceLocatorSet{HdDataSourceLocator()});
  }
  _SendPrimsDirtied(dirtied);
}

HdSceneIndexBaseRefPtr HdCyclesSceneIndexPlugin::_AppendSceneIndex(
    const HdSceneIndexBaseRefPtr &inputScene,
    const HdContainerDataSourceHandle &inputArgs) {
  // Cycles consumes mesh Rprims. Ask Hydra to tessellate USD analytic
  // shapes, preserving prim paths, bindings and change notifications.
  const auto mesh = HdRetainedTypedSampledDataSource<TfToken>::New(
      HdsiImplicitSurfaceSceneIndexTokens->toMesh);
  const auto modes = HdRetainedContainerDataSource::New(
      HdPrimTypeTokens->capsule, mesh, HdPrimTypeTokens->cone, mesh,
      HdPrimTypeTokens->cube, mesh, HdPrimTypeTokens->cylinder, mesh,
      HdPrimTypeTokens->plane, mesh, HdPrimTypeTokens->sphere, mesh);
  return HdCyclesSceneIndexFilter::New(HdsiLightLinkingSceneIndex::New(
      HdCyclesGeometryLightSceneIndex::New(
          HdsiImplicitSurfaceSceneIndex::New(inputScene, modes)), nullptr), inputArgs);
}

TF_REGISTRY_FUNCTION(TfType) {
  HdSceneIndexPluginRegistry::Define<HdCyclesSceneIndexPlugin>();
}

TF_REGISTRY_FUNCTION(HdSceneIndexPlugin) {
  // Use the callback path so Houdini need not rediscover a second plugin
  // from the same DLL while the renderer is being instantiated.
  HdSceneIndexPluginRegistry::GetInstance().RegisterSceneIndexForRenderer(
      "Cycles",
      [](const std::string &id, const HdSceneIndexBaseRefPtr &scene,
         const HdContainerDataSourceHandle &args) {
        return HdCyclesSceneIndexPlugin().AppendSceneIndex(id, scene, args);
      },
      nullptr, 0, HdSceneIndexPluginRegistry::InsertionOrderAtStart);
}

PXR_NAMESPACE_CLOSE_SCOPE
