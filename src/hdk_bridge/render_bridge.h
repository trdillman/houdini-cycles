/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/device_policy.h"
#include "houdini/scene_snapshot.h"

#include <memory>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace ccl::houdini {

enum class BridgeState {
  Empty,
  Ready,
  Rendering,
  IprRendering,
  IprPaused,
  Failed,
};

/* All tile coordinates use Cycles' lower-left image origin. Pixel data is tightly packed,
 * row-major float RGBA, with four floats per pixel, including for one- and three-channel AOVs. */
struct IprTileRect {
  int x = 0;
  int y = 0;
  int width = 0;
  int height = 0;
};

/* This deliberately contains no Houdini IMG headers. The ROP layer owns adapting it to Houdini
 * tile devices or MPlay, while the native adapter owns reading Cycles output tiles. */
class IprTileSink {
 public:
  virtual ~IprTileSink() = default;
  virtual uint64_t begin(int image_width,
                         int image_height,
                         const IprTileRect &region,
                         const std::vector<std::string> &aovs) = 0;
  virtual void update(uint64_t render_cycle_generation,
                      uint64_t camera_generation,
                      const std::string &aov,
                      const IprTileRect &tile,
                      const float *rgba,
                      size_t rgba_float_count) = 0;
  virtual bool invalidate_camera_generation(uint64_t)
  {
    return true;
  }
  virtual uint64_t camera_generation() const
  {
    return 0;
  }
  virtual void end() = 0;
  virtual void cancel() = 0;
};

enum class IprUpdateKind {
  Camera,
  Object,
  Light,
  Material,
  Geometry,
  Passes,
  Device,
};

enum class IprUpdateResult {
  Incremental,
  SessionPreservingRebuild,
  RestartRequired,
  Unsupported,
};

struct IprUpdateCounters {
  uint64_t incremental_updates = 0;
  uint64_t session_preserving_rebuilds = 0;
  uint64_t restart_required_updates = 0;
  uint64_t unsupported_updates = 0;
};

struct IprStatus {
  BridgeState state = BridgeState::Empty;
  float progress = 0.0f;
  uint64_t session_identity = 0;
  AvailableDevice device;
  IprUpdateCounters counters;
  std::string message;
  std::string error;
};

class CyclesSceneSessionAdapter {
 public:
  virtual ~CyclesSceneSessionAdapter() = default;

  virtual void create_scene_and_session(const HoudiniSceneSnapshot &snapshot,
                                        const AvailableDevice &device) = 0;
  virtual void update_scene(const HoudiniSceneSnapshot &snapshot) = 0;
  virtual void reset_session() = 0;
  virtual void render_session() = 0;
  virtual void cancel_session() = 0;
  virtual void wait_for_session() = 0;
  virtual AvailableDevice active_device() const = 0;

  /* IPR is intentionally separate from final-render methods above: it may retain a Session and
   * must never silently use the final-render recreate-on-update path. */
  virtual void start_ipr_session(const HoudiniSceneSnapshot &,
                                 const AvailableDevice &,
                                 std::shared_ptr<IprTileSink>)
  {
    throw std::logic_error("Direct Cycles adapter does not support persistent IPR");
  }
  virtual void pause_ipr_session()
  {
    throw std::logic_error("Direct Cycles adapter does not support persistent IPR");
  }
  virtual void resume_ipr_session()
  {
    throw std::logic_error("Direct Cycles adapter does not support persistent IPR");
  }
  virtual IprUpdateResult apply_ipr_scene_update(const HoudiniSceneSnapshot &,
                                                  IprUpdateKind)
  {
    return IprUpdateResult::Unsupported;
  }
  virtual IprUpdateResult apply_ipr_camera_update(const CameraSnapshot &, uint64_t, int, int)
  {
    return IprUpdateResult::Unsupported;
  }
  virtual void restart_ipr_session(const HoudiniSceneSnapshot &)
  {
    throw std::logic_error("Direct Cycles adapter does not support persistent IPR");
  }
  virtual void cancel_ipr_session()
  {
    throw std::logic_error("Direct Cycles adapter does not support persistent IPR");
  }
  virtual float ipr_progress_fraction() const
  {
    return 0.0f;
  }
  virtual std::string ipr_status_text() const
  {
    return {};
  }
  virtual std::string ipr_error_text() const
  {
    return {};
  }
  virtual uint64_t ipr_session_identity() const
  {
    return 0;
  }
};

class HoudiniRenderBridge {
 public:
  explicit HoudiniRenderBridge(std::unique_ptr<CyclesSceneSessionAdapter> adapter);

  void create(const HoudiniSceneSnapshot &snapshot,
              const DirectDeviceSelection &requested_device,
              const std::vector<AvailableDevice> &available_devices);
  void update(const HoudiniSceneSnapshot &snapshot);
  void reset();
  void render();
  void cancel();
  void wait();

  void start_ipr(const HoudiniSceneSnapshot &snapshot,
                 const DirectDeviceSelection &requested_device,
                 const std::vector<AvailableDevice> &available_devices,
                 std::shared_ptr<IprTileSink> tile_sink);
  void pause_ipr();
  void resume_ipr();
  IprUpdateResult apply_ipr_update(const HoudiniSceneSnapshot &snapshot, IprUpdateKind kind);
  IprUpdateResult apply_ipr_camera_update(const CameraSnapshot &camera,
                                          uint64_t generation,
                                          int image_width,
                                          int image_height);
  void restart_ipr();
  void restart_ipr(const HoudiniSceneSnapshot &snapshot,
                   const DirectDeviceSelection &requested_device,
                   const std::vector<AvailableDevice> &available_devices,
                   std::shared_ptr<IprTileSink> tile_sink);
  void cancel_ipr();
  IprStatus ipr_status() const;

  BridgeState state() const;
  AvailableDevice active_device() const;

 private:
  std::unique_ptr<CyclesSceneSessionAdapter> adapter_;
  HoudiniSceneSnapshot snapshot_;
  std::optional<HoudiniSceneSnapshot> pending_ipr_snapshot_;
  AvailableDevice ipr_device_;
  std::shared_ptr<IprTileSink> ipr_tile_sink_;
  BridgeState state_ = BridgeState::Empty;
  IprUpdateCounters ipr_counters_;
};

}  // namespace ccl::houdini
