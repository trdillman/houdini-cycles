/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include "util/thread.h"
#include "viewport_hud.h"

#include <atomic>
#include <cstdint>
#include <string>

#include <pxr/imaging/hd/renderDelegate.h>

PXR_NAMESPACE_OPEN_SCOPE
class Hgi;
PXR_NAMESPACE_CLOSE_SCOPE

HDCYCLES_NAMESPACE_OPEN_SCOPE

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
  HdCyclesSession(CCL_NS::Session *session_, const bool keep_nodes);
  HdCyclesSession(const CCL_NS::SessionParams &params,
                  bool allowSceneDeviceReplacement = false);
  ~HdCyclesSession() override;

  bool ReplaceOwnedSession(const CCL_NS::SessionParams &params, std::string &reason);

  void ConfigureRenderDrivers(PXR_NS::Hgi *hgi, bool displaySupported);

  bool IsDisplaySupported() const
  {
    return _displaySupported;
  }

  void SetViewportHudEnabled(bool enabled);
  bool IsViewportHudEnabled() const;
  void SetSampleTarget(int samples);
  ViewportHudState GetViewportHudState() const;

  void UpdateScene();

  void TagSceneContentChanged();

  uint64_t GetSceneContentVersion() const;

  double GetStageMetersPerUnit() const
  {
    return _stageMetersPerUnit;
  }

  void SetStageMetersPerUnit(const double stageMetersPerUnit)
  {
    _stageMetersPerUnit = stageMetersPerUnit;
  }

  // Render settings supply the active render's shutter where Hydra exposes it.
  // Camera sync is the fallback for clients without a render settings prim.
  bool SetShutterInterval(double shutterOpen, double shutterClose);
  bool SetRenderSettingsShutterInterval(const PXR_NS::SdfPath &id,
                                        bool eligible,
                                        double shutterOpen,
                                        double shutterClose);
  void GetShutterInterval(double &shutterOpen, double &shutterClose) const;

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

  void SyncAovBindings(const PXR_NS::HdRenderPassAovBindingVector &aovBindings);

  void RemoveAovBinding(PXR_NS::HdRenderBuffer *renderBuffer);

  CCL_NS::Session *session;
  bool keep_nodes;

 private:
  friend struct SceneLock;
  friend struct SessionLifecycleLock;

  void InstallRenderDrivers();

  const bool _ownCyclesSession;
  const bool _allowSceneDeviceReplacement;
  std::atomic_bool _viewportHudEnabled{true};
  std::atomic_int _sampleTarget;
  bool _sessionReplaced = false;
  bool _renderDriversConfigured = false;
  bool _displaySupported = false;
  PXR_NS::Hgi *_hgi = nullptr;
  mutable CCL_NS::thread_mutex _sessionMutex;
  double _stageMetersPerUnit = 0.01;
  mutable CCL_NS::thread_mutex _shutterMutex;
  double _shutterOpen = 0.0;
  double _shutterClose = 0.0;
  PXR_NS::SdfPath _renderSettingsShutterId;
  double _renderSettingsShutterOpen = 0.0;
  double _renderSettingsShutterClose = 0.0;
  std::atomic<uint64_t> _sceneContentVersion{0};
  PXR_NS::HdRenderPassAovBindingVector _aovBindings;
  mutable CCL_NS::thread_mutex _displayAovBindingMutex;
  PXR_NS::HdRenderPassAovBinding _displayAovBinding;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
