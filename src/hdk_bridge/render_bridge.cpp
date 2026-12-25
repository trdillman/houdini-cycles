/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/render_bridge.h"

#include <stdexcept>
#include <utility>

namespace ccl::houdini {

HoudiniRenderBridge::HoudiniRenderBridge(std::unique_ptr<CyclesSceneSessionAdapter> adapter)
    : adapter_(std::move(adapter))
{
  if (!adapter_) {
    throw std::invalid_argument("Direct Cycles bridge requires a Scene/Session adapter");
  }
}

void HoudiniRenderBridge::create(const HoudiniSceneSnapshot &snapshot,
                                 const DirectDeviceSelection &requested_device,
                                 const std::vector<AvailableDevice> &available_devices)
{
  if (state_ != BridgeState::Empty) {
    throw std::logic_error("Direct Cycles bridge must be reset before create");
  }
  snapshot.validate();
  const AvailableDevice selected = select_exact_device(requested_device, available_devices);
  try {
    adapter_->create_scene_and_session(snapshot, selected);
    const AvailableDevice reported = adapter_->active_device();
    if (reported.type != selected.type || reported.id != selected.id) {
      throw std::runtime_error("Direct Cycles active device does not match the requested device");
    }
  }
  catch (...) {
    adapter_->reset_session();
    snapshot_ = {};
    state_ = BridgeState::Empty;
    throw;
  }

  snapshot_ = snapshot;
  state_ = BridgeState::Ready;
}

void HoudiniRenderBridge::update(const HoudiniSceneSnapshot &snapshot)
{
  if (state_ != BridgeState::Ready) {
    throw std::logic_error("Direct Cycles scene updates require a ready bridge");
  }
  snapshot.validate();
  adapter_->update_scene(snapshot);
  snapshot_ = snapshot;
}

void HoudiniRenderBridge::reset()
{
  if (state_ == BridgeState::IprRendering || state_ == BridgeState::IprPaused) {
    adapter_->cancel_ipr_session();
  }
  adapter_->reset_session();
  snapshot_ = {};
  pending_ipr_snapshot_.reset();
  ipr_tile_sink_.reset();
  ipr_device_ = {};
  state_ = BridgeState::Empty;
  ipr_counters_ = {};
}

void HoudiniRenderBridge::render()
{
  if (state_ != BridgeState::Ready) {
    throw std::logic_error("Direct Cycles render requires a ready bridge");
  }
  adapter_->render_session();
  state_ = BridgeState::Rendering;
}

void HoudiniRenderBridge::cancel()
{
  if (state_ == BridgeState::Rendering) {
    adapter_->cancel_session();
  }
}

void HoudiniRenderBridge::wait()
{
  if (state_ == BridgeState::Rendering) {
    adapter_->wait_for_session();
    state_ = BridgeState::Ready;
  }
}

BridgeState HoudiniRenderBridge::state() const
{
  return state_;
}

AvailableDevice HoudiniRenderBridge::active_device() const
{
  if (state_ == BridgeState::Empty) {
    throw std::logic_error("Direct Cycles bridge has no active device");
  }
  return adapter_->active_device();
}

void HoudiniRenderBridge::start_ipr(const HoudiniSceneSnapshot &snapshot,
                                    const DirectDeviceSelection &requested_device,
                                    const std::vector<AvailableDevice> &available_devices,
                                    std::shared_ptr<IprTileSink> tile_sink)
{
  if (state_ != BridgeState::Empty) {
    throw std::logic_error("Direct Cycles IPR must be reset before Session creation");
  }
  snapshot.validate();
  const AvailableDevice selected = select_exact_device(requested_device, available_devices);
  try {
    adapter_->start_ipr_session(snapshot, selected, tile_sink);
    const AvailableDevice reported = adapter_->active_device();
    if (reported.type != selected.type || reported.id != selected.id) {
      throw std::runtime_error("Direct Cycles IPR active device does not match the requested device");
    }
    if (adapter_->ipr_session_identity() == 0) {
      throw std::runtime_error("Direct Cycles IPR did not report a persistent Session identity");
    }
  }
  catch (...) {
    adapter_->reset_session();
    snapshot_ = {};
    state_ = BridgeState::Empty;
    throw;
  }

  snapshot_ = snapshot;
  pending_ipr_snapshot_.reset();
  ipr_device_ = selected;
  ipr_tile_sink_ = std::move(tile_sink);
  ipr_counters_ = {};
  state_ = BridgeState::IprRendering;
}

void HoudiniRenderBridge::pause_ipr()
{
  if (state_ != BridgeState::IprRendering) {
    throw std::logic_error("Direct Cycles IPR pause requires a rendering IPR Session");
  }
  adapter_->pause_ipr_session();
  state_ = BridgeState::IprPaused;
}

void HoudiniRenderBridge::resume_ipr()
{
  if (state_ != BridgeState::IprPaused) {
    throw std::logic_error("Direct Cycles IPR resume requires a paused IPR Session");
  }
  adapter_->resume_ipr_session();
  state_ = BridgeState::IprRendering;
}

IprUpdateResult HoudiniRenderBridge::apply_ipr_update(const HoudiniSceneSnapshot &snapshot,
                                                       const IprUpdateKind kind)
{
  if (state_ != BridgeState::IprRendering && state_ != BridgeState::IprPaused) {
    throw std::logic_error("Direct Cycles IPR updates require an active IPR Session");
  }
  snapshot.validate(kind != IprUpdateKind::Device);
  const IprUpdateResult result = adapter_->apply_ipr_scene_update(snapshot, kind);
  switch (result) {
    case IprUpdateResult::Incremental:
      ++ipr_counters_.incremental_updates;
      snapshot_ = snapshot;
      break;
    case IprUpdateResult::SessionPreservingRebuild:
      ++ipr_counters_.session_preserving_rebuilds;
      snapshot_ = snapshot;
      break;
    case IprUpdateResult::RestartRequired:
      ++ipr_counters_.restart_required_updates;
      pending_ipr_snapshot_ = snapshot;
      break;
    case IprUpdateResult::Unsupported:
      ++ipr_counters_.unsupported_updates;
      break;
  }
  return result;
}

IprUpdateResult HoudiniRenderBridge::apply_ipr_camera_update(const CameraSnapshot &camera,
                                                             const uint64_t generation,
                                                             const int image_width,
                                                             const int image_height)
{
  if (state_ != BridgeState::IprRendering && state_ != BridgeState::IprPaused) {
    throw std::logic_error("Direct Cycles camera update requires an active IPR Session");
  }
  const IprUpdateResult result = adapter_->apply_ipr_camera_update(
      camera, generation, image_width, image_height);
  switch (result) {
    case IprUpdateResult::Incremental:
      ++ipr_counters_.incremental_updates;
      snapshot_.camera = camera;
      if (image_width > 0) {
        snapshot_.render.width = image_width;
      }
      if (image_height > 0) {
        snapshot_.render.height = image_height;
      }
      break;
    case IprUpdateResult::SessionPreservingRebuild:
      ++ipr_counters_.session_preserving_rebuilds;
      snapshot_.camera = camera;
      break;
    case IprUpdateResult::RestartRequired: {
      ++ipr_counters_.restart_required_updates;
      HoudiniSceneSnapshot pending = snapshot_;
      pending.camera = camera;
      pending_ipr_snapshot_ = std::move(pending);
      break;
    }
    case IprUpdateResult::Unsupported:
      ++ipr_counters_.unsupported_updates;
      break;
  }
  return result;
}

void HoudiniRenderBridge::restart_ipr()
{
  if (state_ != BridgeState::IprRendering && state_ != BridgeState::IprPaused) {
    throw std::logic_error("Direct Cycles IPR restart requires an active IPR Session");
  }
  const HoudiniSceneSnapshot &restart_snapshot =
      pending_ipr_snapshot_ ? *pending_ipr_snapshot_ : snapshot_;
  try {
    adapter_->restart_ipr_session(restart_snapshot);
  }
  catch (...) {
    /* Native restart is destructive after its synchronous cancel/wait boundary. If recreation
     * fails, the old Session no longer exists, so advertising an active bridge would make status
     * publication call active_device() on an empty adapter and obscure the original error. */
    try {
      adapter_->reset_session();
    }
    catch (...) {
      /* Preserve the restart failure while still clearing bridge-owned truth below. */
    }
    snapshot_ = {};
    pending_ipr_snapshot_.reset();
    ipr_tile_sink_.reset();
    ipr_device_ = {};
    state_ = BridgeState::Empty;
    throw;
  }
  snapshot_ = restart_snapshot;
  pending_ipr_snapshot_.reset();
}

void HoudiniRenderBridge::restart_ipr(const HoudiniSceneSnapshot &snapshot,
                                      const DirectDeviceSelection &requested_device,
                                      const std::vector<AvailableDevice> &available_devices,
                                      std::shared_ptr<IprTileSink> tile_sink)
{
  if (state_ != BridgeState::IprRendering && state_ != BridgeState::IprPaused) {
    throw std::logic_error("Direct Cycles explicit IPR restart requires an active IPR Session");
  }
  snapshot.validate();
  /* A ROP restart is intentionally a fresh Session so changed device, passes, region, or scene
   * extraction cannot be mislabeled as an in-place update. */
  adapter_->cancel_ipr_session();
  adapter_->reset_session();
  snapshot_ = {};
  pending_ipr_snapshot_.reset();
  ipr_tile_sink_.reset();
  ipr_device_ = {};
  state_ = BridgeState::Empty;
  start_ipr(snapshot, requested_device, available_devices, std::move(tile_sink));
}

void HoudiniRenderBridge::cancel_ipr()
{
  if (state_ != BridgeState::IprRendering && state_ != BridgeState::IprPaused) {
    throw std::logic_error("Direct Cycles IPR cancel requires an active IPR Session");
  }
  adapter_->cancel_ipr_session();
  adapter_->reset_session();
  snapshot_ = {};
  pending_ipr_snapshot_.reset();
  ipr_tile_sink_.reset();
  ipr_device_ = {};
  state_ = BridgeState::Empty;
}

IprStatus HoudiniRenderBridge::ipr_status() const
{
  IprStatus status;
  status.state = state_;
  status.counters = ipr_counters_;
  if (state_ != BridgeState::Empty) {
    status.device = adapter_->active_device();
  }
  if (state_ == BridgeState::IprRendering || state_ == BridgeState::IprPaused) {
    status.progress = adapter_->ipr_progress_fraction();
    status.session_identity = adapter_->ipr_session_identity();
    status.message = adapter_->ipr_status_text();
    status.error = adapter_->ipr_error_text();
    if (!status.error.empty()) {
      status.state = BridgeState::Failed;
      status.message = status.error;
    }
  }
  return status;
}

}  // namespace ccl::houdini
