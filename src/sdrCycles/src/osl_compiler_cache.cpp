// SPDX-License-Identifier: Apache-2.0
#include "sdrCycles/osl_compiler_cache.h"

#include <cstdio>
#include <fstream>
#include <functional>
#include <sstream>

namespace houdini_cycles::sdr {

OslCompileResult prepare_osl_compile(const std::filesystem::path &osl_source_path,
                                     const std::filesystem::path &temp_cache_dir,
                                     const std::string &oslc_executable) {
  OslCompileResult result;
  if (osl_source_path.empty() || !std::filesystem::exists(osl_source_path)) {
    result.error = "OSL source file does not exist: " + osl_source_path.string();
    return result;
  }

  std::ifstream in(osl_source_path, std::ios::binary);
  std::ostringstream ss;
  ss << in.rdbuf();
  const size_t content_hash = std::hash<std::string>{}(ss.str());

  char hex_buf[32];
  std::snprintf(hex_buf, sizeof(hex_buf), "%016zx", content_hash);

  const std::filesystem::path cache_root =
      temp_cache_dir.empty() ? std::filesystem::temp_directory_path() / "cycles_osl_cache"
                             : temp_cache_dir;
  result.oso_path = cache_root / (osl_source_path.stem().string() + "_" + hex_buf + ".oso");
  result.cache_hit = std::filesystem::exists(result.oso_path);

  if (!result.cache_hit) {
    result.oslc_args = {
        oslc_executable,
        "-q",
        "-o",
        result.oso_path.string(),
        osl_source_path.string(),
    };
  }
  result.ok = true;
  return result;
}

}  // namespace houdini_cycles::sdr
