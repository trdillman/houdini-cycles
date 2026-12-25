/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/scene_viewer_frame_store.h"

#include "houdini/direct_ipr_trace.h"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>

namespace ccl::houdini {

namespace {

bool positive_area_fits(const int width, const int height)
{
  if (width <= 0 || height <= 0) {
    return false;
  }
  const size_t max_pixels = std::numeric_limits<size_t>::max() / (sizeof(float) * 4);
  return static_cast<size_t>(width) <= max_pixels / static_cast<size_t>(height);
}

bool rect_fits_image(const IprTileRect &rect, const int width, const int height)
{
  return rect.x >= 0 && rect.y >= 0 && rect.width > 0 && rect.height > 0 &&
         rect.x <= width - rect.width && rect.y <= height - rect.height;
}

bool intersect_rect(const IprTileRect &a, const IprTileRect &b, IprTileRect &intersection)
{
  const int x_min = std::max(a.x, b.x);
  const int y_min = std::max(a.y, b.y);
  const int x_max = std::min(a.x + a.width, b.x + b.width);
  const int y_max = std::min(a.y + a.height, b.y + b.height);
  if (x_min >= x_max || y_min >= y_max) {
    return false;
  }
  intersection = {x_min, y_min, x_max - x_min, y_max - y_min};
  return true;
}

}  // namespace

CameraSnapshot make_scene_viewer_camera(
    const std::array<double, 16> &camera_to_world,
    const CameraProjection projection,
    const double horizontal_projection_scale,
    std::string source_path)
{
  if (source_path.empty() || !std::isfinite(horizontal_projection_scale) ||
      horizontal_projection_scale <= 0.0)
  {
    throw std::invalid_argument(
        "Direct Cycles Scene Viewer needs a finite camera projection scale");
  }

  CameraSnapshot camera{std::move(source_path)};
  for (size_t index = 0; index < camera_to_world.size(); ++index) {
    if (!std::isfinite(camera_to_world[index])) {
      throw std::invalid_argument(
          "Direct Cycles Scene Viewer camera transform contains a non-finite value");
    }
    camera.camera_to_world.matrix[index] = static_cast<float>(camera_to_world[index]);
  }
  camera.projection = projection;
  if (projection == CameraProjection::Perspective) {
    const double fov = 2.0 * std::atan(1.0 / horizontal_projection_scale);
    if (!std::isfinite(fov) || fov <= 0.0 || fov >= 3.14159265358979323846) {
      throw std::invalid_argument(
          "Direct Cycles Scene Viewer perspective field of view is invalid");
    }
    camera.fov_radians = static_cast<float>(fov);
  }
  else if (projection == CameraProjection::Orthographic) {
    camera.orthographic_width = static_cast<float>(2.0 / horizontal_projection_scale);
  }
  else {
    throw std::invalid_argument("Direct Cycles Scene Viewer camera projection is unsupported");
  }
  return camera;
}

std::vector<float> expand_reduced_resolution_rgba(
    const float *rgba, const int width, const int height, const int full_width, const int full_height)
{
  if (!rgba || width <= 0 || height <= 0 || full_width < width || full_height < height) {
    throw std::invalid_argument(
        "Direct Cycles reduced-resolution tile does not fit its full render extent");
  }
  std::vector<float> expanded(static_cast<size_t>(full_width) * static_cast<size_t>(full_height) *
                              4);
  std::vector<size_t> source_columns(static_cast<size_t>(full_width));
  for (int x = 0; x < full_width; ++x) {
    const int64_t source_x = static_cast<int64_t>(x) * width / full_width;
    source_columns[static_cast<size_t>(x)] = static_cast<size_t>(
        std::min<int64_t>(source_x, width - 1));
  }
  for (int y = 0; y < full_height; ++y) {
    const int64_t source_y = std::min<int64_t>(static_cast<int64_t>(y) * height / full_height,
                                               height - 1);
    const float *source_row = rgba + static_cast<size_t>(source_y) * static_cast<size_t>(width) * 4;
    float *destination = expanded.data() +
                         static_cast<size_t>(y) * static_cast<size_t>(full_width) * 4;
    for (int x = 0; x < full_width; ++x) {
      const float *source = source_row + source_columns[static_cast<size_t>(x)] * 4;
      std::copy(source, source + 4, destination + static_cast<size_t>(x) * 4);
    }
  }
  return expanded;
}

uint64_t SceneViewerFrameStore::claim(const std::string &owner_id)
{
  if (owner_id.empty()) {
    throw std::invalid_argument("Direct Cycles Scene Viewer IPR needs an owning ROP path");
  }

  std::lock_guard<std::mutex> lock(mutex_);
  if (ownership_ != 0 && owner_id_ != owner_id) {
    throw std::logic_error("Direct Cycles Scene Viewer IPR is already running from " + owner_id_ +
                           "; cancel it before starting " + owner_id);
  }

  ++next_ownership_;
  if (next_ownership_ == 0) {
    ++next_ownership_;
  }
  const uint64_t next_version = frame_.version + 1;
  frame_ = {};
  frame_.version = next_version;
  owner_id_ = owner_id;
  ownership_ = next_ownership_;
  expected_camera_generation_ = 0;
  camera_update_callback_ = {};
  camera_error_callback_ = {};
  camera_viewport_id_ = -1;
  return ownership_;
}

uint64_t SceneViewerFrameStore::begin(const uint64_t ownership,
                                      const int image_width,
                                      const int image_height,
                                      const IprTileRect &region,
                                      const std::string &display_aov,
                                      const uint64_t camera_generation)
{
  if (!positive_area_fits(image_width, image_height) ||
      !rect_fits_image(region, image_width, image_height) || display_aov.empty())
  {
    throw std::invalid_argument(
        "Direct Cycles Scene Viewer IPR needs a valid image, region, and display AOV");
  }

  std::lock_guard<std::mutex> lock(mutex_);
  if (ownership == 0 || ownership != ownership_) {
    throw std::logic_error("Direct Cycles Scene Viewer IPR ownership expired before rendering");
  }
  ++next_generation_;
  if (next_generation_ == 0) {
    ++next_generation_;
  }
  const size_t rgba_float_count =
      static_cast<size_t>(image_width) * static_cast<size_t>(image_height) * 4;
  const bool retain_pixels =
      frame_.active && frame_.width == image_width && frame_.height == image_height &&
      frame_.region.x == region.x && frame_.region.y == region.y &&
      frame_.region.width == region.width && frame_.region.height == region.height &&
      frame_.display_aov == display_aov && frame_.rgba.size() == rgba_float_count;
  const uint64_t next_version = frame_.version + (retain_pixels ? 0 : 1);
  frame_.active = true;
  frame_.width = image_width;
  frame_.height = image_height;
  frame_.region = region;
  frame_.display_aov = display_aov;
  if (!retain_pixels) {
    frame_.rgba.assign(rgba_float_count, 0.0f);
    frame_.camera_generation = camera_generation;
  }
  frame_.generation = next_generation_;
  expected_camera_generation_ = camera_generation;
  frame_.tile_update_count = 0;
  frame_.rejected_stale_tile_count = rejected_stale_tile_count_;
  frame_.version = next_version;
  return frame_.generation;
}

bool SceneViewerFrameStore::update(const uint64_t generation,
                                   const uint64_t camera_generation,
                                   const std::string &aov,
                                   const IprTileRect &tile,
                                   const float *rgba,
                                   const size_t rgba_float_count)
{
  std::lock_guard<std::mutex> lock(mutex_);
  if (ownership_ != 0 &&
      ((generation != 0 && generation != frame_.generation) ||
       camera_generation != expected_camera_generation_))
  {
    ++rejected_stale_tile_count_;
    frame_.rejected_stale_tile_count = rejected_stale_tile_count_;
    return false;
  }
  if (!frame_.active || generation == 0 || !rgba || aov != frame_.display_aov ||
      !rect_fits_image(tile, frame_.width, frame_.height))
  {
    return false;
  }
  const size_t tile_pixels = static_cast<size_t>(tile.width) * static_cast<size_t>(tile.height);
  if (rgba_float_count != tile_pixels * 4) {
    return false;
  }

  IprTileRect clipped_tile;
  if (!intersect_rect(tile, frame_.region, clipped_tile)) {
    return false;
  }

  const size_t source_stride = static_cast<size_t>(tile.width) * 4;
  const size_t destination_stride = static_cast<size_t>(frame_.width) * 4;
  const size_t copy_stride = static_cast<size_t>(clipped_tile.width) * 4;
  const size_t source_x_offset = static_cast<size_t>(clipped_tile.x - tile.x) * 4;
  for (int row = 0; row < clipped_tile.height; ++row) {
    const size_t source_row = static_cast<size_t>(clipped_tile.y - tile.y + row);
    const float *source = rgba + source_row * source_stride + source_x_offset;
    float *destination = frame_.rgba.data() +
                         (static_cast<size_t>(clipped_tile.y + row) * destination_stride) +
                         static_cast<size_t>(clipped_tile.x) * 4;
    std::copy(source, source + copy_stride, destination);
  }
  ++frame_.version;
  ++frame_.tile_update_count;
  frame_.camera_generation = camera_generation;
  const std::string trace_detail =
      "render_generation=" + std::to_string(generation) + " aov=" + aov;
  /* This is the authoritative tile-acceptance milestone. Emit it while holding the same mutex
   * that serializes camera invalidation so trace order matches the frame-store linearization
   * order. Later redraw notifications are deliberately non-authoritative. */
  emit_direct_ipr_trace({0, camera_generation, "tile_commit", trace_detail.c_str()});
  return true;
}

bool SceneViewerFrameStore::invalidate_camera_generation(const uint64_t ownership,
                                                         const uint64_t camera_generation)
{
  std::lock_guard<std::mutex> lock(mutex_);
  if (ownership == 0 || ownership != ownership_) {
    return false;
  }
  if (camera_generation < expected_camera_generation_) {
    return true;
  }
  if (expected_camera_generation_ == camera_generation) {
    return true;
  }
  /* Reject retired render generations immediately, but keep the last committed pixels visible
   * until the replacement generation publishes a tile. Continuous camera gestures otherwise
   * invalidate faster than Cycles can produce a first tile and force a black viewport. */
  expected_camera_generation_ = camera_generation;
  return true;
}

bool SceneViewerFrameStore::release(const uint64_t ownership)
{
  std::lock_guard<std::mutex> lock(mutex_);
  if (ownership == 0 || ownership != ownership_) {
    return false;
  }
  const uint64_t next_version = frame_.version + 1;
  frame_ = {};
  frame_.version = next_version;
  owner_id_.clear();
  ownership_ = 0;
  expected_camera_generation_ = 0;
  camera_update_callback_ = {};
  camera_error_callback_ = {};
  camera_viewport_id_ = -1;
  return true;
}

void SceneViewerFrameStore::set_camera_update_callback(const uint64_t ownership,
                                                       CameraUpdateCallback callback)
{
  std::lock_guard<std::mutex> lock(mutex_);
  if (ownership == 0 || ownership != ownership_) {
    throw std::logic_error(
        "Direct Cycles Scene Viewer IPR ownership expired before camera binding");
  }
  camera_update_callback_ = std::move(callback);
}

void SceneViewerFrameStore::set_camera_error_callback(const uint64_t ownership,
                                                      CameraErrorCallback callback)
{
  std::lock_guard<std::mutex> lock(mutex_);
  if (ownership == 0 || ownership != ownership_) {
    throw std::logic_error(
        "Direct Cycles Scene Viewer IPR ownership expired before camera error binding");
  }
  camera_error_callback_ = std::move(callback);
}

bool SceneViewerFrameStore::has_camera_update_listener() const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return ownership_ != 0 && static_cast<bool>(camera_update_callback_);
}

uint64_t SceneViewerFrameStore::camera_update_listener_generation() const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return camera_update_callback_ ? ownership_ : 0;
}

bool SceneViewerFrameStore::publish_camera_update(const int viewport_id,
                                                   const CameraSnapshot &camera,
                                                   const int image_width,
                                                   const int image_height)
{
  CameraUpdateCallback callback;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    if (viewport_id < 0 || ownership_ == 0 || !camera_update_callback_) {
      return false;
    }
    if (camera_viewport_id_ < 0) {
      camera_viewport_id_ = viewport_id;
    }
    else if (camera_viewport_id_ != viewport_id) {
      return false;
    }
    callback = camera_update_callback_;
  }
  emit_direct_ipr_trace({0, 0, "camera_publish", camera.source_path.c_str()});
  callback(camera, image_width, image_height);
  return true;
}

bool SceneViewerFrameStore::publish_camera_error(const int viewport_id, const std::string &error)
{
  CameraErrorCallback callback;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    if (viewport_id < 0 || ownership_ == 0 || !camera_error_callback_) {
      return false;
    }
    if (camera_viewport_id_ < 0) {
      camera_viewport_id_ = viewport_id;
    }
    else if (camera_viewport_id_ != viewport_id) {
      return false;
    }
    callback = camera_error_callback_;
  }
  callback(error);
  return true;
}

void SceneViewerFrameStore::release_camera_viewport(const int viewport_id)
{
  std::lock_guard<std::mutex> lock(mutex_);
  if (camera_viewport_id_ == viewport_id) {
    camera_viewport_id_ = -1;
  }
}

SceneViewerFrameSnapshot SceneViewerFrameStore::snapshot() const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return frame_;
}

uint64_t SceneViewerFrameStore::tile_update_count(const uint64_t generation) const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return generation != 0 && generation == frame_.generation ? frame_.tile_update_count : 0;
}

SceneViewerFramePublisher::SceneViewerFramePublisher(SceneViewerFrameStore &store,
                                                     const std::string &owner_id)
    : store_(store), ownership_(store.claim(owner_id))
{
}

SceneViewerFramePublisher::~SceneViewerFramePublisher()
{
  cancel();
}

uint64_t SceneViewerFramePublisher::begin(const int image_width,
                                          const int image_height,
                                          const IprTileRect &region,
                                          const std::string &display_aov)
{
  const uint64_t ownership = ownership_.load(std::memory_order_acquire);
  const uint64_t generation =
      store_.begin(ownership,
                   image_width,
                   image_height,
                   region,
                   display_aov,
                   camera_generation_.load(std::memory_order_acquire));
  generation_.store(generation, std::memory_order_release);
  const std::string detail = display_aov + " " + std::to_string(image_width) + "x" +
                             std::to_string(image_height);
  emit_direct_ipr_trace({0, generation, "frame_begin", detail.c_str()});
  return generation;
}

bool SceneViewerFramePublisher::update(const uint64_t generation,
                                       const uint64_t camera_generation,
                                       const std::string &aov,
                                       const IprTileRect &tile,
                                       const float *rgba,
                                       const size_t rgba_float_count)
{
  if (generation == 0) {
    return false;
  }
  return store_.update(generation, camera_generation, aov, tile, rgba, rgba_float_count);
}

bool SceneViewerFramePublisher::update(const std::string &aov,
                                       const IprTileRect &tile,
                                       const float *rgba,
                                       const size_t rgba_float_count)
{
  (void)aov;
  (void)tile;
  (void)rgba;
  (void)rgba_float_count;
  return false;
}

void SceneViewerFramePublisher::finish()
{
  /* Keep both the completed frame and the ownership token. A camera update may immediately reset
   * the retained Cycles Session and call begin() again on this publisher. */
}

bool SceneViewerFramePublisher::invalidate_camera_generation(const uint64_t camera_generation)
{
  uint64_t desired_generation = camera_generation_.load(std::memory_order_acquire);
  while (desired_generation < camera_generation &&
         !camera_generation_.compare_exchange_weak(desired_generation,
                                                   camera_generation,
                                                   std::memory_order_acq_rel,
                                                   std::memory_order_acquire))
  {
  }
  if (camera_generation < desired_generation) {
    return true;
  }
  generation_.store(0, std::memory_order_release);
  const bool retained = store_.invalidate_camera_generation(
      ownership_.load(std::memory_order_acquire), camera_generation);
  if (retained) {
    emit_direct_ipr_trace({0, camera_generation, "frame_invalidate", "camera"});
  }
  return retained;
}

void SceneViewerFramePublisher::set_camera_update_callback(
    SceneViewerFrameStore::CameraUpdateCallback callback)
{
  store_.set_camera_update_callback(ownership_.load(std::memory_order_acquire),
                                     std::move(callback));
}

void SceneViewerFramePublisher::set_camera_error_callback(
    SceneViewerFrameStore::CameraErrorCallback callback)
{
  store_.set_camera_error_callback(ownership_.load(std::memory_order_acquire),
                                   std::move(callback));
}

bool SceneViewerFramePublisher::cancel()
{
  generation_.store(0, std::memory_order_release);
  camera_generation_.store(0, std::memory_order_release);
  const uint64_t ownership = ownership_.exchange(0, std::memory_order_acq_rel);
  const bool released = store_.release(ownership);
  if (released) {
    emit_direct_ipr_trace({0, 0, "frame_cancel", "publisher"});
  }
  return released;
}

uint64_t SceneViewerFramePublisher::tile_update_count() const
{
  return store_.tile_update_count(generation_.load(std::memory_order_acquire));
}

uint64_t SceneViewerFramePublisher::camera_generation() const
{
  return camera_generation_.load(std::memory_order_acquire);
}

SceneViewerFrameStore &global_scene_viewer_frame_store()
{
  static SceneViewerFrameStore store;
  return store;
}

}  // namespace ccl::houdini
