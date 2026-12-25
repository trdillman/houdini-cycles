// SPDX-License-Identifier: Apache-2.0
#include "cycles_bridge/tx_cache_manager.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <functional>

namespace houdini_cycles::bridge {

namespace {
std::string to_lower(std::string s) {
  std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) {
    return static_cast<char>(std::tolower(c));
  });
  return s;
}
}  // namespace

TxResolveResult resolve_tx_texture(const std::filesystem::path &source_path,
                                   const std::string &source_colorspace,
                                   const TxCacheConfig &config) {
  TxResolveResult result;
  result.resolved_path = source_path;

  if (!config.enabled || source_path.empty()) {
    return result;
  }

  const std::string ext = to_lower(source_path.extension().string());
  if (ext == ".tx") {
    result.is_tx = true;
    return result;
  }

  // Prefer sidecar .tx if present alongside source texture
  std::filesystem::path sidecar = source_path;
  sidecar.replace_extension(".tx");
  if (config.prefer_existing_tx && std::filesystem::exists(sidecar)) {
    result.resolved_path = sidecar;
    result.is_tx = true;
    return result;
  }

  // Deterministic cache filename in config.cache_dir
  const std::string key_input = source_path.generic_string() + "|" + source_colorspace;
  const size_t h = std::hash<std::string>{}(key_input);
  char hex_buf[32];
  std::snprintf(hex_buf, sizeof(hex_buf), "%016zx", h);

  const std::filesystem::path cached_tx =
      config.cache_dir / (source_path.stem().string() + "_" + hex_buf + ".tx");
  result.resolved_path = cached_tx;
  result.is_tx = true;
  result.needs_generation = !std::filesystem::exists(cached_tx);

  if (result.needs_generation) {
    result.maketx_args = {
        config.maketx_executable,
        "--oiio",
        "--tile", "64", "64",
        "--compression", "zip",
        "--format", "exr",
    };
    if (!source_colorspace.empty()) {
      result.maketx_args.push_back("--colorconvert");
      result.maketx_args.push_back(source_colorspace);
      result.maketx_args.push_back("linear");
    }
    result.maketx_args.push_back("-o");
    result.maketx_args.push_back(cached_tx.string());
    result.maketx_args.push_back(source_path.string());
  }

  return result;
}

}  // namespace houdini_cycles::bridge
