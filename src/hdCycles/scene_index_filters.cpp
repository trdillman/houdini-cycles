// SPDX-License-Identifier: Apache-2.0
#include "scene_index_filters.h"

#include <pxr/imaging/hd/overlayContainerDataSource.h>
#include <pxr/imaging/hd/primvarsSchema.h>
#include <pxr/imaging/hd/retainedDataSource.h>
#include <pxr/imaging/hd/sceneIndexPluginRegistry.h>
#include <pxr/imaging/hd/tokens.h>
#include <pxr/imaging/hdsi/implicitSurfaceSceneIndex.h>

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
  _SendPrimsAdded(entries);
}

void HdCyclesSceneIndexFilter::_PrimsRemoved(
    const HdSceneIndexBase &sender,
    const HdSceneIndexObserver::RemovedPrimEntries &entries) {
  (void)sender;
  _SendPrimsRemoved(entries);
}

void HdCyclesSceneIndexFilter::_PrimsDirtied(
    const HdSceneIndexBase &sender,
    const HdSceneIndexObserver::DirtiedPrimEntries &entries) {
  (void)sender;
  _SendPrimsDirtied(entries);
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
  return HdCyclesSceneIndexFilter::New(
      HdsiImplicitSurfaceSceneIndex::New(inputScene, modes), inputArgs);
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
