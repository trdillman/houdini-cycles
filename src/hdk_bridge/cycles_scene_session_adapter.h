/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/render_bridge.h"

#include <array>
#include <map>
#include <memory>
#include <string>
#include <vector>

namespace ccl {
class Scene;
}

namespace ccl::houdini {

namespace testing {

/* Sort four native Cycles ID/coverage pairs into the two standard depth-two layers. */
std::array<float, 8> sort_cryptomatte_depth_two_pixel(std::array<float, 8> values);

/* Which of the given AOVs the EXR writer stores as half, one entry per AOV in order. */
std::vector<bool> aov_outputs_written_as_half(const std::vector<std::string> &aovs,
                                              const std::vector<AovOutputSnapshot> &overrides);

/* Build standard Cryptomatte EXR attributes from the actual native Cycles scene identities. */
std::map<std::string, std::string> cryptomatte_exr_metadata(
    ::ccl::Scene *scene, const HoudiniSceneSnapshot &snapshot);

/* Builds only native material, geometry, and object nodes into a caller-owned Scene. */
void populate_cycles_scene_geometry(::ccl::Scene *scene, const HoudiniSceneSnapshot &snapshot);

/* Replaces direct geometry/object nodes while preserving native light nodes in the Scene. */
void rebuild_cycles_scene_geometry(::ccl::Scene *scene, const HoudiniSceneSnapshot &snapshot);

/* Refreshes native material graphs and geometry bindings without accumulating Shader nodes. */
void rebuild_cycles_scene_materials(::ccl::Scene *scene, const HoudiniSceneSnapshot &snapshot);

/* Builds only native light and object nodes into a caller-owned Scene. */
void populate_cycles_scene_lights(::ccl::Scene *scene, const HoudiniSceneSnapshot &snapshot);

/* Applies live light/environment values while retaining compatible native light nodes. */
void rebuild_cycles_scene_lights(::ccl::Scene *scene, const HoudiniSceneSnapshot &snapshot);

/* Fingerprint used by retained-session routing; visibility changes must invalidate lights. */
uint64_t cycles_light_environment_fingerprint(const HoudiniSceneSnapshot &snapshot);

/* Configures the camera/integrator half of the native adapter without creating a Session. */
void configure_cycles_scene_render_settings(::ccl::Scene *scene,
                                            const HoudiniSceneSnapshot &snapshot);

/* True only when the supplied update changes camera data and leaves every native scene input
 * outside the camera unchanged. This is the guard used by the persistent IPR adapter. */
bool is_camera_only_ipr_update(const HoudiniSceneSnapshot &current,
                               const HoudiniSceneSnapshot &candidate);

/* True when an IPR Passes update changes only renderer values that can reuse the current output
 * buffers and native Session. */
bool is_live_ipr_render_settings_update(const RenderSettingsSnapshot &current,
                                        const RenderSettingsSnapshot &candidate);

}  // namespace testing

/* Concrete direct-product adapter. It exposes only discovered, explicitly selected devices
 * and owns the native Cycles Session, Scene and output-driver lifetime. */
class NativeCyclesSceneSessionAdapter final : public CyclesSceneSessionAdapter {
 public:
  NativeCyclesSceneSessionAdapter();
  ~NativeCyclesSceneSessionAdapter() override;

  NativeCyclesSceneSessionAdapter(const NativeCyclesSceneSessionAdapter &) = delete;
  NativeCyclesSceneSessionAdapter &operator=(const NativeCyclesSceneSessionAdapter &) = delete;

  static std::vector<AvailableDevice> available_devices();

  void create_scene_and_session(const HoudiniSceneSnapshot &snapshot,
                                const AvailableDevice &device) override;
  void update_scene(const HoudiniSceneSnapshot &snapshot) override;
  void reset_session() override;
  void render_session() override;
  void cancel_session() override;
  void wait_for_session() override;
  AvailableDevice active_device() const override;

  void start_ipr_session(const HoudiniSceneSnapshot &snapshot,
                         const AvailableDevice &device,
                         std::shared_ptr<IprTileSink> tile_sink) override;
  void pause_ipr_session() override;
  void resume_ipr_session() override;
  IprUpdateResult apply_ipr_scene_update(const HoudiniSceneSnapshot &snapshot,
                                         IprUpdateKind kind) override;
  IprUpdateResult apply_ipr_camera_update(const CameraSnapshot &camera,
                                          uint64_t generation,
                                          int image_width,
                                          int image_height) override;
  void restart_ipr_session(const HoudiniSceneSnapshot &snapshot) override;
  void cancel_ipr_session() override;
  float ipr_progress_fraction() const override;
  std::string ipr_status_text() const override;
  std::string ipr_error_text() const override;
  uint64_t ipr_session_identity() const override;

  float progress_fraction() const;
  std::string status_text() const;
  bool has_error() const;
  /* True from render_session() until the final-frame Session stops rendering. Poll this, not
   * progress_fraction(): adaptive sampling can finish a frame with progress below 1. */
  bool is_rendering() const;

 private:
  class Impl;
  std::unique_ptr<Impl> impl_;
};

std::vector<AvailableDevice> enumerate_cycles_gpu_devices();
std::unique_ptr<CyclesSceneSessionAdapter> make_cycles_scene_session_adapter();

}  // namespace ccl::houdini
