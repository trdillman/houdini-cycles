/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/render_bridge.h"
#include "houdini/scene_viewer_frame_store.h"

#include <memory>
#include <string>

namespace ccl::houdini {

/* Direct Cycles IPR presentation sink. Cycles render threads write only to the CPU frame store;
 * Houdini's DM render hook owns all Scene Viewer GL resources and uploads. */
class HoudiniSceneViewerTileSink final : public IprTileSink {
 public:
  explicit HoudiniSceneViewerTileSink(std::string owner_id);
  ~HoudiniSceneViewerTileSink() override;

  uint64_t begin(int image_width,
                 int image_height,
                 const IprTileRect &region,
                 const std::vector<std::string> &aovs) override;
  void update(uint64_t render_cycle_generation,
              uint64_t camera_generation,
              const std::string &aov,
              const IprTileRect &tile,
              const float *rgba,
              size_t rgba_float_count) override;
  bool invalidate_camera_generation(uint64_t camera_generation) override;
  uint64_t camera_generation() const override;
  void end() override;
  void cancel() override;
  void set_camera_update_callback(SceneViewerFrameStore::CameraUpdateCallback callback);
  void set_camera_error_callback(SceneViewerFrameStore::CameraErrorCallback callback);

  uint64_t tile_update_count() const;

 private:
  SceneViewerFramePublisher publisher_;
};

}  // namespace ccl::houdini
