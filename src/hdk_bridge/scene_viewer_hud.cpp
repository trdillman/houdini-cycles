/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/scene_viewer_hud.h"

#include <cstdio>
#include <utility>

namespace ccl::houdini {

namespace {

std::string format_percent(const float fraction)
{
  float clamped = fraction;
  if (!(clamped >= 0.0f)) {
    /* Also catches NaN, which a progress query can return before the first sample lands. */
    clamped = 0.0f;
  }
  if (clamped > 1.0f) {
    clamped = 1.0f;
  }
  char buffer[16];
  std::snprintf(buffer, sizeof(buffer), "%d%%", static_cast<int>(clamped * 100.0f + 0.5f));
  return buffer;
}

std::string format_gamma(const float gamma)
{
  char buffer[32];
  std::snprintf(buffer, sizeof(buffer), "%.3g", static_cast<double>(gamma));
  return buffer;
}

}  // namespace

void SceneViewerHudStore::publish_render(const bool enabled,
                                         std::string state,
                                         std::string device,
                                         const float progress,
                                         const uint64_t update_count,
                                         const uint64_t tile_update_count,
                                         std::string message,
                                         std::string render_error)
{
  std::lock_guard<std::mutex> lock(mutex_);
  status_.enabled = enabled;
  status_.state = std::move(state);
  status_.device = std::move(device);
  status_.progress = progress;
  status_.update_count = update_count;
  status_.tile_update_count = tile_update_count;
  status_.message = std::move(message);
  status_.render_error = std::move(render_error);
}

void SceneViewerHudStore::publish_color(std::string color_status, std::string color_error)
{
  std::lock_guard<std::mutex> lock(mutex_);
  status_.color_status = std::move(color_status);
  status_.color_error = std::move(color_error);
}

void SceneViewerHudStore::clear_render()
{
  std::lock_guard<std::mutex> lock(mutex_);
  /* Field by field, and only the render half. Resetting the whole struct also wiped the
   * colour verdict, which no ROP owns: the display hook publishes it, and only while it is
   * drawing. Stopping IPR therefore erased a live OCIO failure with nothing left to restate
   * it, which is the case this surface exists for. */
  status_.state.clear();
  status_.device.clear();
  status_.progress = 0.0f;
  status_.update_count = 0;
  status_.tile_update_count = 0;
  status_.message.clear();
  status_.render_error.clear();
}

SceneViewerHudStatus SceneViewerHudStore::snapshot() const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return status_;
}

SceneViewerHudStore &global_scene_viewer_hud_store()
{
  static SceneViewerHudStore store;
  return store;
}

std::vector<std::string> format_scene_viewer_hud_lines(const SceneViewerHudStatus &status)
{
  std::vector<std::string> lines;
  if (!status.enabled) {
    return lines;
  }

  std::string headline = "Cycles";
  if (!status.state.empty()) {
    headline += "  " + status.state;
  }
  headline += "  " + format_percent(status.progress);
  lines.push_back(headline);

  if (!status.device.empty()) {
    lines.push_back(status.device);
  }

  /* Update and tile counters are the only live proof that an artist gesture reached the
   * session, which is exactly the question a stalled-looking viewport raises. */
  lines.push_back("Updates " + std::to_string(status.update_count) + "   Tiles " +
                  std::to_string(status.tile_update_count));

  if (!status.message.empty() && status.message != status.state) {
    lines.push_back(status.message);
  }
  if (!status.color_status.empty()) {
    lines.push_back(status.color_status);
  }
  if (!status.render_error.empty()) {
    lines.push_back("ERROR  " + status.render_error);
  }
  if (!status.color_error.empty()) {
    lines.push_back("COLOR  " + status.color_error);
  }
  return lines;
}

std::string describe_scene_viewer_color_state(const bool color_pass,
                                              const bool applies_transform,
                                              const bool applies_gamma,
                                              const float view_gamma,
                                              const std::string &display,
                                              const std::string &view,
                                              const std::string &display_aov)
{
  if (!color_pass) {
    /* Not a failure. Data, vector and ID passes are deliberately shown raw, and saying so is
     * what stops "colour management does nothing" being the only available reading. */
    return "Color: raw (" + (display_aov.empty() ? std::string("pass") : display_aov) +
           " is a data pass)";
  }
  if (applies_transform) {
    std::string described = "Color: OCIO " + (display.empty() ? std::string("?") : display);
    if (!view.empty()) {
      described += " / " + view;
    }
    if (applies_gamma) {
      described += "  gamma " + format_gamma(view_gamma);
    }
    return described;
  }
  if (applies_gamma) {
    return "Color: gamma " + format_gamma(view_gamma) + " only (no OCIO transform)";
  }
  return "Color: none (no transform applied)";
}

}  // namespace ccl::houdini
