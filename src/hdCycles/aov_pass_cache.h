// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <map>
#include <string>
#include <tuple>

namespace hdcycles
{
struct AovPassKey
{
  int type = 0;
  int mode = 0;
  bool includeAlbedo = false;
  std::string lightgroup;
  std::string expression;

  bool operator<(const AovPassKey &other) const
  {
    return std::tie(type, mode, includeAlbedo, lightgroup, expression) <
           std::tie(other.type, other.mode, other.includeAlbedo, other.lightgroup, other.expression);
  }
};

// Each alias reads the first pass created for the full radiance/denoising identity.
// In particular, a noisy expression must never reuse a denoised expression's slot.
class AovPassCache
{
public:
  template<typename CreatePass>
  std::string Acquire(const AovPassKey &key, const std::string &name, CreatePass create)
  {
    const auto found = _passes.find(key);
    if (found != _passes.end())
    {
      return found->second;
    }
    create();
    _passes.emplace(key, name);
    return name;
  }

private:
  std::map<AovPassKey, std::string> _passes;
};
} // namespace hdcycles
