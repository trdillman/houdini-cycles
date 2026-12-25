// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <string>
#include <vector>

namespace houdini_cycles::bridge {

// Cycles supports up to 8 4-channel Cryptomatte layers (16 ranks).
inline constexpr int kMaxCryptomatteDepth = 8;

enum class AovDataType {
  Float,
  Float3,
  Float4,
  Half3,
  Half4,
};

struct AovPassSpec {
  std::string usd_name;        // e.g. "color", "depth", "N", "P", "motion", "cryptoObject"
  std::string cycles_pass;     // e.g. "combined", "depth", "normal", "position", "vector"
  std::string light_group;     // optional light-group suffix
  AovDataType data_type = AovDataType::Half4;
  bool force_float32 = false;  // Depth, Position, Vector, Cryptomatte must remain float32
};

struct CryptomatteLayer {
  std::string type;  // "object", "material", "asset"
  int layer = 0;
};

bool parse_cryptomatte_aov(const std::string &token, CryptomatteLayer *parsed);
std::string cryptomatte_aov_token(const std::string &type, int layer);
int cryptomatte_aov_depth(const std::vector<std::string> &aovs, std::string *error = nullptr);

// Canonical USD RenderVar / Direct AOV token -> Cycles pass mapping.
// Preserves R124 invariant: Depth is ALWAYS float32 even when half precision is requested.
bool resolve_aov_pass(const std::string &token,
                      bool prefer_half,
                      AovPassSpec *out_spec,
                      std::string *error = nullptr);

}  // namespace houdini_cycles::bridge
