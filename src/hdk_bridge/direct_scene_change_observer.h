/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <OP/OP_Value.h>

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <vector>

class OP_Node;
class UT_Playback;

namespace ccl::houdini {

enum class DirectSceneDirtyKind : uint32_t {
  None = 0,
  Object = 1u << 0,
  Geometry = 1u << 1,
  Material = 1u << 2,
  Light = 1u << 3,
  Camera = 1u << 4,
  Topology = 1u << 5,
};

struct DirectSceneWatch {
  std::string root_path;
  DirectSceneDirtyKind kind = DirectSceneDirtyKind::None;
  /* When populated, this is an exact-node watch for only the named parameter changes. */
  std::vector<std::string> parameter_names;
};

struct DirectSceneChangeBatch {
  uint64_t epoch = 0;
  DirectSceneDirtyKind kinds = DirectSceneDirtyKind::None;
  std::vector<std::string> changed_paths;
};

class DirectSceneChangeObserver final {
 public:
  using DrainCallback = std::function<void(const DirectSceneChangeBatch &)>;

  DirectSceneChangeObserver(std::vector<DirectSceneWatch> watches, DrainCallback drain);
  ~DirectSceneChangeObserver();

  DirectSceneChangeObserver(const DirectSceneChangeObserver &) = delete;
  DirectSceneChangeObserver &operator=(const DirectSceneChangeObserver &) = delete;

  void update_watches(std::vector<DirectSceneWatch> watches);
  void notify_time_changed();

 private:
  struct State;

  static void global_op_changed(OP_Node *node, OP_EventType reason, void *data, void *callback_data);
  static void playback_changed(void *callback_data, int mode, fpreal old_frame, fpreal new_frame);
  void observe(OP_Node *node, OP_EventType reason, void *data);
  void mark(const std::string &path, DirectSceneDirtyKind kind);
  void schedule_drain();
  static void drain_pending(const std::shared_ptr<State> &state);
  DirectSceneDirtyKind watched_kind(OP_Node &node,
                                    const std::string &path,
                                    OP_EventType reason,
                                    void *data) const;

  std::vector<DirectSceneWatch> watches_;
  std::shared_ptr<State> state_;
  bool registered_ = false;
  UT_Playback *playback_ = nullptr;
};

}  // namespace ccl::houdini
