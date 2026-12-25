/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <cstdint>
#include <mutex>
#include <string>
#include <vector>

namespace ccl::houdini {

/* What the Scene Viewer overlay says about the running render.
 *
 * Three conditions the product already detects had nowhere to appear: an IPR update that threw
 * (a deleted light, a missing camera), a display colour transform that bailed out, and plain
 * progress. All three were written to a ROP parameter or a trace channel on a tab nobody is
 * looking at while they watch the viewport. This is the surface that shows them where the work
 * is happening. */
struct SceneViewerHudStatus {
  bool enabled = true;
  std::string state;
  std::string device;
  float progress = 0.0f;
  uint64_t update_count = 0;
  uint64_t tile_update_count = 0;
  std::string message;
  std::string render_error;
  /* Published by the display hook rather than the ROP, because only the hook knows what the
   * viewer's own colour settings resolved to for this frame. */
  std::string color_status;
  std::string color_error;
};

/* Thread-safe handoff with two independent writers: the ROP's main thread publishes the render
 * half from publish_ipr_status(), and the Scene Viewer hook publishes the colour half from its
 * own draw. Neither half clears the other. */
class SceneViewerHudStore {
 public:
  void publish_render(bool enabled,
                      std::string state,
                      std::string device,
                      float progress,
                      uint64_t update_count,
                      uint64_t tile_update_count,
                      std::string message,
                      std::string render_error);

  void publish_color(std::string color_status, std::string color_error);

  /* Clears the render half only. The artist's enable toggle and the colour half both
   * survive, because neither is this caller's to own. */
  void clear_render();

  SceneViewerHudStatus snapshot() const;

 private:
  mutable std::mutex mutex_;
  SceneViewerHudStatus status_;
};

SceneViewerHudStore &global_scene_viewer_hud_store();

/* Pure formatter, so the overlay's content is provable without a GPU, a viewport or an HDK.
 * Returns the lines top to bottom; empty when the HUD is off or has nothing to say. */
std::vector<std::string> format_scene_viewer_hud_lines(const SceneViewerHudStatus &status);

/* One-line summary of what the display colour path actually did this frame, for the HUD. This
 * is the honest answer to "the viewport colour management does not seem to do anything": it
 * names the transform when there is one and says why there is not when there is not. */
std::string describe_scene_viewer_color_state(bool color_pass,
                                              bool applies_transform,
                                              bool applies_gamma,
                                              float view_gamma,
                                              const std::string &display,
                                              const std::string &view,
                                              const std::string &display_aov);

}  // namespace ccl::houdini
