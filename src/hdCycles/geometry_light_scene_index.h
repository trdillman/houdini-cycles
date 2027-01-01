/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <pxr/imaging/hd/filteringSceneIndex.h>
#include <set>

PXR_NAMESPACE_OPEN_SCOPE

/* Expose the light and collections of emissive gprims to Hydra's standard
 * light-linking scene index. The geometry consumes its synthetic child's
 * categories; the child itself has no renderer Sprim. */
class HdCyclesGeometryLightSceneIndex final : public HdSingleInputFilteringSceneIndexBase {
 public:
  static HdSceneIndexBaseRefPtr New(const HdSceneIndexBaseRefPtr &input);
  HdSceneIndexPrim GetPrim(const SdfPath &path) const override;
  SdfPathVector GetChildPrimPaths(const SdfPath &path) const override;

 protected:
  explicit HdCyclesGeometryLightSceneIndex(const HdSceneIndexBaseRefPtr &input);
  void _PrimsAdded(const HdSceneIndexBase &, const HdSceneIndexObserver::AddedPrimEntries &) override;
  void _PrimsRemoved(const HdSceneIndexBase &, const HdSceneIndexObserver::RemovedPrimEntries &) override;
  void _PrimsDirtied(const HdSceneIndexBase &, const HdSceneIndexObserver::DirtiedPrimEntries &) override;

 private:
  std::set<SdfPath> _lights;
};

PXR_NAMESPACE_CLOSE_SCOPE
