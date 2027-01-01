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

  // Live Copernicus op: path pass-through (never hits disk or maketx)
  const fs::path cop_op_path("op:/obj/cop2net1/OUT");
  const auto op_res = cycles_houdini::EnsureTxCached(cop_op_path, "sRGB", true);
  Expect(!op_res.used_tx, "Copernicus op: path does not claim used_tx");
  Expect(!op_res.cache_hit, "Copernicus op: path does not claim cache_hit");
  Expect(op_res.resolved_path == cop_op_path, "Copernicus op: path returned unchanged");
  Expect(op_res.error.empty(), "Copernicus op: path reports no error");
  Expect(op_res.tool_used.empty(), "Copernicus op: path does not invoke maketx/imaketx");

  // UDIM pattern pass-through (<UDIM>, <udim>, %04d)
  for (const char *pattern : {
           "textures/albedo.<UDIM>.exr",
           "textures/roughness.<udim>.png",
           "textures/normal.%04d.tif",
       })
  {
    const fs::path udim_path(pattern);
    const auto udim_res = cycles_houdini::EnsureTxCached(udim_path, "sRGB", true);
    Expect(!udim_res.used_tx, "UDIM pattern does not claim used_tx");
    Expect(!udim_res.cache_hit, "UDIM pattern does not claim cache_hit");
    Expect(udim_res.resolved_path == udim_path, "UDIM pattern returned unchanged");
    Expect(udim_res.error.empty(), "UDIM pattern reports no error");
    Expect(udim_res.tool_used.empty(), "UDIM pattern does not invoke maketx/imaketx");
  }

  // Renderer-specific loaders must see these formats, never generic maketx.
  // This tests routing only: RAT decode/Ptex sampling need native image tests.
  for (const char *rat_name : {"env.rat", "HDR_SKY.RAT", "faces.ptx", "FACES.PTEX"}) {
    const fs::path rat_path = tmp_root / rat_name;
    WriteBytes(rat_path, "rat-placeholder");
    const auto rat_res = cycles_houdini::EnsureTxCached(rat_path, "sRGB", true);
    Expect(!rat_res.used_tx, ".rat file does not claim used_tx");
    Expect(!rat_res.cache_hit, ".rat file does not claim cache_hit");
    Expect(rat_res.resolved_path == rat_path, ".rat file returned unchanged");
    Expect(rat_res.error.empty(), ".rat file reports no error");
    Expect(rat_res.tool_used.empty(), ".rat file does not invoke maketx/imaketx");
  }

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
