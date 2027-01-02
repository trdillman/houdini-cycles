/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include "graph/node_type.h"
#include "material_catalog_util.h"

#include <UT/UT_Ramp.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/vt/array.h>
#include <pxr/base/vt/value.h>

#include <cmath>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

namespace hdcycles_ramps {
using Parameters = std::map<pxr::TfToken, pxr::VtValue>;
inline constexpr size_t kSamples = 256;

inline UT_SPLINE_BASIS Basis(const std::string &name)
{
  if (name == "constant") return UT_SPLINE_CONSTANT;
  if (name == "linear") return UT_SPLINE_LINEAR;
  if (name == "catmull-rom") return UT_SPLINE_CATMULL_ROM;
  if (name == "monotonecubic") return UT_SPLINE_MONOTONECUBIC;
  if (name == "bezier") return UT_SPLINE_BEZIER;
  if (name == "bspline") return UT_SPLINE_BSPLINE;
  if (name == "hermite") return UT_SPLINE_HERMITE;
  throw std::invalid_argument("unsupported Houdini ramp basis '" + name + "'");
}

inline std::vector<UT_SPLINE_BASIS> Bases(const pxr::VtValue &value, size_t count)
{
  if (value.IsHolding<pxr::TfToken>()) {
    return std::vector<UT_SPLINE_BASIS>(count, Basis(value.UncheckedGet<pxr::TfToken>().GetString()));
  }
  if (value.IsHolding<std::string>()) {
    return std::vector<UT_SPLINE_BASIS>(count, Basis(value.UncheckedGet<std::string>()));
  }
  std::vector<UT_SPLINE_BASIS> result;
  if (value.IsHolding<pxr::VtTokenArray>()) {
    for (const auto &token : value.UncheckedGet<pxr::VtTokenArray>()) {
      result.push_back(Basis(token.GetString()));
    }
  }
  else if (value.IsHolding<pxr::VtStringArray>()) {
    for (const auto &token : value.UncheckedGet<pxr::VtStringArray>()) {
      result.push_back(Basis(token));
    }
  }
  else {
    throw std::invalid_argument("Houdini ramp basis must be token, string, token[] or string[]");
  }
  if (result.size() != count) {
    throw std::invalid_argument("Houdini ramp basis count differs from knot count");
  }
  return result;
}

// HUSD represents a ramp as an integer count plus three named sidecars. Consume
// that complete representation only for an actual native array socket. Baked
// Cycles arrays remain untouched. UT_Ramp is also used by the classic extractor;
// it preserves Houdini's endpoint, per-knot basis and RGB interpolation behavior.
inline Parameters Normalize(const ccl::NodeType &type, const Parameters &authored)
{
  Parameters result = authored;
  for (const auto &[name, value] : authored) {
    std::string runtime_name;
    if (!hdcycles_catalog::DecodeCyclesAuthoringName(name.GetString(), &runtime_name)) continue;
    const ccl::SocketType *socket = type.find_input(ccl::ustring(runtime_name));
    if (!socket || (socket->type != ccl::SocketType::FLOAT_ARRAY &&
                    socket->type != ccl::SocketType::COLOR_ARRAY &&
                    socket->type != ccl::SocketType::VECTOR_ARRAY)) continue;
    const pxr::TfToken basis_name(name.GetString() + "_basis");
    const pxr::TfToken keys_name(name.GetString() + "_keys");
    const pxr::TfToken values_name(name.GetString() + "_values");
    const auto basis = authored.find(basis_name);
    const auto keys = authored.find(keys_name);
    const auto values = authored.find(values_name);
    const bool has_sidecars = basis != authored.end() || keys != authored.end() || values != authored.end();
    if (!has_sidecars && !value.IsHolding<int>()) continue;
    if (!value.IsHolding<int>() || value.UncheckedGet<int>() < 1 ||
        basis == authored.end() || keys == authored.end() || values == authored.end() ||
        !keys->second.IsHolding<pxr::VtFloatArray>()) {
      throw std::invalid_argument("incomplete or conflicting Houdini ramp '" + name.GetString() + "'");
    }
    const size_t count = size_t(value.UncheckedGet<int>());
    const auto &positions = keys->second.UncheckedGet<pxr::VtFloatArray>();
    const bool scalar = socket->type == ccl::SocketType::FLOAT_ARRAY;
    if (positions.size() != count ||
        (scalar && (!values->second.IsHolding<pxr::VtFloatArray>() ||
                    values->second.UncheckedGet<pxr::VtFloatArray>().size() != count)) ||
        (!scalar && (!values->second.IsHolding<pxr::VtVec3fArray>() ||
                     values->second.UncheckedGet<pxr::VtVec3fArray>().size() != count))) {
      throw std::invalid_argument("Houdini ramp knot/value shape mismatch '" + name.GetString() + "'");
    }
    const auto bases = Bases(basis->second, count);
    UT_Ramp ramp;
    ramp.clearAndDestroy();
    ramp.setColorType(UT_RGB);
    for (size_t i = 0; i < count; ++i) {
      if (!std::isfinite(positions[i]) || (i && positions[i] < positions[i - 1])) {
        throw std::invalid_argument("Houdini ramp keys must be finite and ordered");
      }
      float channels[4];
      if (scalar) {
        channels[0] = channels[1] = channels[2] = channels[3] =
            values->second.UncheckedGet<pxr::VtFloatArray>()[i];
      }
      else {
        const auto &color = values->second.UncheckedGet<pxr::VtVec3fArray>()[i];
        channels[0] = color[0]; channels[1] = color[1]; channels[2] = color[2]; channels[3] = 1.0f;
      }
      for (const float channel : channels) {
        if (!std::isfinite(channel)) throw std::invalid_argument("Houdini ramp values must be finite");
      }
      ramp.addNode(positions[i], channels, bases[i]);
    }
    ramp.ensureRampIsBuilt();
    pxr::VtFloatArray floats(scalar ? kSamples : 0);
    pxr::VtVec3fArray colors(scalar ? 0 : kSamples);
    for (size_t i = 0; i < kSamples; ++i) {
      float sample[4];
      ramp.rampLookup(double(i) / double(kSamples - 1), sample);
      for (int channel = 0; channel < (scalar ? 1 : 3); ++channel) {
        if (!std::isfinite(sample[channel])) throw std::invalid_argument("Houdini ramp evaluated nonfinite values");
      }
      if (scalar) floats[i] = sample[0];
      else colors[i] = pxr::GfVec3f(sample[0], sample[1], sample[2]);
    }
    result[name] = scalar ? pxr::VtValue(floats) : pxr::VtValue(colors);
    result.erase(basis_name);
    result.erase(keys_name);
    result.erase(values_name);
  }
  return result;
}
}  // namespace hdcycles_ramps
