// SPDX-License-Identifier: Apache-2.0
#include "aov_denoise.h"

#include <iostream>

using namespace HdCycles;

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
  auto names = ParseKarmaDenoiseAovs(
      R"([["unrelated",{}],["denoise",{"aovs":["diffuse","key light",12]}]])");
  require(names == std::vector<std::string>({"diffuse", "key light"}),
          "Karma filter parsing lost names or accepted non-string entries");
  require(ParseKarmaDenoiseAovs("{}").empty(), "non-array filter accepted");
  require(DenoiseAovNames(VtValue(std::string("diffuse\tkey\nfill"))) ==
              std::vector<std::string>({"diffuse", "key", "fill"}), "UI name list parsing failed");
  require(DenoiseAovNames(VtValue(VtStringArray({"diffuse", "key light"}))) == names,
          "USD string-array names changed");
  HdRenderPassAovBinding binding;
  binding.aovName = TfToken("diffuse");
  require(AovWantsDenoise(binding, names), "render variable name was ignored");
  binding.aovSettings[TfToken("driver:parameters:aov:cycles:denoise")] = VtValue(false);
  require(!AovWantsDenoise(binding, names), "explicit false did not override the filter list");
  binding.aovSettings[TfToken("driver:parameters:aov:cycles:denoise")] = VtValue(true);
  require(AovWantsDenoise(binding, {}), "explicit true did not request denoising");
  binding.aovSettings.clear();
  binding.aovName = TfToken("internal_name");
  binding.aovSettings[TfToken("driver:parameters:aov:husk:name")] = VtValue(std::string("key light"));
  require(AovWantsDenoise(binding, names), "husk AOV alias was ignored");
  require(DenoiseAovNamed(binding, {"key light_denoise"}, "_denoise"),
          "separate denoised-copy convention was ignored");
  std::cout << "AOV denoising selection contracts " << (failures ? "FAILED" : "passed") << '\n';
  return failures ? 1 : 0;
}
