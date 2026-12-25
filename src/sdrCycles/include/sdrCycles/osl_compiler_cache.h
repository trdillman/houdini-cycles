// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <filesystem>
#include <string>
#include <vector>

namespace houdini_cycles::sdr {

struct OslCompileResult {
  bool ok = false;
  std::filesystem::path oso_path;
  bool cache_hit = false;
  std::vector<std::string> oslc_args;
  std::string error;
};

// Resolves the $HOUDINI_TEMP_DIR/cycles_osl_cache output path for an .osl shader
// and prepares deterministic oslc compilation arguments.
OslCompileResult prepare_osl_compile(const std::filesystem::path &osl_source_path,
                                     const std::filesystem::path &temp_cache_dir,
                                     const std::string &oslc_executable = "oslc");

}  // namespace houdini_cycles::sdr
