// SPDX-License-Identifier: Apache-2.0
#include "cycles_bridge/aov_cryptomatte_registry.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <map>
#include <set>

namespace houdini_cycles::bridge {

namespace {
std::string to_lower(std::string s) {
  std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) {
    return static_cast<char>(std::tolower(c));
  });
  return s;
}
}  // namespace

bool parse_cryptomatte_aov(const std::string &token, CryptomatteLayer *parsed) {
  const std::string lower = to_lower(token);
  const std::string prefix = "cryptomatte_";
  if (lower.rfind(prefix, 0) != 0) {
    return false;
  }
  const std::string rest = lower.substr(prefix.size());
  for (const char *kind : {"object", "material", "asset"}) {
    const std::string k(kind);
    if (rest == k) {
      if (parsed) {
        parsed->type = k;
        parsed->layer = 0;
      }
      return true;
    }
    if (rest.rfind(k, 0) == 0 && rest.size() == k.size() + 2) {
      const char d0 = rest[k.size()];
      const char d1 = rest[k.size() + 1];
      if (std::isdigit(static_cast<unsigned char>(d0)) &&
          std::isdigit(static_cast<unsigned char>(d1))) {
        const int layer = (d0 - '0') * 10 + (d1 - '0');
        if (layer == 0) {
          // Reject explicit "00" so layer 0 has a single canonical spelling.
          return false;
        }
        if (parsed) {
          parsed->type = k;
          parsed->layer = layer;
        }
        return true;
      }
    }
  }
  return false;
}

std::string cryptomatte_aov_token(const std::string &type, int layer) {
  if (layer <= 0) {
    return "cryptomatte_" + type;
  }
  char buf[8];
  std::snprintf(buf, sizeof(buf), "%02d", layer);
  return "cryptomatte_" + type + buf;
}

int cryptomatte_aov_depth(const std::vector<std::string> &aovs, std::string *error) {
  std::map<std::string, std::set<int>> layers_by_type;
  for (const std::string &aov : aovs) {
    CryptomatteLayer parsed;
    if (parse_cryptomatte_aov(aov, &parsed)) {
      if (parsed.layer >= kMaxCryptomatteDepth) {
        if (error) *error = "Cryptomatte layer exceeds max depth (8): " + aov;
        return -1;
      }
      layers_by_type[parsed.type].insert(parsed.layer);
    }
  }
  if (layers_by_type.empty()) {
    return 0;
  }
  int expected_depth = -1;
  for (const auto &[type, layers] : layers_by_type) {
    int depth = static_cast<int>(layers.size());
    for (int i = 0; i < depth; ++i) {
      if (layers.find(i) == layers.end()) {
        if (error) *error = "Non-contiguous Cryptomatte layers for type: " + type;
        return -1;
      }
    }
    if (expected_depth < 0) {
      expected_depth = depth;
    } else if (expected_depth != depth) {
      if (error) *error = "Mismatched Cryptomatte layer depths across enabled types.";
      return -1;
    }
  }
  return expected_depth;
}

bool resolve_aov_pass(const std::string &token,
                      bool prefer_half,
                      AovPassSpec *out_spec,
                      std::string *error) {
  if (!out_spec) {
    return false;
  }
  const std::string lower = to_lower(token);
  AovPassSpec spec;
  spec.usd_name = token;

  // Light group AOV: "lightgroup:<name>" or "combined_<name>"
  if (lower.rfind("lightgroup:", 0) == 0 && token.size() > 11) {
    spec.cycles_pass = "combined";
    spec.light_group = token.substr(11);
    spec.data_type = prefer_half ? AovDataType::Half4 : AovDataType::Float4;
    *out_spec = spec;
    return true;
  }

  // Cryptomatte (always float32 RGBA)
  CryptomatteLayer crypto;
  if (parse_cryptomatte_aov(token, &crypto)) {
    if (crypto.layer >= kMaxCryptomatteDepth) {
      if (error) *error = "Cryptomatte layer out of range: " + token;
      return false;
    }
    spec.cycles_pass = lower;
    spec.data_type = AovDataType::Float4;
    spec.force_float32 = true;
    *out_spec = spec;
    return true;
  }

  // Standard passes
  if (lower == "color" || lower == "beauty" || lower == "combined" || lower == "rgba") {
    spec.cycles_pass = "combined";
    spec.data_type = prefer_half ? AovDataType::Half4 : AovDataType::Float4;
  } else if (lower == "depth" || lower == "z" || lower == "zdepth" || lower == "linear_depth") {
    // R124 invariant: Depth is always float32 even if half precision was requested.
    spec.cycles_pass = "depth";
    spec.data_type = AovDataType::Float;
    spec.force_float32 = true;
  } else if (lower == "n" || lower == "normal") {
    spec.cycles_pass = "normal";
    spec.data_type = AovDataType::Float3;
    spec.force_float32 = true;
  } else if (lower == "p" || lower == "position" || lower == "point") {
    spec.cycles_pass = "position";
    spec.data_type = AovDataType::Float3;
    spec.force_float32 = true;
  } else if (lower == "motion" || lower == "vector" || lower == "velocity") {
    spec.cycles_pass = "vector";
    spec.data_type = AovDataType::Float4;
    spec.force_float32 = true;
  } else if (lower == "diffuse_direct" || lower == "diffuse_indirect" ||
             lower == "glossy_direct" || lower == "glossy_indirect" ||
             lower == "transmission_direct" || lower == "transmission_indirect" ||
             lower == "volume_direct" || lower == "volume_indirect" ||
             lower == "emission" || lower == "shadow_catcher" ||
             lower == "denoising_albedo" || lower == "denoising_normal") {
    spec.cycles_pass = lower;
    spec.data_type = prefer_half ? AovDataType::Half3 : AovDataType::Float3;
  } else {
    if (error) *error = "Unsupported Cycles AOV token: " + token;
    return false;
  }

  *out_spec = spec;
  return true;
}

}  // namespace houdini_cycles::bridge
