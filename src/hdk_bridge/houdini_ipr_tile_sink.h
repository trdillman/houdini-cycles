/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/render_bridge.h"

#include <memory>
#include <string>

namespace ccl::houdini {

/* Houdini-owned MPlay adapter. Its methods may be called by Cycles render threads, so all IMG
 * device access is serialized internally. Coordinates pass through unchanged from the lower-left
 * core tile contract. */
class HoudiniIprTileSink final : public IprTileSink {
 public:
  explicit HoudiniIprTileSink(std::string display_aov);
  ~HoudiniIprTileSink() override;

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
  void end() override;
  void cancel() override;

  uint64_t tile_update_count() const;

 private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

}  // namespace ccl::houdini
