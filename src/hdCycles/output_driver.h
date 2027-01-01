/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include "bake.h"
#include "session/output_driver.h"
#include <mutex>

HDCYCLES_NAMESPACE_OPEN_SCOPE

class HdCyclesOutputDriver final : public CCL_NS::OutputDriver {
 public:
  HdCyclesOutputDriver(HdCyclesSession *renderParam);

 private:
  void write_render_tile(const Tile &tile) override;
  bool update_render_tile(const Tile &tile) override;
  bool read_render_tile(const Tile &tile) override;

  HdCyclesSession *const _renderParam;
  std::mutex _bakeMeshMutex;
  BakeMesh _bakeMesh;
  BakeSettings _bakeMeshSettings;
  uint64_t _bakeSceneVersion = 0;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
