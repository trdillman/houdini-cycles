/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/scene_snapshot.h"

#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <exception>
#include <functional>
#include <mutex>
#include <optional>
#include <thread>

namespace ccl::houdini {

struct SequencedCameraUpdate {
  uint64_t generation = 0;
  uint64_t enqueued_monotonic_microseconds = 0;
  int image_width = 0;
  int image_height = 0;
  CameraSnapshot camera;
};

/* A single-worker latest-wins mailbox for high-frequency viewport camera changes.
 * Enqueue never performs renderer work and replaces any update that has not begun. */
class LatestCameraUpdateQueue {
 public:
  using ApplyCallback = std::function<void(const SequencedCameraUpdate &)>;
  using EnqueueCallback = std::function<void(uint64_t)>;

  explicit LatestCameraUpdateQueue(ApplyCallback apply_callback,
                                   EnqueueCallback enqueue_callback = {},
                                   std::chrono::microseconds minimum_apply_interval =
                                       std::chrono::milliseconds(33));
  ~LatestCameraUpdateQueue();

  LatestCameraUpdateQueue(const LatestCameraUpdateQueue &) = delete;
  LatestCameraUpdateQueue &operator=(const LatestCameraUpdateQueue &) = delete;

  uint64_t enqueue_camera_update(const CameraSnapshot &camera,
                                 int image_width = 0,
                                 int image_height = 0);
  void wait_until_idle();
  void stop();
  uint64_t applied_generation() const;

 private:
  void worker_main();

  ApplyCallback apply_callback_;
  EnqueueCallback enqueue_callback_;
  std::chrono::microseconds minimum_apply_interval_;
  mutable std::mutex mutex_;
  std::condition_variable work_condition_;
  std::condition_variable state_condition_;
  std::optional<SequencedCameraUpdate> pending_;
  std::thread worker_;
  std::exception_ptr callback_error_;
  uint64_t next_generation_ = 1;
  uint64_t applied_generation_ = 0;
  bool working_ = false;
  bool stopping_ = false;
  bool stopped_ = false;
};

}  // namespace ccl::houdini
