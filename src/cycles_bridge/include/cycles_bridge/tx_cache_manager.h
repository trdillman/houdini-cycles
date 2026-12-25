// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

namespace houdini_cycles::bridge {

struct TxCacheConfig {
  std::filesystem::path cache_dir;
  std::string maketx_executable = "maketx";
  bool enabled = true;
  bool prefer_existing_tx = true;
};

struct TxResolveResult {
  std::filesystem::path resolved_path;
  bool is_tx = false;
  bool needs_generation = false;
  std::vector<std::string> maketx_args;
};

// Resolves a source texture path to its cached .tx path and prepares deterministic maketx args.
TxResolveResult resolve_tx_texture(const std::filesystem::path &source_path,
                                   const std::string &source_colorspace,
                                   const TxCacheConfig &config);

}  // namespace houdini_cycles::bridge
