// SPDX-License-Identifier: Apache-2.0
#include "aov_pass_cache.h"

#include <iostream>

int main()
{
  hdcycles::AovPassCache cache;
  int creations = 0;
  int failures = 0;
  const auto acquire = [&](hdcycles::AovPassKey key, const std::string &name)
  {
    return cache.Acquire(key, name, [&] { ++creations; });
  };
  const auto require = [&](bool condition, const char *message)
  {
    if (!condition)
    {
      ++failures;
      std::cerr << message << '\n';
    }
  };
  hdcycles::AovPassKey noisy{100, 0, false, "", "C<RD>L"};
  require(acquire(noisy, "diffuse") == "diffuse", "first output identity changed");
  require(acquire(noisy, "alias") == "diffuse", "same expression failed to reuse its pass");
  auto denoised = noisy;
  denoised.mode = 1;
  require(acquire(denoised, "diffuse_denoise") == "diffuse_denoise", "noisy and denoised slots merged");
  auto glossy = denoised;
  glossy.expression = "C<RG>L";
  require(acquire(glossy, "glossy_denoise") == "glossy_denoise", "different LPEs merged");
  auto group = noisy;
  group.lightgroup = "key";
  require(acquire(group, "key") == "key", "light group identity was ignored");
  auto albedo = denoised;
  albedo.includeAlbedo = true;
  require(acquire(albedo, "with_albedo") == "with_albedo", "albedo convention was ignored");
  auto type = noisy;
  ++type.type;
  require(acquire(type, "other_type") == "other_type", "pass type identity was ignored");
  require(creations == 6, "aliases allocated extra passes or distinct outputs were lost");
  return failures ? 1 : 0;
}
