/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/latest_camera_update_queue.h"
#include "houdini/render_bridge.h"

#include <atomic>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

namespace ccl::houdini {

struct IprControllerStatus {
  IprStatus bridge;
  uint64_t update_count = 0;
  uint64_t restart_count = 0;
  uint64_t tile_update_count = 0;
  uint64_t camera_requested_generation = 0;
  uint64_t camera_applied_generation = 0;
  std::string last_update_kind;
  std::string last_error;
};

/* Decides whether a worker-side IPR failure earns a fresh node error badge. It lives here, in
 * the runtime-free contract layer, so the three rules it encodes stay executable without an
 * HDK: badge each distinct message once; never badge one the failing action's own catch
 * already reported; never restack across the Render Setup's repeated status polls. */
class IprErrorBadgeTracker final {
 public:
  /* Call once per published status, with the error the action catch already reported. */
  bool observe(const std::string &last_error, const std::string &action_error)
  {
    const bool badge = !last_error.empty() && last_error != action_error &&
                       last_error != badged_error_;
    badged_error_ = last_error;
    return badge;
  }

  const std::string &badged_error() const
  {
    return badged_error_;
  }

  /* Call wherever the node's errors are cleared out from under the tracker. The badge is
   * gone from the node but the error may still be live, and without this the next publish
   * would suppress it as already badged, leaving a failing session with a clean node. */
  void forget()
  {
    badged_error_.clear();
  }

 private:
  std::string badged_error_;
};

/* Owns exactly one persistent IPR bridge for a ROP node. Methods are called by ROP parameter
 * callbacks and the native Scene Viewer camera hook on Houdini's main thread. Render threads
 * communicate only with IprTileSink; this controller never exposes OP/HOM objects to them. */
class CyclesIprController final {
 public:
  using BridgeFactory = std::function<std::unique_ptr<HoudiniRenderBridge>()>;
  using TileUpdateCounter = std::function<uint64_t()>;

  explicit CyclesIprController(BridgeFactory bridge_factory);
  ~CyclesIprController();

  void start(const HoudiniSceneSnapshot &snapshot,
             const DirectDeviceSelection &requested_device,
             const std::vector<AvailableDevice> &available_devices,
             std::shared_ptr<IprTileSink> tile_sink,
             TileUpdateCounter tile_update_counter = {});
  void pause();
  void resume();
  IprUpdateResult update(const HoudiniSceneSnapshot &snapshot, IprUpdateKind kind);
  IprUpdateResult update_camera(const CameraSnapshot &camera,
                                int image_width = 0,
                                int image_height = 0);
  uint64_t enqueue_camera_update(const CameraSnapshot &camera,
                                 int image_width = 0,
                                 int image_height = 0);
  void wait_for_camera_updates();
  void report_camera_error(const std::string &error);
  void restart(const HoudiniSceneSnapshot &snapshot,
               const DirectDeviceSelection &requested_device,
               const std::vector<AvailableDevice> &available_devices,
               std::shared_ptr<IprTileSink> tile_sink,
               TileUpdateCounter tile_update_counter = {});
  void cancel();
  void shutdown();

  IprControllerStatus status() const;

 private:
  void require_active(const char *action) const;
  IprUpdateResult update_locked(const HoudiniSceneSnapshot &snapshot, IprUpdateKind kind);
  IprUpdateResult update_camera_locked(const CameraSnapshot &camera,
                                       uint64_t generation,
                                       int image_width,
                                       int image_height);
  void apply_queued_camera_update(const SequencedCameraUpdate &update);
  void start_camera_queue_locked();
  void stop_camera_queue();
  static const char *update_kind_name(IprUpdateKind kind);
  static const char *update_result_name(IprUpdateResult result);

  BridgeFactory bridge_factory_;
  std::unique_ptr<HoudiniRenderBridge> bridge_;
  uint64_t update_count_ = 0;
  uint64_t restart_count_ = 0;
  std::string last_update_kind_;
  std::string last_error_;
  TileUpdateCounter tile_update_counter_;
  std::shared_ptr<IprTileSink> tile_sink_;
  std::optional<HoudiniSceneSnapshot> active_snapshot_;
  int active_view_width_ = 0;
  int active_view_height_ = 0;
  std::shared_ptr<LatestCameraUpdateQueue> camera_queue_;
  std::atomic<uint64_t> camera_requested_generation_{0};
  std::atomic<uint64_t> camera_applied_generation_{0};
  mutable std::mutex state_mutex_;
};

}  // namespace ccl::houdini
