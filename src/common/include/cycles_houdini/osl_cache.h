// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <filesystem>
#include <string>

namespace cycles_houdini {

struct OslCompileResult {
  std::filesystem::path oso_path;
  bool cache_hit = false;
  bool attempted_compile = false;
  std::string error;
};

OslCompileResult CompileOslCached(const std::filesystem::path &source);

}  // namespace cycles_houdini
