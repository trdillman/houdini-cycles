/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-FileCopyrightText: 2026 hdCycles contributors
 *
 * SPDX-License-Identifier: Apache-2.0
 *
 * RAT conversion adapted from hcycles-cycles houdini_image.cpp, pinned at
 * 8f2b049e38bd703d75c3b214f71c2d7c955f6026. */

#include "houdini_image.h"
#include "cycles_houdini/tx_cache.h"

#ifdef HDCYCLES_WITH_HOUDINI_IMG_TEXTURES
#  include <IMG/IMG_File.h>
#endif

#include <algorithm>
#include <atomic>
#include <cctype>
#include <filesystem>
#include <mutex>
#include <iomanip>
#include <sstream>
#include <stdexcept>
#include <vector>
#ifdef _WIN32
#  include <process.h>
#else
#  include <unistd.h>
#endif

namespace HdCycles {
namespace {
namespace fs = std::filesystem;

std::string Lower(std::string text)
{
  std::transform(text.begin(), text.end(), text.begin(), [](unsigned char c) {
    return static_cast<char>(std::tolower(c));
  });
  return text;
}

bool IsRat(const std::string &filename)
{
  return Lower(fs::path(filename).extension().string()) == ".rat";
}

bool Nonempty(const fs::path &path)
{
  std::error_code ec;
  return fs::is_regular_file(path, ec) && !ec && fs::file_size(path, ec) > 0 && !ec;
}

std::string StampKey(const std::string &stamp)
{
  uint64_t value = 14695981039346656037ULL;
  for (unsigned char c : stamp) value = (value ^ c) * 1099511628211ULL;
  std::ostringstream stream;
  stream << std::hex << std::setfill('0') << std::setw(16) << value;
  return stream.str();
}

void Convert(const fs::path &source, const fs::path &destination)
{
#ifndef HDCYCLES_WITH_HOUDINI_IMG_TEXTURES
  throw std::runtime_error("RAT decoding requires Houdini IMG/PXL/TIL libraries: " +
                           source.string());
#else
  static std::mutex mutex;
  static std::atomic<unsigned long long> serial{0};
#ifdef _WIN32
  const int pid = _getpid();
#else
  const int pid = static_cast<int>(getpid());
#endif
  const std::lock_guard<std::mutex> lock(mutex);
  if (Nonempty(destination)) {
    return;
  }
  // Keep a real EXR suffix: IMG chooses the writer by extension. EXR preserves
  // HDR values and alpha, rather than quantizing RAT samples through a bitmap.
  const fs::path temporary = destination.parent_path() /
      (destination.stem().string() + "." + std::to_string(pid) + "." +
       std::to_string(serial.fetch_add(1)) +
       ".tmp.exr");
  if (!IMG_File::copyToFile(source.string().c_str(), temporary.string().c_str()) ||
      !Nonempty(temporary))
  {
    std::error_code ec;
    fs::remove(temporary, ec);
    throw std::runtime_error("Houdini IMG could not decode RAT texture: " + source.string());
  }
  std::error_code ec;
  fs::rename(temporary, destination, ec);
  if (ec) {
    fs::remove(temporary, ec);
    if (!Nonempty(destination)) {
      throw std::runtime_error("Could not publish decoded RAT texture: " + destination.string());
    }
  }
#endif
}
}  // namespace

std::string ResolveHoudiniRatImage(const std::string &filename)
{
  if (!IsRat(filename)) {
    return filename;
  }
  const fs::path source(filename);
  const std::string lower = Lower(filename);
  size_t token_pos = lower.find("<udim>");
  size_t token_size = 6;
  bool uvtile = false;
  if (token_pos == std::string::npos) {
    token_pos = lower.find("<uvtile>");
    token_size = 8;
    uvtile = token_pos != std::string::npos;
  }
  if (token_pos == std::string::npos) {
    token_pos = lower.find("%04d");
    token_size = 4;
  }
  const fs::path cache = cycles_houdini::GetTxCacheDir() / "rat";
  std::error_code ec;
  fs::create_directories(cache, ec);
  if (ec) {
    throw std::runtime_error("Could not create RAT texture cache: " + cache.string());
  }
  if (token_pos == std::string::npos) {
    if (!Nonempty(source)) {
      throw std::runtime_error("RAT texture is missing or empty: " + filename);
    }
    const fs::path destination = cache /
        (cycles_houdini::ComputeTxCacheKey(source, "rat-exr-v1") + ".exr");
    Convert(source, destination);
    return destination.string();
  }

  const std::string name = source.filename().string();
  const size_t name_token = Lower(name).find(lower.substr(token_pos, token_size));
  if (name_token == std::string::npos) {
    throw std::runtime_error("RAT tile token must be in the filename: " + filename);
  }
  const std::string prefix = name.substr(0, name_token);
  const std::string suffix = name.substr(name_token + token_size);
  std::vector<std::pair<std::string, fs::path>> tiles;
  const fs::path directory = source.parent_path().empty() ? fs::path(".") : source.parent_path();
  for (const auto &entry : fs::directory_iterator(directory, ec)) {
    const std::string tile_name = entry.path().filename().string();
    if (tile_name.size() <= prefix.size() + suffix.size() ||
        (!uvtile && tile_name.size() != prefix.size() + 4 + suffix.size()) ||
        tile_name.compare(0, prefix.size(), prefix) != 0 ||
        tile_name.compare(tile_name.size() - suffix.size(), suffix.size(), suffix) != 0)
    {
      continue;
    }
    std::string tile = tile_name.substr(prefix.size(), tile_name.size() - prefix.size() - suffix.size());
    if (uvtile) {
      const size_t split = tile.find("_v");
      if (tile[0] != 'u' || split == std::string::npos) continue;
      const auto parse = [](const std::string &value) -> unsigned int {
        if (value.empty() || value.size() > 9 ||
            !std::all_of(value.begin(), value.end(), [](unsigned char c) { return std::isdigit(c) != 0; })) return 0;
        return static_cast<unsigned int>(std::stoul(value));
      };
      const unsigned int u = parse(tile.substr(1, split - 1));
      const unsigned int v = parse(tile.substr(split + 2));
      // Cycles' UVTILE names are one-based and UDIMs have ten columns.
      if (u < 1 || u > 10 || v < 1 || v > 900) continue;
      const unsigned int id = 1001 + (u - 1) + 10 * (v - 1);
      if (id > 9999) continue;
      tile = std::to_string(id);
    }
    if (tile >= "1001" && std::all_of(tile.begin(), tile.end(), [](unsigned char c) {
          return std::isdigit(c) != 0;
        }) && Nonempty(entry.path()))
    {
      tiles.emplace_back(tile, entry.path());
    }
  }
  if (ec || tiles.empty()) {
    throw std::runtime_error("RAT tile pattern has no readable tiles: " + filename);
  }
  std::sort(tiles.begin(), tiles.end());
  for (size_t i = 1; i < tiles.size(); ++i) {
    if (tiles[i - 1].first == tiles[i].first) {
      throw std::runtime_error("RAT tile pattern has duplicate aliases for tile " +
                               tiles[i].first + ": " + filename);
    }
  }
  // A common directory key changes when any source tile changes. Keep the
  // authored UDIM IDs; changing the pattern alone must not relabel tiles.
  std::string stamp;
  for (const auto &[tile, path] : tiles) {
    stamp += tile + cycles_houdini::ComputeTxCacheKey(path, "rat-exr-v1");
  }
  const std::string key = StampKey("rat-udim-v1" + stamp);
  for (const auto &[tile, path] : tiles) {
    Convert(path, cache / (key + "." + tile + ".exr"));
  }
  return (cache / (key + ".<UDIM>.exr")).string();
}

std::string HoudiniRatImageWrap(const std::string &filename)
{
#ifdef HDCYCLES_WITH_HOUDINI_IMG_TEXTURES
  if (IsRat(filename) && filename.find('<') == std::string::npos &&
      filename.find("%04d") == std::string::npos)
  {
    const IMG_FilePtr file = IMG_File::open(filename.c_str());
    return file ? file->getFileOption("swrap").toStdString() : std::string();
  }
#endif
  return {};
}
}  // namespace HdCycles
