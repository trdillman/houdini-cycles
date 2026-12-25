/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <cstddef>
#include <string>
#include <vector>

namespace ccl::houdini {

void ensure_render_output_parent_directory(const std::string &path);
void validate_finite_render_pixels(const float *pixels, size_t count);
void validate_cryptomatte_render_pixels(const float *pixels, size_t pixel_count);
void validate_written_render_output(const std::string &path, bool written_by_current_session);

/* Stage a complete frame beside its destinations before replacing any previous output. A failed
 * publication restores the old set; backups are retained and named in the error if restoration
 * itself fails. This is an in-process transaction, not crash-atomic multi-file publication. */
class RenderOutputTransaction {
 public:
  RenderOutputTransaction() = default;
  ~RenderOutputTransaction();
  RenderOutputTransaction(const RenderOutputTransaction &) = delete;
  RenderOutputTransaction &operator=(const RenderOutputTransaction &) = delete;

  std::string stage(const std::string &destination);
  void commit();

 private:
  struct Entry {
    std::string destination;
    std::string directory;
    std::string staged;
    std::string backup;
    bool backed_up = false;
    bool published = false;
  };
  std::vector<Entry> entries_;
  bool committed_ = false;
  bool preserve_backups_ = false;
};

}  // namespace ccl::houdini
