/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <map>
#include <mutex>
#include <set>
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
    ownedErrors_.insert(message);
  }
  void Clear(const std::string &id)
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    errors_.erase(id);
  }
  std::string FirstError() const
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    return errors_.empty() ? std::string() : errors_.begin()->second;
  }
  bool Resolved(const std::string &message) const
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    return errors_.empty() && ownedErrors_.count(message) != 0;
  }
  bool Owns(const std::string &message) const
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    return ownedErrors_.count(message) != 0;
  }
  void RetireResolved(const std::string &message)
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    if (errors_.empty() && ownedErrors_.count(message)) ownedErrors_.clear();
  }

 private:
  mutable std::mutex mutex_;
  std::map<std::string, std::string> errors_;
  std::set<std::string> ownedErrors_;
};

}  // namespace hdcycles
