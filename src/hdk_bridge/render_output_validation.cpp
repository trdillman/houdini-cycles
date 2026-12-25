/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/render_output_validation.h"

#include <atomic>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <stdexcept>

namespace ccl::houdini {

void ensure_render_output_parent_directory(const std::string &path)
{
  const std::filesystem::path parent = std::filesystem::path(path).parent_path();
  if (parent.empty()) {
    return;
  }

  std::error_code create_error;
  std::filesystem::create_directories(parent, create_error);

  std::error_code type_error;
  const bool is_directory = std::filesystem::is_directory(parent, type_error);
  if (create_error || type_error || !is_directory) {
    const std::error_code &error = create_error ? create_error : type_error;
    const std::string detail = error ? ": " + error.message() : std::string();
    throw std::runtime_error("Direct Cycles could not create output directory '" +
                             parent.string() + "' for '" + path + "'" + detail);
  }
}

void validate_finite_render_pixels(const float *pixels, const size_t count)
{
  if (!pixels || count == 0) {
    throw std::invalid_argument("Direct Cycles render produced no pixels");
  }
  for (size_t index = 0; index < count; ++index) {
    if (!std::isfinite(pixels[index])) {
      throw std::runtime_error("Direct Cycles render produced non-finite pixels");
    }
  }
}

void validate_cryptomatte_render_pixels(const float *pixels, const size_t pixel_count)
{
  if (!pixels || pixel_count == 0) {
    throw std::invalid_argument("Direct Cycles render produced no Cryptomatte pixels");
  }
  for (size_t pixel = 0; pixel < pixel_count; ++pixel) {
    /* Cryptomatte identifiers use the specification's safe uint32-to-float conversion,
     * which clamps the exponent away from NaN and infinity. Preserve those finite bit
     * patterns exactly, but reject malformed identifiers before writing the EXR. */
    for (const size_t channel : {size_t(0), size_t(2)}) {
      if (!std::isfinite(pixels[pixel * 4 + channel])) {
        throw std::runtime_error(
            "Direct Cycles render produced non-finite Cryptomatte identifier pixels");
      }
    }
    for (const size_t channel : {size_t(1), size_t(3)}) {
      const float coverage = pixels[pixel * 4 + channel];
      if (!std::isfinite(coverage) || coverage < 0.0f || coverage > 1.0f) {
        throw std::runtime_error(
            "Direct Cycles render produced invalid Cryptomatte coverage pixels");
      }
    }
  }
}

void validate_written_render_output(const std::string &path, const bool written_by_current_session)
{
  if (!written_by_current_session) {
    throw std::runtime_error(
        "Direct Cycles did not write a fresh output from the current render session");
  }
  std::error_code error;
  const bool exists = std::filesystem::is_regular_file(path, error);
  const uintmax_t size = exists ? std::filesystem::file_size(path, error) : 0;
  if (error || !exists || size == 0) {
    throw std::runtime_error("Direct Cycles output is missing or empty after rendering: " + path);
  }
}

RenderOutputTransaction::~RenderOutputTransaction()
{
  /* Only remove our own known files. In particular, never delete a backup after failed rollback. */
  for (const Entry &entry : entries_) {
    std::error_code error;
    std::filesystem::remove(entry.staged, error);
    if (!preserve_backups_) {
      std::filesystem::remove(entry.backup, error);
      std::filesystem::remove(entry.directory, error);
    }
  }
}

std::string RenderOutputTransaction::stage(const std::string &destination)
{
  if (committed_) {
    throw std::logic_error("Direct Cycles output transaction has already committed");
  }
  ensure_render_output_parent_directory(destination);
  const std::filesystem::path path = std::filesystem::absolute(destination).lexically_normal();
  for (const Entry &entry : entries_) {
    if (std::filesystem::path(entry.destination) == path) {
      throw std::invalid_argument("Direct Cycles output transaction repeats destination: " +
                                  destination);
    }
  }

  static std::atomic<unsigned long long> sequence{0};
  const auto timestamp = std::chrono::steady_clock::now().time_since_epoch().count();
  Entry entry;
  entry.destination = path.string();
  /* Reserving a directory atomically avoids races with another writer and keeps the original
   * extension on the staged image, so OpenImageIO selects the same encoder. */
  for (int attempt = 0; attempt < 100; ++attempt) {
    const std::filesystem::path directory = path.parent_path() /
        (".cycles-output-" + std::to_string(timestamp) + "-" +
         std::to_string(sequence.fetch_add(1)));
    std::error_code error;
    if (std::filesystem::create_directory(directory, error)) {
      entry.directory = directory.string();
      entry.staged = (directory / path.filename()).string();
      entry.backup = (directory / "previous-output").string();
      entries_.push_back(entry);
      return entry.staged;
    }
    if (error) {
      throw std::runtime_error("Direct Cycles could not stage output '" + destination +
                               "': " + error.message());
    }
  }
  throw std::runtime_error("Direct Cycles could not reserve staging directory for '" + destination +
                           "'");
}

void RenderOutputTransaction::commit()
{
  if (committed_) {
    throw std::logic_error("Direct Cycles output transaction has already committed");
  }
  /* Check every staged deliverable before touching the existing set. */
  for (const Entry &entry : entries_) {
    validate_written_render_output(entry.staged, true);
  }
  try {
    for (Entry &entry : entries_) {
      std::error_code error;
      const std::filesystem::file_status status =
          std::filesystem::symlink_status(entry.destination, error);
      if (error && error != std::errc::no_such_file_or_directory) {
        throw std::runtime_error("Direct Cycles could not inspect output '" + entry.destination +
                                 "': " + error.message());
      }
      if (std::filesystem::exists(status)) {
        if (!std::filesystem::is_regular_file(status)) {
          throw std::runtime_error("Direct Cycles output destination is not a regular file: " +
                                   entry.destination);
        }
        std::filesystem::rename(entry.destination, entry.backup, error);
        if (error) {
          throw std::runtime_error("Direct Cycles could not preserve previous output '" +
                                   entry.destination + "': " + error.message());
        }
        entry.backed_up = true;
      }
      std::filesystem::rename(entry.staged, entry.destination, error);
      if (error) {
        throw std::runtime_error("Direct Cycles could not publish output '" + entry.destination +
                                 "': " + error.message());
      }
      entry.published = true;
    }
  }
  catch (const std::exception &failure) {
    std::string rollback_errors;
    for (auto it = entries_.rbegin(); it != entries_.rend(); ++it) {
      Entry &entry = *it;
      std::error_code error;
      if (entry.published) {
        std::filesystem::remove(entry.destination, error);
        if (error) {
          rollback_errors += " Could not remove new output '" + entry.destination + "': " +
                             error.message() + ".";
          if (entry.backed_up) {
            rollback_errors += " Previous output retained at '" + entry.backup + "'.";
          }
          continue;
        }
        entry.published = false;
      }
      if (entry.backed_up) {
        std::filesystem::rename(entry.backup, entry.destination, error);
        if (error) {
          rollback_errors += " Could not restore '" + entry.destination + "'; previous output "
                             "retained at '" + entry.backup + "': " + error.message() + ".";
        }
        else {
          entry.backed_up = false;
        }
      }
    }
    preserve_backups_ = !rollback_errors.empty();
    throw std::runtime_error(std::string(failure.what()) +
                             (preserve_backups_ ? "; rollback incomplete:" + rollback_errors :
                                                  "; previous output set restored"));
  }
  committed_ = true;
}

}  // namespace ccl::houdini
