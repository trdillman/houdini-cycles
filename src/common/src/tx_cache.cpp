// SPDX-License-Identifier: Apache-2.0
#include "cycles_houdini/tx_cache.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <iomanip>
#include <sstream>
#include <vector>

#ifdef _WIN32
#  include <process.h>
#else
#  include <unistd.h>
#endif

namespace cycles_houdini {

namespace {

std::string GetEnvString(const char *name)
{
  const char *val = std::getenv(name);
  return (val != nullptr && val[0] != '\0') ? std::string(val) : std::string();
}

std::string ToLowerAscii(std::string s)
{
  std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) {
    return static_cast<char>(std::tolower(c));
  });
  return s;
}

uint64_t Fnv1a64(const std::string &input)
{
  uint64_t hash = 14695981039346656037ULL;
  for (unsigned char c : input) {
    hash ^= static_cast<uint64_t>(c);
    hash *= 1099511628211ULL;
  }
  return hash;
}

std::string FormatHex64(uint64_t value)
{
  std::ostringstream oss;
  oss << std::hex << std::setfill('0') << std::setw(16) << value;
  return oss.str();
}

int CurrentPid()
{
#ifdef _WIN32
  return _getpid();
#else
  return static_cast<int>(getpid());
#endif
}

std::string QuoteArg(const std::string &arg)
{
  std::string out = "\"";
  for (char c : arg) {
    if (c == '"') {
      out += "\\\"";
    }
    else {
      out += c;
    }
  }
  out += "\"";
  return out;
}

bool IsImaketxTool(const std::filesystem::path &exe)
{
  const std::string stem = ToLowerAscii(exe.stem().string());
  return stem == "imaketx";
}

bool IsCopernicusOpPath(const std::string &path_str)
{
  if (path_str.size() < 3) {
    return false;
  }
  return ToLowerAscii(path_str.substr(0, 3)) == "op:";
}

bool IsUdimPattern(const std::string &path_str)
{
  const std::string lower = ToLowerAscii(path_str);
  return lower.find("<udim>") != std::string::npos || lower.find("%04d") != std::string::npos;
}

}  // namespace

std::filesystem::path GetTxCacheDir()
{
  const std::string override_dir = GetEnvString("CYCLES_TX_CACHE_DIR");
  if (!override_dir.empty()) {
    std::filesystem::path cache_dir(override_dir);
    std::error_code ec;
    std::filesystem::create_directories(cache_dir, ec);
    return cache_dir;
  }
  std::string base = GetEnvString("HOUDINI_TEMP_DIR");
  if (base.empty()) {
    base = GetEnvString("TEMP");
  }
  if (base.empty()) {
    base = GetEnvString("TMP");
  }
  std::filesystem::path cache_dir = base.empty() ? std::filesystem::temp_directory_path() :
                                                   std::filesystem::path(base);
  cache_dir /= "cycles_tx_cache";
  std::error_code ec;
  std::filesystem::create_directories(cache_dir, ec);
  return cache_dir;
}

std::string ComputeTxCacheKey(const std::filesystem::path &source_path,
                              const std::string &colorspace)
{
  std::error_code ec;
  std::filesystem::path canonical = std::filesystem::weakly_canonical(source_path, ec);
  if (ec) {
    canonical = source_path.lexically_normal();
  }
  uint64_t file_size = 0;
  int64_t mtime_ticks = 0;
  if (std::filesystem::exists(source_path, ec) && !ec &&
      std::filesystem::is_regular_file(source_path, ec) && !ec)
  {
    file_size = std::filesystem::file_size(source_path, ec);
    if (ec) {
      file_size = 0;
      ec.clear();
    }
    const auto mtime = std::filesystem::last_write_time(source_path, ec);
    if (!ec) {
      mtime_ticks = static_cast<int64_t>(mtime.time_since_epoch().count());
    }
  }

  std::ostringstream oss;
  oss << canonical.generic_string() << "|" << file_size << "|" << mtime_ticks << "|" << colorspace;
  return FormatHex64(Fnv1a64(oss.str()));
}

std::filesystem::path ResolveTxCachePath(const std::filesystem::path &source_path,
                                         const std::string &colorspace)
{
  const std::string stem = source_path.stem().string();
  const std::string key = ComputeTxCacheKey(source_path, colorspace);
  return GetTxCacheDir() / (stem + "_" + key + ".tx");
}

std::filesystem::path FindMaketxExecutable()
{
#ifdef _WIN32
  const std::vector<std::string> names = {"imaketx.exe", "maketx.exe"};
  const char path_sep = ';';
#else
  const std::vector<std::string> names = {"imaketx", "maketx"};
  const char path_sep = ':';
#endif

  std::vector<std::filesystem::path> dirs;
  for (const char *env_name : {"HFS", "HOUDINI_ROOT"}) {
    const std::string root = GetEnvString(env_name);
    if (!root.empty()) {
      dirs.push_back(std::filesystem::path(root) / "bin");
    }
  }
  const std::string path_env = GetEnvString("PATH");
  std::stringstream ss(path_env);
  std::string entry;
  while (std::getline(ss, entry, path_sep)) {
    if (!entry.empty()) {
      dirs.emplace_back(entry);
    }
  }

  std::error_code ec;
  for (const std::string &name : names) {
    for (const auto &dir : dirs) {
      const std::filesystem::path candidate = dir / name;
      if (std::filesystem::is_regular_file(candidate, ec) && !ec) {
        return candidate;
      }
      ec.clear();
    }
  }
  return {};
}

TxCacheResult EnsureTxCached(const std::filesystem::path &source_path,
                             const std::string &colorspace,
                             bool convert_if_missing)
{
  TxCacheResult result;
  result.resolved_path = source_path;

  const std::string raw = source_path.string();
  if (IsCopernicusOpPath(raw) || IsUdimPattern(raw)) {
    return result;
  }

  std::error_code ec;
  const std::string ext = ToLowerAscii(source_path.extension().string());
  // RAT is decoded by Houdini IMG before the renderer creates image handles.
  // Ptex contains per-face topology and cannot be flattened by maketx.
  if (ext == ".rat" || ext == ".ptx" || ext == ".ptex") {
    return result;
  }
  if (ext == ".tx") {
    result.used_tx = true;
    result.cache_hit = std::filesystem::is_regular_file(source_path, ec);
    return result;
  }

  if (!std::filesystem::is_regular_file(source_path, ec) || ec) {
    result.error = "source_missing";
    return result;
  }

  const std::filesystem::path dst = ResolveTxCachePath(source_path, colorspace);
  if (std::filesystem::is_regular_file(dst, ec) && !ec) {
    result.resolved_path = dst;
    result.used_tx = true;
    result.cache_hit = true;
    return result;
  }

  if (!convert_if_missing) {
    return result;
  }

  const std::filesystem::path tool = FindMaketxExecutable();
  if (tool.empty()) {
    result.error = "maketx_not_found";
    return result;
  }

  result.tool_used = tool.filename().string();
  const std::filesystem::path tmp_dst =
      dst.string() + ".tmp." + std::to_string(CurrentPid()) + ".tx";

  std::string cmd;
  if (IsImaketxTool(tool)) {
    cmd = QuoteArg(tool.string()) + " " + QuoteArg(source_path.string()) + " " +
          QuoteArg(tmp_dst.string()) + " -x 64 -y 64 -F OpenEXR --newer";
    if (!colorspace.empty()) {
      cmd += " -c " + QuoteArg(colorspace) + " linear";
    }
  }
  else {
    cmd = QuoteArg(tool.string()) + " --oiio --tile 64 64 --compression zip --format exr";
    if (!colorspace.empty()) {
      cmd += " --colorconvert " + QuoteArg(colorspace) + " linear";
    }
    cmd += " -o " + QuoteArg(tmp_dst.string()) + " " + QuoteArg(source_path.string());
  }

#ifdef _WIN32
  cmd = "\"" + cmd + "\"";
#endif
  const int rc = std::system(cmd.c_str());
  if (rc != 0 || !std::filesystem::is_regular_file(tmp_dst, ec) || ec) {
    std::filesystem::remove(tmp_dst, ec);
    result.error = "maketx_failed_rc_" + std::to_string(rc);
    return result;
  }

  std::filesystem::rename(tmp_dst, dst, ec);
  if (ec) {
    std::filesystem::remove(tmp_dst, ec);
    if (std::filesystem::is_regular_file(dst, ec)) {
      result.resolved_path = dst;
      result.used_tx = true;
      result.cache_hit = true;
      return result;
    }
    result.error = "rename_failed";
    return result;
  }

  result.resolved_path = dst;
  result.used_tx = true;
  result.cache_hit = false;
  return result;
}

}  // namespace cycles_houdini
