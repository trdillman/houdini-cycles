/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/render_bridge.h"

#include <atomic>
#include <array>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <vector>

namespace ccl::houdini {

CameraSnapshot make_scene_viewer_camera(
    const std::array<double, 16> &camera_to_world,
    CameraProjection projection,
    double horizontal_projection_scale,
    std::string source_path);

/* Cycles starts every interactive reset at a reduced resolution (SessionParams
 * use_resolution_divider). That output tile covers the whole render extent with
 * max(1, extent / divider) pixels. Expand it with nearest-neighbour sampling to the full extent so
 * the host frame shows a coarse preview instead of a lower-left miniature of the image. The input
 * and output are tightly packed lower-left-origin RGBA floats. */
std::vector<float> expand_reduced_resolution_rgba(
    const float *rgba, int width, int height, int full_width, int full_height);

struct SceneViewerFrameSnapshot {
  bool active = false;
  int width = 0;
  int height = 0;
  IprTileRect region;
  std::string display_aov;
  std::vector<float> rgba;
  uint64_t generation = 0;
  uint64_t version = 0;
  uint64_t tile_update_count = 0;
  uint64_t camera_generation = 0;
  uint64_t rejected_stale_tile_count = 0;
};

/* Thread-safe CPU handoff between the Cycles render thread and Houdini's main-thread Scene Viewer
 * hook. OpenGL/RE objects deliberately do not cross this seam. */
class SceneViewerFrameStore {
 public:
  using CameraUpdateCallback = std::function<void(const CameraSnapshot &, int, int)>;
  using CameraErrorCallback = std::function<void(const std::string &)>;

  uint64_t claim(const std::string &owner_id);
  uint64_t begin(uint64_t ownership,
                 int image_width,
                 int image_height,
                 const IprTileRect &region,
                 const std::string &display_aov,
                 uint64_t camera_generation = 0);
  bool update(uint64_t generation,
              uint64_t camera_generation,
              const std::string &aov,
              const IprTileRect &tile,
              const float *rgba,
              size_t rgba_float_count);
  bool release(uint64_t ownership);
  bool invalidate_camera_generation(uint64_t ownership, uint64_t camera_generation);
  void set_camera_update_callback(uint64_t ownership, CameraUpdateCallback callback);
  void set_camera_error_callback(uint64_t ownership, CameraErrorCallback callback);
  bool has_camera_update_listener() const;
  uint64_t camera_update_listener_generation() const;
  bool publish_camera_update(int viewport_id,
                             const CameraSnapshot &camera,
                             int image_width,
                             int image_height);
  bool publish_camera_error(int viewport_id, const std::string &error);
  void release_camera_viewport(int viewport_id);

  SceneViewerFrameSnapshot snapshot() const;
  uint64_t tile_update_count(uint64_t generation) const;

 private:
  mutable std::mutex mutex_;
  SceneViewerFrameSnapshot frame_;
  std::string owner_id_;
  uint64_t ownership_ = 0;
  uint64_t next_ownership_ = 0;
  uint64_t next_generation_ = 0;
  uint64_t expected_camera_generation_ = 0;
  uint64_t rejected_stale_tile_count_ = 0;
  CameraUpdateCallback camera_update_callback_;
  CameraErrorCallback camera_error_callback_;
  int camera_viewport_id_ = -1;
};

/* Owns the Scene Viewer for the lifetime of one persistent IPR session. A render completion is
 * deliberately not a cancellation: Cycles may reset the same Session and begin another render
 * after a camera change. This mirrors the retained display-driver lifetime used by the Solaris
 * implementation while remaining independent of Hydra, Hgi, Houdini GL objects, and USD. */
class SceneViewerFramePublisher final {
 public:
  SceneViewerFramePublisher(SceneViewerFrameStore &store, const std::string &owner_id);
  ~SceneViewerFramePublisher();

  SceneViewerFramePublisher(const SceneViewerFramePublisher &) = delete;
  SceneViewerFramePublisher &operator=(const SceneViewerFramePublisher &) = delete;

  uint64_t begin(int image_width,
                 int image_height,
                 const IprTileRect &region,
                 const std::string &display_aov);
  bool update(uint64_t generation,
              uint64_t camera_generation,
              const std::string &aov,
              const IprTileRect &tile,
              const float *rgba,
              size_t rgba_float_count);
  bool update(const std::string &aov,
              const IprTileRect &tile,
              const float *rgba,
              size_t rgba_float_count);

  void finish();
  bool invalidate_camera_generation(uint64_t camera_generation);
  void set_camera_update_callback(SceneViewerFrameStore::CameraUpdateCallback callback);
  void set_camera_error_callback(SceneViewerFrameStore::CameraErrorCallback callback);
  bool cancel();
  uint64_t tile_update_count() const;
  uint64_t camera_generation() const;

 private:
  SceneViewerFrameStore &store_;
  std::atomic<uint64_t> ownership_{0};
  std::atomic<uint64_t> generation_{0};
  std::atomic<uint64_t> camera_generation_{0};
};

SceneViewerFrameStore &global_scene_viewer_frame_store();

}  // namespace ccl::houdini
