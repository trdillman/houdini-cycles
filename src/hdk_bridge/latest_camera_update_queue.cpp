/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/latest_camera_update_queue.h"

#include "houdini/direct_ipr_trace.h"

#include <algorithm>
#include <stdexcept>
#include <utility>

namespace ccl::houdini {

LatestCameraUpdateQueue::LatestCameraUpdateQueue(ApplyCallback apply_callback,
                                                 EnqueueCallback enqueue_callback,
                                                 const std::chrono::microseconds minimum_apply_interval)
    : apply_callback_(std::move(apply_callback)),
      enqueue_callback_(std::move(enqueue_callback)),
      minimum_apply_interval_(std::max(minimum_apply_interval, std::chrono::microseconds::zero()))
{
  if (!apply_callback_) {
    throw std::invalid_argument("camera update queue requires an apply callback");
  }
  worker_ = std::thread(&LatestCameraUpdateQueue::worker_main, this);
}

LatestCameraUpdateQueue::~LatestCameraUpdateQueue()
{
  stop();
}

uint64_t LatestCameraUpdateQueue::enqueue_camera_update(const CameraSnapshot &camera,
                                                        const int image_width,
                                                        const int image_height)
{
  std::lock_guard<std::mutex> lock(mutex_);
  if (stopping_ || stopped_) {
    return 0;
  }

  const uint64_t generation = next_generation_;
  SequencedCameraUpdate update{
      generation, direct_ipr_monotonic_microseconds(), image_width, image_height, camera};
  if (enqueue_callback_) {
    /* Publish the desired display generation before this request becomes visible to the worker.
     * Once enqueue returns, no tile from the prior camera may be accepted as current. */
    enqueue_callback_(generation);
  }
  ++next_generation_;
  if (next_generation_ == 0) {
    ++next_generation_;
  }
  pending_ = std::move(update);
  work_condition_.notify_one();
  return generation;
}

void LatestCameraUpdateQueue::wait_until_idle()
{
  std::exception_ptr callback_error;
  {
    std::unique_lock<std::mutex> lock(mutex_);
    state_condition_.wait(lock, [this] { return stopped_ || (!working_ && !pending_); });
    callback_error = callback_error_;
    callback_error_ = nullptr;
  }
  if (callback_error) {
    std::rethrow_exception(callback_error);
  }
}

void LatestCameraUpdateQueue::stop()
{
  {
    std::unique_lock<std::mutex> lock(mutex_);
    if (stopped_) {
      return;
    }
    if (stopping_) {
      state_condition_.wait(lock, [this] { return stopped_; });
      return;
    }
    stopping_ = true;
    pending_.reset();
    work_condition_.notify_one();
  }

  if (worker_.joinable()) {
    worker_.join();
  }

  {
    std::lock_guard<std::mutex> lock(mutex_);
    working_ = false;
    stopped_ = true;
  }
  state_condition_.notify_all();
}

uint64_t LatestCameraUpdateQueue::applied_generation() const
{
  std::lock_guard<std::mutex> lock(mutex_);
  return applied_generation_;
}

void LatestCameraUpdateQueue::worker_main()
{
  auto next_apply_not_before = std::chrono::steady_clock::time_point::min();
  for (;;) {
    SequencedCameraUpdate update;
    {
      std::unique_lock<std::mutex> lock(mutex_);
      work_condition_.wait(lock, [this] { return stopping_ || pending_.has_value(); });
      if (stopping_) {
        return;
      }
      if (std::chrono::steady_clock::now() < next_apply_not_before) {
        work_condition_.wait_until(lock, next_apply_not_before, [this] { return stopping_; });
        if (stopping_) {
          return;
        }
      }
      update = std::move(*pending_);
      pending_.reset();
      working_ = true;
    }

    std::exception_ptr callback_error;
    try {
      apply_callback_(update);
    }
    catch (...) {
      callback_error = std::current_exception();
    }
    next_apply_not_before = std::chrono::steady_clock::now() + minimum_apply_interval_;

    {
      std::lock_guard<std::mutex> lock(mutex_);
      applied_generation_ = std::max(applied_generation_, update.generation);
      if (callback_error) {
        callback_error_ = callback_error;
      }
      working_ = false;
    }
    state_condition_.notify_all();
  }
}

}  // namespace ccl::houdini
