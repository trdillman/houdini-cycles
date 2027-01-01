/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <map>
#include <mutex>
#include <string>

namespace hdcycles {

// Native Session::reset clears Progress errors. Scene translation failures must
// instead survive until the owning prim is successfully resynchronized or removed.
class SceneSyncErrors {
 public:
  void Set(const std::string &id, const std::string &message)
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    errors_[id] = message;
    lastError_ = message;
  }
  void Clear(const std::string &id)
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    errors_.erase(id);
  }
  std::string FirstError() const
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    if (errors_.empty()) return {};
    lastError_ = errors_.begin()->second;
    return lastError_;
  }
  bool Resolved(const std::string &message) const
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    return errors_.empty() && !lastError_.empty() && lastError_ == message;
  }

 private:
  mutable std::mutex mutex_;
  std::map<std::string, std::string> errors_;
  mutable std::string lastError_;
};

}  // namespace hdcycles
