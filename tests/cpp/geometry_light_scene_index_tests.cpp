// SPDX-License-Identifier: Apache-2.0
// Houdini/OpenUSD SDK integration test, independent of renderer initialization.
#include "geometry_light_scene_index.h"
#include <pxr/imaging/hd/collectionsSchema.h>
#include <pxr/imaging/hd/lightSchema.h>
#include <pxr/imaging/hd/retainedDataSource.h>
#include <pxr/imaging/hd/retainedSceneIndex.h>
#include <pxr/imaging/hd/tokens.h>
#include <algorithm>
#include <iostream>

PXR_NAMESPACE_USING_DIRECTIVE

namespace {
class MutableLightData final : public HdContainerDataSource {
 public:
  bool enabled = true;
  HdContainerDataSourceHandle light = HdRetainedContainerDataSource::New();
  HdContainerDataSourceHandle collections = HdRetainedContainerDataSource::New();
  TfTokenVector GetNames() override
  {
    return enabled ? TfTokenVector{HdLightSchema::GetSchemaToken(), HdCollectionsSchema::GetSchemaToken()} :
                     TfTokenVector{};
  }
  HdDataSourceBaseHandle Get(const TfToken &name) override
  {
    if (!enabled) return nullptr;
    if (name == HdLightSchema::GetSchemaToken()) return light;
    if (name == HdCollectionsSchema::GetSchemaToken()) return collections;
    return nullptr;
  }
};

class Observer final : public HdSceneIndexObserver {
 public:
  AddedPrimEntries added;
  RemovedPrimEntries removed;
  DirtiedPrimEntries dirtied;
  void PrimsAdded(const HdSceneIndexBase &, const AddedPrimEntries &entries) override
  {
    added.insert(added.end(), entries.begin(), entries.end());
  }
  void PrimsRemoved(const HdSceneIndexBase &, const RemovedPrimEntries &entries) override
  {
    removed.insert(removed.end(), entries.begin(), entries.end());
  }
  void PrimsDirtied(const HdSceneIndexBase &, const DirtiedPrimEntries &entries) override
  {
    dirtied.insert(dirtied.end(), entries.begin(), entries.end());
  }
  void PrimsRenamed(const HdSceneIndexBase &, const RenamedPrimEntries &) override {}
  void Clear() { added.clear(); removed.clear(); dirtied.clear(); }
};

bool Check(bool value, const char *message)
{
  if (!value) std::cerr << "FAIL: " << message << '\n';
  return value;
}
}

int main()
{
  bool ok = true;
  const SdfPath owner("/Emitter"), child("/Emitter/__cyclesGeometryLight");
  auto data = std::make_shared<MutableLightData>();
  const auto input = HdRetainedSceneIndex::New();
  input->AddPrims({{owner, HdPrimTypeTokens->mesh, data}});
  const auto index = HdCyclesGeometryLightSceneIndex::New(input);
  Observer observer;
  index->AddObserver(HdSceneIndexObserverPtr(&observer));
  ok &= Check(index->GetPrim(child).primType == HdPrimTypeTokens->light,
              "Existing geometry light exposes a Hydra light child");
  ok &= Check(HdCollectionsSchema::GetFromParent(index->GetPrim(child).dataSource).GetContainer() ==
              data->collections, "Light child retains the actual USD collections");

  data->enabled = false;
  input->DirtyPrims({{owner, HdDataSourceLocatorSet{HdLightSchema::GetDefaultLocator()}}});
  ok &= Check(std::any_of(observer.removed.begin(), observer.removed.end(),
      [&](const auto &entry) { return entry.primPath == child; }), "API removal announces child removal");
  ok &= Check(!index->GetPrim(child).dataSource, "Removed Light API no longer exposes a child");
  ok &= Check(std::any_of(observer.dirtied.begin(), observer.dirtied.end(), [&](const auto &entry) {
      return entry.primPath == owner && entry.dirtyLocators.Contains(HdDataSourceLocator());
    }), "API removal fully invalidates the actual geometry Rprim");

  observer.Clear();
  data->enabled = true;
  input->DirtyPrims({{owner, HdDataSourceLocatorSet{HdLightSchema::GetDefaultLocator()}}});
  ok &= Check(std::any_of(observer.added.begin(), observer.added.end(), [&](const auto &entry) {
      return entry.primPath == child && entry.primType == HdPrimTypeTokens->light;
    }), "Adding Light API announces a new child light");

  observer.Clear();
  input->DirtyPrims({{owner, HdDataSourceLocatorSet{HdCollectionsSchema::GetDefaultLocator()}}});
  ok &= Check(std::any_of(observer.dirtied.begin(), observer.dirtied.end(), [&](const auto &entry) {
      return entry.primPath == child &&
             entry.dirtyLocators.Intersects(HdCollectionsSchema::GetDefaultLocator());
    }), "Editing collections invalidates the linked child");

  input->RemovePrims({owner});
  ok &= Check(!index->GetPrim(child).dataSource, "Removing geometry removes its synthetic light");
  index->RemoveObserver(HdSceneIndexObserverPtr(&observer));
  if (ok) std::cout << "Geometry-light scene-index lifecycle: PASS\n";
  return ok ? 0 : 1;
}
