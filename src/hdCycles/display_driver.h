/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include "session/display_driver.h"
#include "util/thread.h"
#include "viewport_wireframe.h"

#include <pxr/imaging/hgi/hgi.h>
#include <pxr/imaging/hgi/texture.h>

#include <string>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

struct ViewportHudState;

class HdCyclesDisplayDriver final : public CCL_NS::DisplayDriver {
 public:
  HdCyclesDisplayDriver(HdCyclesSession *renderParam, Hgi *hgi,
                         std::shared_ptr<ViewportWireframeStore> wireframe);
  ~HdCyclesDisplayDriver() override;

 private:
  void next_tile_begin() override;

  bool update_begin(const Params &params,
                    const int texture_width,
                    const int texture_height) override;
  void update_end() override;

  void flush() override;

  CCL_NS::half4 *map_texture_buffer() override;
  void unmap_texture_buffer() override;

  GraphicsInteropDevice graphics_interop_get_device() override;
  void graphics_interop_update_buffer() override;

  void graphics_interop_activate() override;
  void graphics_interop_deactivate() override;

  void zero() override;

  void draw(const Params &params) override;

  bool gl_context_create(bool waitForLock = true);
  void gl_pbo_create();
  bool gl_context_enable();
  void gl_context_disable();
  void gl_context_dispose();
  bool composite_wireframe(unsigned int beauty_texture, const ViewportWireframeSnapshot &snapshot);
  bool composite_hud(unsigned int beauty_texture,
                     const ViewportHudState &state,
                     const std::vector<std::string> &lines,
                     int percent);

  HdCyclesSession *const _renderParam;
  Hgi *const _hgi;
  std::shared_ptr<ViewportWireframeStore> wireframe_;
  unsigned int wire_program_ = 0;
  unsigned int wire_buffer_ = 0;
  uint64_t wire_revision_ = 0;
  uint64_t wire_buffer_revision_ = 0;
  bool wire_program_failed_ = false;

#ifdef _WIN32
  void *hwnd_ = nullptr;
  void *hdc_ = nullptr;
  void *gl_context_ = nullptr;
#endif
  CCL_NS::thread_mutex mutex_;

  PXR_NS::HgiTextureHandle texture_;
  PXR_NS::HgiTextureHandle low_resolution_texture_;
  unsigned int gl_pbo_id_ = 0;
  CCL_NS::int2 pbo_size_ = CCL_NS::make_int2(0, 0);
  CCL_NS::int2 effective_size_ = CCL_NS::make_int2(0, 0);
  bool need_update_ = false;
  bool beauty_pixels_ready_ = false;
  bool update_active_ = false;
  bool interop_active_ = false;
  std::atomic_bool need_zero_ = false;
  std::atomic_bool need_recreate_interop_ = false;
  std::atomic_bool warned_unready_update_ = false;
  std::atomic_bool warned_context_failure_ = false;

  void *gl_render_sync_ = nullptr;
  void *gl_upload_sync_ = nullptr;

  unsigned int hud_program_ = 0;
  unsigned int hud_texture_ = 0;
  bool hud_program_failed_ = false;
  bool hud_visible_ = false;
  int hud_percent_ = -1;
  int hud_width_ = 0;
  int hud_height_ = 0;
  std::vector<std::string> hud_lines_;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
