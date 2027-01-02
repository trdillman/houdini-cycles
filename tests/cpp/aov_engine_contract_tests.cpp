// SPDX-License-Identifier: Apache-2.0
#include "scene/pass.h"
#include "session/buffers.h"

#include <iostream>

using namespace ccl;

int main()
{
  int failures = 0;
  const auto require = [&](bool condition, const char *message)
  {
    if (!condition)
    {
      ++failures;
      std::cerr << message << '\n';
    }
  };
  require(Pass::get_info(PASS_LPE).support_denoise, "LPE pass is not denoisable");
  require(Pass::is_denoised_on_request(PASS_LPE, false), "LPE automatically denoises without a request");
  require(Pass::is_denoised_on_request(PASS_COMBINED, true), "light groups lost on-request semantics");
  require(!Pass::is_denoised_on_request(PASS_COMBINED, false), "beauty stopped automatically denoising");
  require(!Pass::get_info(PASS_DEPTH).support_denoise, "depth unexpectedly denoises");
  require(!Pass::get_info(PASS_DIFFUSE, PassMode::NOISY).is_written,
          "noisy diffuse sum unexpectedly owns accumulation storage");
  require(Pass::get_info(PASS_DIFFUSE, PassMode::DENOISED).is_written,
          "denoised diffuse sum has no output storage");

  BufferParams params;
  const auto add = [&](const char *expression, PassMode mode, int offset, const char *group = "")
  {
    BufferPass pass;
    pass.type = PASS_LPE;
    pass.mode = mode;
    pass.lpe = ustring(expression);
    pass.lightgroup = ustring(group);
    pass.offset = offset;
    params.passes.push_back(std::move(pass));
  };
  add("C<RD>L", PassMode::NOISY, 0);
  add("C<RG>L", PassMode::NOISY, 3);
  add("C<RD>L", PassMode::DENOISED, 6);
  add("C<RG>L", PassMode::DENOISED, 9);
  add("C<RD>L", PassMode::DENOISED, 12, "key");
  require(params.find_pass(PASS_LPE, PassMode::NOISY) == nullptr,
          "type-only lookup selected an arbitrary LPE");
  const auto offset = [&](const char *expr, PassMode mode, const char *group = "")
  {
    const auto *pass = params.find_pass(PASS_LPE, mode, ustring(group), ustring(expr));
    return pass ? pass->offset : -1;
  };
  require(offset("C<RD>L", PassMode::NOISY) == 0, "noisy diffuse source changed");
  require(offset("C<RG>L", PassMode::NOISY) == 3, "different LPE sources collided");
  require(offset("C<RD>L", PassMode::DENOISED) == 6, "denoised diffuse read noisy or glossy data");
  require(offset("C<RG>L", PassMode::DENOISED) == 9, "denoised glossy read diffuse data");
  require(offset("C<RD>L", PassMode::DENOISED, "key") == 12, "light-group identity was ignored");
  require(offset("CO", PassMode::DENOISED) == -1, "unknown expression silently aliased a pass");
  require(params.passes[0] != params.passes[1], "buffer equality ignored expression identity");
  std::cout << "Actual Cycles per-pass identity contracts " << (failures ? "FAILED" : "passed") << '\n';
  return failures ? 1 : 0;
}
