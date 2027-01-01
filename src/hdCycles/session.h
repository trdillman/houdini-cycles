/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include "bake.h"
#include "material_override.h"
#include "light_link_registry.h"
#include "scene/pass.h"
#include "util/thread.h"
#include "viewport_hud.h"
#include "deep.h"
#include "viewport_wireframe.h"
#include "deep_products.h"
#include "scene_sync_errors.h"

#include <atomic>
#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

#include <pxr/imaging/hd/renderDelegate.h>

PXR_NAMESPACE_OPEN_SCOPE
class Hgi;
PXR_NAMESPACE_CLOSE_SCOPE

HDCYCLES_NAMESPACE_OPEN_SCOPE

struct CyclesPassMapping {
  CCL_NS::PassType type = CCL_NS::PASS_NONE;
  CCL_NS::PassMode mode = CCL_NS::PassMode::DENOISED;
  bool includeAlbedo = false;
  bool isLightgroup = false;
  std::string lightgroup;
  bool isLpe = false;
  std::string lpe;
  std::string unoccluded;
  bool lpeHoldout = false;
  bool lpeNegated = false;
};

struct DeepRasterWindow {
  int x = 0, y = 0, width = 0, height = 0, full_width = 0, full_height = 0;
  float pixel_aspect_ratio = 1.0f;
};

inline std::string LpeUnoccludedPassName(const std::string &name)
{
  return "__hdcycles_lpe_unoccluded/" + name;
}
inline constexpr const char *kLpeHoldoutCoveragePass = "__hdcycles_lpe_holdout_coverage";
inline constexpr const char *kLpeVisibleLightsPass = "__hdcycles_lpe_visible_lights";

/* Resolve a Hydra AOV, "lightgroup:<label>", or Karma-syntax "lpe:..." source. */
bool ResolveCyclesPassMapping(const PXR_NS::TfToken &aovName, CyclesPassMapping &out);

/* Resolve an AOV binding, falling back to aovSettings["sourceName"] (and sourceType="lpe"). */
bool ResolveAovBindingPassMapping(const PXR_NS::HdRenderPassAovBinding &aovBinding,
                                  CyclesPassMapping &out);

struct SceneLock {
  SceneLock(const PXR_NS::HdRenderParam *renderParam);
  ~SceneLock();

  CCL_NS::Scene *scene;

 private:
  const HdCyclesSession *renderSession;
  CCL_NS::thread_scoped_lock sessionLock;
  CCL_NS::thread_scoped_lock sceneLock;
};

struct SessionLifecycleLock {
  SessionLifecycleLock(const PXR_NS::HdRenderParam *renderParam);
  ~SessionLifecycleLock();

  CCL_NS::Session *session;

 private:
  const HdCyclesSession *renderSession;
  CCL_NS::thread_scoped_lock sessionLock;
};

class HdCyclesSession final : public PXR_NS::HdRenderParam {
 public:
  hdcycles::SceneSyncErrors sceneSyncErrors;
  HdCyclesSession(CCL_NS::Session *session_, const bool keep_nodes);
  HdCyclesSession(const CCL_NS::SessionParams &params,
                  bool allowSceneDeviceReplacement = false);
  ~HdCyclesSession() override;

  bool ReplaceOwnedSession(const CCL_NS::SessionParams &params, std::string &reason);
  // Zero denotes an externally borrowed Session whose allocation we do not own.
  uint64_t GetSessionGeneration() const { return _sessionGeneration.load(); }
  bool OwnsCyclesSession() const { return _ownCyclesSession; }

  void ConfigureRenderDrivers(PXR_NS::Hgi *hgi, bool displaySupported);

  bool IsDisplaySupported() const
  {
    return _displaySupported;
  }

  void SetViewportHudEnabled(bool enabled);
  bool IsViewportHudEnabled() const;
  void SetSampleTarget(int samples);
  ViewportHudState GetViewportHudState() const;

  std::shared_ptr<ViewportWireframeStore> GetViewportWireframeStore() const
  {
    return _viewportWireframe;
  }

  void UpdateScene();

  void TagSceneContentChanged();

  uint64_t GetSceneContentVersion() const;

  BakeSettings GetBakeSettings() const
  {
    const CCL_NS::thread_scoped_lock lock(_bakeMutex);
    return _bakeSettings;
  }
  void SetBakeSettings(const BakeSettings &settings)
  {
    const CCL_NS::thread_scoped_lock lock(_bakeMutex);
    _bakeSettings = settings;
  }
  std::atomic_int bakeNormalSpace{0};

  double GetStageMetersPerUnit() const
  {
    return _stageMetersPerUnit;
  }

  void SetStageMetersPerUnit(const double stageMetersPerUnit)
  {
    _stageMetersPerUnit = stageMetersPerUnit;
  }

  // Only the executing render pass selects the active camera. Sprim sync
  // order is unrelated to camera selection and can race mesh sampling.
  bool SetShutterInterval(double shutterOpen, double shutterClose)
  {
    const CCL_NS::thread_scoped_lock lock(_shutterMutex);
    const bool changed = _shutterOpen != shutterOpen || _shutterClose != shutterClose;
    _shutterOpen = shutterOpen;
    _shutterClose = shutterClose;
    return changed;
  }

  void GetShutterInterval(double &shutterOpen, double &shutterClose) const
  {
    const CCL_NS::thread_scoped_lock lock(_shutterMutex);
    shutterOpen = _shutterOpen;
    shutterClose = _shutterClose;
  }

  void TagMeshMotionChanged() { ++_meshMotionVersion; }
  bool SetMeshMidpointMode(bool enabled)
  {
    const CCL_NS::thread_scoped_lock lock(_shutterMutex);
    const bool changed = _meshMidpoint != enabled;
    _meshMidpoint = enabled;
    return changed;
  }
  uint64_t GetMeshMotionVersion() const { return _meshMotionVersion.load(); }

  CCL_NS::thread_scoped_lock LockDisplayAovBinding() const
  {
    return CCL_NS::thread_scoped_lock(_displayAovBindingMutex);
  }

  const PXR_NS::HdRenderPassAovBinding &GetDisplayAovBindingLocked() const
  {
    return _displayAovBinding;
  }

  void SetDisplayAovBinding(const PXR_NS::HdRenderPassAovBinding &aovBinding)
  {
    const CCL_NS::thread_scoped_lock lock(_displayAovBindingMutex);
    _displayAovBinding = aovBinding;
  }

  const PXR_NS::HdRenderPassAovBindingVector &GetAovBindings() const
  {
    return _aovBindings;
  }

  const std::string &GetAovBindingsError() const { return _aovBindingsError; }

  bool SetDenoiseAovs(std::vector<std::string> names);
  std::vector<std::string> GetDenoiseAovs() const;
  std::string GetAovPassName(const std::string &name) const;
  std::atomic<bool> denoiseAovsChanged{false};

  void SyncAovBindings(const PXR_NS::HdRenderPassAovBindingVector &aovBindings);

  void RemoveAovBinding(PXR_NS::HdRenderBuffer *renderBuffer);

  // Called by the render pass under the lifecycle lock, before starting work.
  bool PrepareCheckpoint(const std::string &path,
                         const std::string &identity,
                         bool resume,
                         double interval,
                         int maxPayloadMb,
                         const std::string &productIdentity = {});
  void SetDeepOutput(const DeepOutput &output);
  bool SetDeepProducts(const std::vector<DeepRenderProduct> &products);
  std::vector<DeepRenderProduct> GetDeepProducts() const;
  // Caller owns SessionLifecycleLock; takes only the scene mutex internally.
  bool ActivateDeepOutputLocked(const DeepOutput &output);
  bool DeepProductsNeedRender(uint64_t sceneVersion, unsigned settingsVersion,
                              const std::string &batchIdentity) const;
  void MarkDeepProductsRendered(uint64_t sceneVersion, unsigned settingsVersion,
                                const std::string &batchIdentity);
  uint64_t GetDeepBatchExecutionCount() const;
  bool IsRenderingDeepProducts() const { return _renderingDeepProducts.load(); }
  void SetRenderingDeepProducts(bool value) { _renderingDeepProducts.store(value); }


  DeepOutput GetDeepOutput() const;
  void SetDeepRasterWindow(const DeepRasterWindow &window);
  DeepRasterWindow GetDeepRasterWindow() const;
  std::string GetDeepSampleCountPass() const { return _deepSampleCountPass; }
  std::string GetDeepBeautyPass() const { return _deepBeautyPass; }

  CCL_NS::Session *session;
  bool keep_nodes;
  MaterialOverrideState materialOverride;
  LightLinkRegistry lightLinks;

 private:
  friend struct SceneLock;
  friend struct SessionLifecycleLock;

  void InstallRenderDrivers();

  const bool _ownCyclesSession;
  const bool _allowSceneDeviceReplacement;
  std::atomic<uint64_t> _sessionGeneration{0};
  std::atomic_bool _viewportHudEnabled{true};
  std::shared_ptr<ViewportWireframeStore> _viewportWireframe = std::make_shared<ViewportWireframeStore>();
  std::atomic_int _sampleTarget;
  bool _sessionReplaced = false;
  bool _renderDriversConfigured = false;
  bool _displaySupported = false;
  PXR_NS::Hgi *_hgi = nullptr;
  mutable CCL_NS::thread_mutex _sessionMutex;
  double _stageMetersPerUnit = 0.01;
  mutable CCL_NS::thread_mutex _shutterMutex;
  std::atomic<uint64_t> _meshMotionVersion{0};
  double _shutterOpen = 0.0;
  double _shutterClose = 0.0;
  bool _meshMidpoint = false;
  std::atomic<uint64_t> _sceneContentVersion{0};
  std::atomic_bool _oslRaytraceWarned{false};
  std::string _aovBindingsError;
  mutable CCL_NS::thread_mutex _aovSourcesMutex;
  std::unordered_map<std::string, std::string> _aovPassNames;
  std::vector<std::string> _denoiseAovs;
  PXR_NS::HdRenderPassAovBindingVector _aovBindings;
  mutable CCL_NS::thread_mutex _displayAovBindingMutex;
  PXR_NS::HdRenderPassAovBinding _displayAovBinding;
  std::string _checkpointConfiguration;
  mutable CCL_NS::thread_mutex _deepMutex;
  bool SetDeepOutputUnderSceneLock(const DeepOutput &output, bool notifyContentChanged);
  mutable CCL_NS::thread_mutex _bakeMutex;
  BakeSettings _bakeSettings;
  DeepOutput _deepOutput;
  std::vector<DeepRenderProduct> _deepProducts;
  std::atomic<bool> _renderingDeepProducts{false};
  uint64_t _deepProductsVersion = 0;
  uint64_t _renderedDeepProductsVersion = 0;
  uint64_t _renderedDeepSceneVersion = 0;
  unsigned _renderedDeepSettingsVersion = 0;
  std::string _renderedDeepBatchIdentity;
  uint64_t _deepBatchExecutionCount = 0;

  DeepRasterWindow _deepRasterWindow;
  std::string _deepSampleCountPass;
  std::string _deepBeautyPass;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
