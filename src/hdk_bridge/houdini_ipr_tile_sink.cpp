/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/houdini_ipr_tile_sink.h"

#include <IMG/IMG_TileDevice.h>
#include <IMG/IMG_TileOptions.h>
#include <UT/UT_UniquePtr.h>

#include <algorithm>
#include <atomic>
#include <map>
#include <mutex>
#include <stdexcept>
#include <tuple>
#include <utility>
#include <vector>

namespace ccl::houdini {

struct HoudiniIprTileSink::Impl {
  struct PendingTile {
    std::vector<float> planes;
    std::vector<bool> received;
  };

  explicit Impl(std::string selected_aov) : display_aov(std::move(selected_aov)) {}

  void close_locked()
  {
    pending.clear();
    if (device) {
      device->close(false);
      device.reset();
    }
    open = false;
  }

  std::mutex mutex;
  std::unique_ptr<IMG_TileDevice> device;
  std::string display_aov;
  std::vector<std::string> aovs;
  std::map<std::string, size_t> aov_indices;
  std::map<std::tuple<int, int, int, int>, PendingTile> pending;
  std::atomic<uint64_t> tile_update_count{0};
  uint64_t render_cycle_generation = 0;
  bool open = false;
};

HoudiniIprTileSink::HoudiniIprTileSink(std::string display_aov)
    : impl_(std::make_unique<Impl>(std::move(display_aov)))
{
}

HoudiniIprTileSink::~HoudiniIprTileSink()
{
  cancel();
}

uint64_t HoudiniIprTileSink::begin(const int image_width,
                                   const int image_height,
                                   const IprTileRect &,
                                   const std::vector<std::string> &aovs)
{
  std::lock_guard<std::mutex> lock(impl_->mutex);
  impl_->close_locked();
  if (image_width <= 0 || image_height <= 0 || aovs.empty()) {
    throw std::invalid_argument("Direct Cycles IPR needs a positive image and at least one AOV");
  }

  impl_->device.reset(IMG_TileDevice::newDevice("ip"));
  if (!impl_->device) {
    throw std::runtime_error("Direct Cycles IPR could not create Houdini IMG ip device");
  }

  impl_->aovs = aovs;
  const auto displayed = std::find(impl_->aovs.begin(), impl_->aovs.end(), impl_->display_aov);
  if (displayed != impl_->aovs.end()) {
    std::rotate(impl_->aovs.begin(), displayed, displayed + 1);
  }
  impl_->aov_indices.clear();
  IMG_TileOptionList options;
  for (size_t index = 0; index < impl_->aovs.size(); ++index) {
    impl_->aov_indices.emplace(impl_->aovs[index], index);
    auto plane = UTmakeUnique<IMG_TileOptions>();
    plane->setPlaneInfo("ip", impl_->aovs[index].c_str(), nullptr, IMG_FLOAT, IMG_RGBA);
    options.append(std::move(plane));
  }
  if (!impl_->device->openMulti(options, image_width, image_height, 64, 64, 1.0)) {
    impl_->device.reset();
    throw std::runtime_error("Direct Cycles IPR could not open Houdini IMG ip device");
  }
  impl_->open = true;
  impl_->tile_update_count.store(0, std::memory_order_relaxed);
  ++impl_->render_cycle_generation;
  if (impl_->render_cycle_generation == 0) {
    ++impl_->render_cycle_generation;
  }
  return impl_->render_cycle_generation;
}

void HoudiniIprTileSink::update(const uint64_t render_cycle_generation,
                                const uint64_t /*camera_generation*/,
                                const std::string &aov,
                                const IprTileRect &tile,
                                const float *rgba,
                                const size_t rgba_float_count)
{
  std::lock_guard<std::mutex> lock(impl_->mutex);
  if (!impl_->open || render_cycle_generation == 0 ||
      render_cycle_generation != impl_->render_cycle_generation || !rgba || tile.width <= 0 ||
      tile.height <= 0)
  {
    return;
  }
  const auto aov_index = impl_->aov_indices.find(aov);
  const size_t pixels = static_cast<size_t>(tile.width) * static_cast<size_t>(tile.height);
  if (aov_index == impl_->aov_indices.end() || rgba_float_count != pixels * 4) {
    return;
  }

  const auto key = std::make_tuple(tile.x, tile.y, tile.width, tile.height);
  Impl::PendingTile &pending = impl_->pending[key];
  const size_t plane_floats = pixels * 4;
  if (pending.planes.empty()) {
    pending.planes.resize(impl_->aovs.size() * plane_floats);
    pending.received.assign(impl_->aovs.size(), false);
  }
  std::copy(rgba,
            rgba + plane_floats,
            pending.planes.begin() + static_cast<ptrdiff_t>(aov_index->second * plane_floats));
  pending.received[aov_index->second] = true;
  if (!std::all_of(pending.received.begin(), pending.received.end(), [](const bool value) {
        return value;
      }))
  {
    return;
  }

  /* IMG explicitly defines writeTile data and coordinates as lower-left. The core shares that
   * convention, so tile.x/tile.y are forwarded directly with no image-space flip. */
  const unsigned x1 = static_cast<unsigned>(tile.x + tile.width - 1);
  const unsigned y1 = static_cast<unsigned>(tile.y + tile.height - 1);
  if (!impl_->device->writeTile(pending.planes.data(),
                                static_cast<unsigned>(tile.x),
                                x1,
                                static_cast<unsigned>(tile.y),
                                y1))
  {
    return;
  }
  impl_->device->flush();
  impl_->tile_update_count.fetch_add(1, std::memory_order_relaxed);
  impl_->pending.erase(key);
}

void HoudiniIprTileSink::end()
{
  std::lock_guard<std::mutex> lock(impl_->mutex);
  impl_->close_locked();
}

void HoudiniIprTileSink::cancel()
{
  std::lock_guard<std::mutex> lock(impl_->mutex);
  impl_->close_locked();
}

uint64_t HoudiniIprTileSink::tile_update_count() const
{
  return impl_->tile_update_count.load(std::memory_order_relaxed);
}

}  // namespace ccl::houdini
