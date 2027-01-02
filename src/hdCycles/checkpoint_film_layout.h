/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include "config.h"
#include "session/buffers.h"
#include <iomanip>
#include <limits>
#include <locale>
#include <sstream>

inline std::string CheckpointFilmLayout(const CCL_NS::BufferParams &params)
{
  std::ostringstream out;
  out.imbue(std::locale::classic());
  out << std::setprecision(std::numeric_limits<float>::max_digits10)
      << params.width << ',' << params.height << ',' << params.window_x << ',' << params.window_y
      << ',' << params.window_width << ',' << params.window_height << ',' << params.full_x << ','
      << params.full_y << ',' << params.full_width << ',' << params.full_height << ',' << params.offset
      << ',' << params.stride << ',' << params.pass_stride << ',' << params.samples << ','
      << params.exposure << ',' << params.use_approximate_shadow_catcher << ','
      << params.use_transparent_background << ',' << std::quoted(params.layer.string()) << ','
      << std::quoted(params.view.string());
  for (const CCL_NS::BufferPass &pass : params.passes) {
    out << ';' << int(pass.type) << ',' << int(pass.mode) << ',' << pass.offset << ','
        << pass.include_albedo << ',' << std::quoted(pass.name.string()) << ','
        << std::quoted(pass.lightgroup.string()) << ',' << std::quoted(pass.lpe.string());
  }
  return out.str();
}
