// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <filesystem>
#include <string>

namespace cycles_houdini {

struct TxCacheResult {
  std::filesystem::path resolved_path;
  bool used_tx = false;
  bool cache_hit = false;
  std::string tool_used;
  std::string error;
};

// Returns $HOUDINI_TEMP_DIR/cycles_tx_cache (or $TEMP/cycles_tx_cache fallback) and creates it.
std::filesystem::path GetTxCacheDir();

// Computes a deterministic 16-char hex FNV-1a key from canonical path, size, mtime, and colorspace.
std::string ComputeTxCacheKey(const std::filesystem::path &source_path,
                              const std::string &colorspace = "");

// Returns <cache_dir>/<stem>_<key>.tx for the given source texture.
std::filesystem::path ResolveTxCachePath(const std::filesystem::path &source_path,
                                         const std::string &colorspace = "");

// Searches $HFS/bin, $HOUDINI_ROOT/bin, and PATH for imaketx(.exe) then maketx(.exe).
std::filesystem::path FindMaketxExecutable();

// Returns a cached .tx path if present (or converts via imaketx/maketx when convert_if_missing=true).
// On error, falls back cleanly to source_path with result.error populated.
TxCacheResult EnsureTxCached(const std::filesystem::path &source_path,
                             const std::string &colorspace = "",
                             bool convert_if_missing = false);

}  // namespace cycles_houdini
