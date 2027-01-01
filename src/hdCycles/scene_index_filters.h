// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <pxr/imaging/hd/filteringSceneIndex.h>
#include <pxr/imaging/hd/sceneIndexPlugin.h>
#include <pxr/base/tf/token.h>
#include <map>
#include <set>

PXR_NAMESPACE_OPEN_SCOPE

// Hydra 2 Scene Index filter for Cycles-for-Houdini (OpenUSD 25.05 / Houdini 21.0.440).
// Normalizes nested PointInstancer primvars, OpenVDB velocity/step-rate attributes,
// multi-segment motion sample windows, and Cycles camera/light schema attributes
// before prims reach HdCyclesDelegate.
class HdCyclesSceneIndexFilter : public HdSingleInputFilteringSceneIndexBase {
 public:
  static HdSceneIndexBaseRefPtr New(
      const HdSceneIndexBaseRefPtr &inputSceneIndex,
      const HdContainerDataSourceHandle &inputArgs);

  HdSceneIndexPrim GetPrim(const SdfPath &primPath) const override;
  SdfPathVector GetChildPrimPaths(const SdfPath &primPath) const override;

 protected:
  HdCyclesSceneIndexFilter(const HdSceneIndexBaseRefPtr &inputSceneIndex,
                           const HdContainerDataSourceHandle &inputArgs);

  void _PrimsAdded(const HdSceneIndexBase &sender,
                   const HdSceneIndexObserver::AddedPrimEntries &entries) override;
  void _PrimsRemoved(const HdSceneIndexBase &sender,
                     const HdSceneIndexObserver::RemovedPrimEntries &entries) override;
  void _PrimsDirtied(const HdSceneIndexBase &sender,
                     const HdSceneIndexObserver::DirtiedPrimEntries &entries) override;

 private:
  void _RefreshFilterDependencies(const SdfPath &light);
  std::map<SdfPath, std::set<SdfPath>> _filterUsers;
  std::map<SdfPath, SdfPathVector> _lightFilters;
};

class HdCyclesSceneIndexPlugin : public HdSceneIndexPlugin {
 public:
  HdCyclesSceneIndexPlugin() = default;

 protected:
  HdSceneIndexBaseRefPtr _AppendSceneIndex(
      const HdSceneIndexBaseRefPtr &inputScene,
      const HdContainerDataSourceHandle &inputArgs) override;
};

PXR_NAMESPACE_CLOSE_SCOPE
