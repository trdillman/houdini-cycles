/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "cycles_bridge/interactive_policy.h"
#include "houdini/cycles_ipr_controller.h"

#include "houdini/direct_ipr_trace.h"

#include <stdexcept>
#include <utility>

namespace ccl::houdini {

CyclesIprController::CyclesIprController(BridgeFactory bridge_factory)
    : bridge_factory_(std::move(bridge_factory))
{
  if (!bridge_factory_) {
    throw std::invalid_argument("Direct Cycles IPR controller requires a bridge factory");
  }
}

CyclesIprController::~CyclesIprController()
{
  emit_direct_ipr_trace({0, 0, "ipr_controller_destruction", "begin"});
  try {
    shutdown();
  }
  catch (...) {
    /* A ROP destructor cannot turn a shutdown failure into process termination. */
  }
}

void CyclesIprController::start(const HoudiniSceneSnapshot &snapshot,
                                const DirectDeviceSelection &requested_device,
                                const std::vector<AvailableDevice> &available_devices,
                                std::shared_ptr<IprTileSink> tile_sink,
                                TileUpdateCounter tile_update_counter)
{
  shutdown();
  std::lock_guard<std::mutex> lock(state_mutex_);
  try {
    emit_direct_ipr_trace({0, 0, "ipr_start_requested", requested_device.id.c_str()});
    emit_direct_ipr_trace(
        {0, 0, "ipr_start_requested_device_type", direct_device_type_name(requested_device.type)});
    emit_direct_ipr_trace(
        {0, 0, "ipr_start_requested_device_id", requested_device.id.c_str()});
    bridge_ = bridge_factory_();
    if (!bridge_) {
      throw std::runtime_error("Direct Cycles IPR bridge factory returned no bridge");
    }
    bridge_->start_ipr(snapshot, requested_device, available_devices, tile_sink);
    std::atomic_store(&tile_sink_, std::move(tile_sink));
    active_snapshot_ = snapshot;
    active_view_width_ = snapshot.render.width;
    active_view_height_ = snapshot.render.height;
    update_count_ = 0;
    restart_count_ = 0;
    last_update_kind_ = "start";
    last_error_.clear();
    tile_update_counter_ = std::move(tile_update_counter);
    camera_requested_generation_.store(0, std::memory_order_relaxed);
    camera_applied_generation_.store(0, std::memory_order_relaxed);
    start_camera_queue_locked();
    emit_direct_ipr_trace({0, 0, "ipr_session_started", requested_device.id.c_str()});
  }
  catch (const std::exception &error) {
    last_error_ = error.what();
    tile_update_counter_ = {};
    std::atomic_store(&tile_sink_, std::shared_ptr<IprTileSink>());
    active_snapshot_.reset();
    bridge_.reset();
    throw;
  }
}

void CyclesIprController::pause()
{
  std::lock_guard<std::mutex> lock(state_mutex_);
  try {
    require_active("pause");
    bridge_->pause_ipr();
    last_error_.clear();
  }
  catch (const std::exception &error) {
    last_error_ = error.what();
    throw;
  }
}

void CyclesIprController::resume()
{
  std::lock_guard<std::mutex> lock(state_mutex_);
  try {
    require_active("resume");
    bridge_->resume_ipr();
    last_error_.clear();
  }
  catch (const std::exception &error) {
    last_error_ = error.what();
    throw;
  }
}

IprUpdateResult CyclesIprController::update(const HoudiniSceneSnapshot &snapshot,
                                             const IprUpdateKind kind)
{
  std::lock_guard<std::mutex> lock(state_mutex_);
  try {
    return update_locked(snapshot, kind);
  }
  catch (const std::exception &error) {
    last_error_ = error.what();
    throw;
  }
}

IprUpdateResult CyclesIprController::update_camera(const CameraSnapshot &camera,
                                                   const int image_width,
                                                   const int image_height)
{
  std::lock_guard<std::mutex> lock(state_mutex_);
  try {
    return update_camera_locked(camera, 0, image_width, image_height);
  }
  catch (const std::exception &error) {
    last_update_kind_ = "camera:error";
    last_error_ = error.what();
    throw;
  }
}

uint64_t CyclesIprController::enqueue_camera_update(const CameraSnapshot &camera,
                                                    const int image_width,
                                                    const int image_height)
{
  const std::shared_ptr<LatestCameraUpdateQueue> queue = std::atomic_load(&camera_queue_);
  if (!queue) {
    throw std::logic_error("Direct Cycles IPR camera queue is not active");
  }

  const uint64_t generation = queue->enqueue_camera_update(camera, image_width, image_height);
  if (generation == 0) {
    throw std::logic_error("Direct Cycles IPR camera queue is stopping");
  }
  camera_requested_generation_.store(generation, std::memory_order_release);
  const std::string detail = std::to_string(generation);
  emit_direct_ipr_trace({0, generation, "camera_update_queued", detail.c_str()});
  return generation;
}

void CyclesIprController::wait_for_camera_updates()
{
  const std::shared_ptr<LatestCameraUpdateQueue> queue = std::atomic_load(&camera_queue_);
  if (queue) {
    queue->wait_until_idle();
  }
}

void CyclesIprController::report_camera_error(const std::string &error)
{
  std::lock_guard<std::mutex> lock(state_mutex_);
  emit_direct_ipr_trace({0, 0, "camera_publish_error", error.c_str()});
  last_update_kind_ = "camera:error";
  last_error_ = error;
}

void CyclesIprController::restart(const HoudiniSceneSnapshot &snapshot,
                                  const DirectDeviceSelection &requested_device,
                                  const std::vector<AvailableDevice> &available_devices,
                                  std::shared_ptr<IprTileSink> tile_sink,
                                  TileUpdateCounter tile_update_counter)
{
  stop_camera_queue();
  std::lock_guard<std::mutex> lock(state_mutex_);
  try {
    require_active("restart");
    emit_direct_ipr_trace({0, 0, "ipr_restart_requested", requested_device.id.c_str()});
    emit_direct_ipr_trace(
        {0, 0, "ipr_restart_requested_device_type", direct_device_type_name(requested_device.type)});
    emit_direct_ipr_trace(
        {0, 0, "ipr_restart_requested_device_id", requested_device.id.c_str()});
    /* The public Restart button must carry its main-thread snapshot, exact device selection, and
     * current display/region sink. It cannot silently retain stale IPR configuration. */
    bridge_->restart_ipr(snapshot, requested_device, available_devices, tile_sink);
    std::atomic_store(&tile_sink_, std::move(tile_sink));
    active_snapshot_ = snapshot;
    active_view_width_ = snapshot.render.width;
    active_view_height_ = snapshot.render.height;
    tile_update_counter_ = std::move(tile_update_counter);
    ++restart_count_;
    last_update_kind_ = "explicit_restart";
    last_error_.clear();
    camera_requested_generation_.store(0, std::memory_order_relaxed);
    camera_applied_generation_.store(0, std::memory_order_relaxed);
    start_camera_queue_locked();
    emit_direct_ipr_trace({0, 0, "ipr_session_restarted", requested_device.id.c_str()});
  }
  catch (const std::exception &error) {
    last_error_ = error.what();
    throw;
  }
}

void CyclesIprController::cancel()
{
  stop_camera_queue();
  std::atomic_store(&tile_sink_, std::shared_ptr<IprTileSink>());
  std::lock_guard<std::mutex> lock(state_mutex_);
  try {
    emit_direct_ipr_trace({0, 0, "ipr_cancel_requested", "controller"});
    /* The per-session view state below -- the tile counter, the snapshot, the view size,
     * last_update_kind_ and last_error_ -- is cleared whether or not a bridge survives. A
     * failed start leaves no bridge, and returning early here kept that failure's
     * last_error_ and the previous session's last_update_kind_ alive, so the same failure
     * reported different status depending on which button raised it. update_count_ and
     * restart_count_ are deliberately not in that list: they are session-lifetime tallies
     * zeroed only by start(), so the ROP status keeps reporting the ended session's totals
     * on both paths until a new session begins. */
    tile_update_counter_ = {};
    active_snapshot_.reset();
    active_view_width_ = 0;
    active_view_height_ = 0;
    last_update_kind_ = "cancel";
    last_error_.clear();
    if (!bridge_) {
      return;
    }
    const BridgeState state = bridge_->state();
    if (state == BridgeState::IprRendering || state == BridgeState::IprPaused) {
      bridge_->cancel_ipr();
    }
    bridge_->reset();
    bridge_.reset();
    emit_direct_ipr_trace({0, 0, "ipr_cancel_complete", "controller"});
  }
  catch (const std::exception &error) {
    last_error_ = error.what();
    throw;
  }
}

void CyclesIprController::shutdown()
{
  /* Native cancel_ipr_session uses a synchronous Session cancellation. The tile sink is closed by
   * that path before the bridge is destroyed, so no Houdini IMG object outlives its render work. */
  cancel();
}

IprControllerStatus CyclesIprController::status() const
{
  std::lock_guard<std::mutex> lock(state_mutex_);
  IprControllerStatus value;
  value.update_count = update_count_;
  value.restart_count = restart_count_;
  value.tile_update_count = tile_update_counter_ ? tile_update_counter_() : 0;
  value.camera_requested_generation = camera_requested_generation_.load(std::memory_order_acquire);
  value.camera_applied_generation = camera_applied_generation_.load(std::memory_order_acquire);
  value.last_update_kind = last_update_kind_;
  value.last_error = last_error_;
  if (bridge_) {
    value.bridge = bridge_->ipr_status();
    if (value.last_error.empty()) {
      value.last_error = value.bridge.error;
    }
  }
  return value;
}

IprUpdateResult CyclesIprController::update_locked(const HoudiniSceneSnapshot &snapshot,
                                                    const IprUpdateKind kind)
{
  require_active("update");
  HoudiniSceneSnapshot effective = snapshot;
  /* The update kind is authoritative. A Camera update keeps every active non-camera input and
   * replaces only the camera; re-extraction must not turn harmless cook drift into a Session
   * restart. Other graph edits retain the current Scene Viewer camera. The adapter owns the live
   * viewport extent separately from the authored output resolution. */
  if (active_snapshot_ && kind == IprUpdateKind::Camera) {
    const std::optional<CameraSnapshot> camera = effective.camera;
    effective = *active_snapshot_;
    effective.camera = camera;
  }
  else if (active_snapshot_ && kind != IprUpdateKind::Device) {
    effective.render.width = active_snapshot_->render.width;
    effective.render.height = active_snapshot_->render.height;
    // Keep an interactive free view, but evaluate an authored lens on every time change.
    houdini_cycles::bridge::retain_viewer_camera(effective, *active_snapshot_);
  }
  const char *const kind_name = update_kind_name(kind);
  emit_direct_ipr_trace({0, 0, "scene_update_requested", kind_name});
  const IprUpdateResult result = bridge_->apply_ipr_update(effective, kind);
  ++update_count_;
  last_update_kind_ = std::string(update_kind_name(kind)) + ":" + update_result_name(result);
  if (result == IprUpdateResult::RestartRequired && kind == IprUpdateKind::Device) {
    /* update() has no requested-device contract. Reusing the retained Session here would make a
     * changed GPU selector appear successful while continuing on the old GPU. */
    last_update_kind_ += ":explicit_restart_required";
  }
  else if (result == IprUpdateResult::RestartRequired) {
    bridge_->restart_ipr();
    ++restart_count_;
    last_update_kind_ += ":restarted";
    emit_direct_ipr_trace({0, 0, "ipr_session_restarted", kind_name});
  }
  if (result != IprUpdateResult::Unsupported) {
    active_snapshot_ = std::move(effective);
  }
  last_error_.clear();
  emit_direct_ipr_trace({0, 0, "scene_update_applied", last_update_kind_.c_str()});
  return result;
}

IprUpdateResult CyclesIprController::update_camera_locked(const CameraSnapshot &camera,
                                                           const uint64_t generation,
                                                           const int image_width,
                                                           const int image_height)
{
  require_active("camera update");
  if (!active_snapshot_) {
    throw std::logic_error("Direct Cycles IPR camera update has no retained scene snapshot");
  }
  emit_direct_ipr_trace({0, 0, "camera_apply_requested", camera.source_path.c_str()});
  CameraSnapshot merged = camera;
  if (active_snapshot_->camera) {
    if (camera.source_path == "/obj/__cycles_scene_viewer_camera__") {
      merged.near_clip = active_snapshot_->camera->near_clip;
      merged.far_clip = active_snapshot_->camera->far_clip;
      merged.focal_distance = active_snapshot_->camera->focal_distance;
      merged.aperture_size = 0.0f;
    }
    else {
      if (camera.source_path == active_snapshot_->camera->source_path) {
        /* Locked to an authored camera, the Scene Viewer still reports the pane's own
         * projection. The pane letterboxes the camera frame rather than matching it, so that
         * angle is not this camera's. The publisher rebuilds its lens dedup key from FOCAL,
         * FSTOP and FOCUS, so an F-Stop or Focus Distance edit alone forces a publish and
         * would re-frame the render behind the artist's back, with the next full extraction
         * silently putting it back. The authored camera owns its framing; the viewport owns
         * the transform and the lens. */
        merged.projection = active_snapshot_->camera->projection;
        merged.fov_radians = active_snapshot_->camera->fov_radians;
        merged.orthographic_width = active_snapshot_->camera->orthographic_width;
      }
      if (active_snapshot_->camera->aperture_size == 0.0f) {
        merged.aperture_size = 0.0f;
      }
    }
  }
  const uint64_t apply_started = direct_ipr_monotonic_microseconds();
  const int render_width = image_width > 0 ? image_width : active_view_width_;
  const int render_height = image_height > 0 ? image_height : active_view_height_;
  const IprUpdateResult result = bridge_->apply_ipr_camera_update(
      merged, generation, render_width, render_height);
  emit_direct_ipr_trace({0,
                         generation,
                         "camera_apply_duration",
                         camera.source_path.c_str(),
                         direct_ipr_monotonic_microseconds() - apply_started});
  ++update_count_;
  last_update_kind_ = std::string("camera:") + update_result_name(result);
  if (result == IprUpdateResult::RestartRequired) {
    bridge_->restart_ipr();
    ++restart_count_;
    last_update_kind_ += ":restarted";
    emit_direct_ipr_trace({0, 0, "ipr_session_restarted", "camera"});
  }
  if (result != IprUpdateResult::Unsupported) {
    active_snapshot_->camera = std::move(merged);
    active_view_width_ = render_width;
    active_view_height_ = render_height;
  }
  last_error_.clear();
  emit_direct_ipr_trace({0, generation, "scene_update_applied", last_update_kind_.c_str()});
  return result;
}

void CyclesIprController::apply_queued_camera_update(const SequencedCameraUpdate &update)
{
  const uint64_t callback_started = direct_ipr_monotonic_microseconds();
  const uint64_t queue_wait =
      callback_started >= update.enqueued_monotonic_microseconds ?
          callback_started - update.enqueued_monotonic_microseconds :
          0;
  const std::string generation_detail = std::to_string(update.generation);
  emit_direct_ipr_trace(
      {0, update.generation, "camera_queue_wait", generation_detail.c_str(), queue_wait});
  try {
    std::lock_guard<std::mutex> lock(state_mutex_);
    update_camera_locked(
        update.camera, update.generation, update.image_width, update.image_height);
    camera_applied_generation_.store(update.generation, std::memory_order_release);
    emit_direct_ipr_trace({0,
                           update.generation,
                           "camera_update_applied",
                           generation_detail.c_str(),
                           direct_ipr_monotonic_microseconds() - callback_started});
  }
  catch (const std::exception &error) {
    std::lock_guard<std::mutex> lock(state_mutex_);
    last_update_kind_ = "camera:error";
    last_error_ = error.what();
    emit_direct_ipr_trace({0,
                           update.generation,
                           "camera_publish_error",
                           last_error_.c_str(),
                           direct_ipr_monotonic_microseconds() - callback_started});
  }
}

void CyclesIprController::start_camera_queue_locked()
{
  std::atomic_store(
      &camera_queue_,
      std::make_shared<LatestCameraUpdateQueue>(
          [this](const SequencedCameraUpdate &update) { apply_queued_camera_update(update); }));
}

void CyclesIprController::stop_camera_queue()
{
  const std::shared_ptr<LatestCameraUpdateQueue> queue =
      std::atomic_exchange(&camera_queue_, std::shared_ptr<LatestCameraUpdateQueue>());
  if (queue) {
    queue->stop();
  }
}

void CyclesIprController::require_active(const char *action) const
{
  if (!bridge_ ||
      (bridge_->state() != BridgeState::IprRendering && bridge_->state() != BridgeState::IprPaused))
  {
    throw std::logic_error(std::string("Direct Cycles IPR ") + action +
                           " requires an active IPR Session");
  }
}

const char *CyclesIprController::update_kind_name(const IprUpdateKind kind)
{
  switch (kind) {
    case IprUpdateKind::Camera:
      return "camera";
    case IprUpdateKind::Object:
      return "object";
    case IprUpdateKind::Light:
      return "light";
    case IprUpdateKind::Material:
      return "material";
    case IprUpdateKind::Geometry:
      return "geometry";
    case IprUpdateKind::Passes:
      return "passes";
    case IprUpdateKind::Device:
      return "device";
  }
  return "unknown";
}

const char *CyclesIprController::update_result_name(const IprUpdateResult result)
{
  switch (result) {
    case IprUpdateResult::Incremental:
      return "incremental";
    case IprUpdateResult::SessionPreservingRebuild:
      return "session_preserving_rebuild";
    case IprUpdateResult::RestartRequired:
      return "restart_required";
    case IprUpdateResult::Unsupported:
      return "unsupported";
  }
  return "unknown";
}

}  // namespace ccl::houdini
