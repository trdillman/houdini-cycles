// SPDX-License-Identifier: Apache-2.0
#include "cycles_houdini/tx_cache.h"

#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>

namespace fs = std::filesystem;

namespace {

int g_failures = 0;

void Expect(bool cond, const std::string &msg)
{
  if (!cond) {
    std::cerr << "FAIL: " << msg << "\n";
    ++g_failures;
  }
}

void WriteBytes(const fs::path &p, const std::string &data)
{
  std::ofstream out(p, std::ios::binary | std::ios::trunc);
  out << data;
}

}  // namespace

int main()
{
  const fs::path tmp_root = fs::temp_directory_path() / "hc_common_tx_cache_tests";
  std::error_code ec;
  fs::remove_all(tmp_root, ec);
  fs::create_directories(tmp_root, ec);

  const fs::path cache_dir = cycles_houdini::GetTxCacheDir();
  Expect(!cache_dir.empty(), "GetTxCacheDir returned non-empty path");
  Expect(fs::is_directory(cache_dir), "GetTxCacheDir directory exists");

  const fs::path src = tmp_root / "albedo.exr";
  WriteBytes(src, "initial-data");

  const std::string key1 = cycles_houdini::ComputeTxCacheKey(src, "sRGB");
  const std::string key1_repeat = cycles_houdini::ComputeTxCacheKey(src, "sRGB");
  const std::string key_other_cs = cycles_houdini::ComputeTxCacheKey(src, "Raw");
  Expect(key1.size() == 16, "ComputeTxCacheKey produces 16 hex chars");
  Expect(key1 == key1_repeat, "ComputeTxCacheKey is deterministic");
  Expect(key1 != key_other_cs, "ComputeTxCacheKey changes with colorspace");

  // Size change invalidates key
  WriteBytes(src, "initial-data-extended-bytes");
  const std::string key_resized = cycles_houdini::ComputeTxCacheKey(src, "sRGB");
  Expect(key1 != key_resized, "ComputeTxCacheKey changes when file size changes");

  const fs::path resolved = cycles_houdini::ResolveTxCachePath(src, "sRGB");
  Expect(resolved.extension() == ".tx", "ResolveTxCachePath ends with .tx");
  Expect(resolved.parent_path() == cache_dir, "ResolveTxCachePath resides in cache dir");

  // Missing file fallback
  const fs::path missing = tmp_root / "does_not_exist.exr";
  const auto miss_res = cycles_houdini::EnsureTxCached(missing, "", false);
  Expect(!miss_res.used_tx, "Missing file does not claim used_tx");
  Expect(miss_res.resolved_path == missing, "Missing file falls back to original path");
  Expect(miss_res.error == "source_missing", "Missing file reports source_missing");

  // Already .tx file
  const fs::path existing_tx = tmp_root / "already.tx";
  WriteBytes(existing_tx, "tx");
  const auto tx_res = cycles_houdini::EnsureTxCached(existing_tx, "", false);
  Expect(tx_res.used_tx && tx_res.cache_hit, "Existing .tx returns used_tx and cache_hit");

  // Pre-populated cache hit
  WriteBytes(resolved, "cached-tx-payload");
  const auto hit_res = cycles_houdini::EnsureTxCached(src, "sRGB", false);
  Expect(hit_res.used_tx && hit_res.cache_hit, "Pre-populated cache returns cache_hit");
  Expect(hit_res.resolved_path == resolved, "Pre-populated cache returns resolved .tx path");

  // Tool lookup does not crash
  const fs::path tool = cycles_houdini::FindMaketxExecutable();
  std::cout << "FindMaketxExecutable=" << (tool.empty() ? "<none>" : tool.string()) << "\n";

  // Clean up test files
  fs::remove(resolved, ec);
  fs::remove_all(tmp_root, ec);

  if (g_failures == 0) {
    std::cout << "common_tx_cache_tests: ALL PASSED\n";
    return 0;
  }
  return 1;
}
