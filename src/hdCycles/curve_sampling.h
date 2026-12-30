// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <pxr/imaging/hd/basisCurves.h>
#include <pxr/base/gf/vec2f.h>
#include <pxr/base/gf/vec4f.h>
#include <array>
#include <algorithm>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

// Evaluate USD control points and vertex attributes with the same basis.
// Varying data is linear between knots, independent of the vertex basis.
struct CurveSampling {
  struct Key {
    std::array<int, 4> index;
    std::array<float, 4> weight;
    int left, right;
    float t;
  };
  std::vector<Key> keys;
  std::vector<int> starts;
  int varyingCount = 0;

  explicit CurveSampling(const PXR_NS::HdBasisCurvesTopology &topology)
  {
    using namespace PXR_NS;
    const auto &indices = topology.GetCurveIndices();
    const bool cubic = topology.GetCurveType() == HdTokens->cubic;
    const bool periodic = topology.GetCurveWrap() == HdTokens->periodic;
    const bool bezier = topology.GetCurveBasis() == HdTokens->bezier;
    const bool spline = topology.GetCurveBasis() == HdTokens->bspline;
    const int stride = bezier ? 3 : 1;
    int base = 0;
    for (int n : topology.GetCurveVertexCounts()) {
      starts.push_back(int(keys.size()));
      const auto index = [&](int j) {
        const int k = base + j % n;
        return indices.empty() ? k : (k < int(indices.size()) ? indices[k] : -1);
      };
      if (!cubic || n < 4) {
        for (int j = 0; j < n + int(periodic && n > 1); ++j) {
          const int v = index(j);
          keys.push_back({{v,v,v,v}, {1,0,0,0}, varyingCount+j%n, varyingCount+j%n, 0});
        }
        varyingCount += n;
      }
      else {
        const int segments = periodic ? n / stride : (n - 4) / stride + 1;
        const int count = segments + int(!periodic);
        constexpr int steps = 8;
        for (int j = 0; j <= segments * steps; ++j) {
          const int span = std::min(j / steps, segments - 1);
          const float t = float(j - span * steps) / steps;
          const float u = 1 - t, t2 = t*t, t3 = t2*t;
          const int a = span * stride;
          Key key{{index(a), index(a+1), index(a+2), index(a+3)}, {},
                  varyingCount+span, varyingCount+(span+1)%count, t};
          if (bezier) {
            key.weight = {u*u*u, 3*u*u*t, 3*u*t2, t3};
          }
          else if (spline) {
            key.weight = {u*u*u/6, (4-6*t2+3*t3)/6, (1+3*t+3*t2-3*t3)/6, t3/6};
          }
          else {
            key.weight = {-0.5f*t*u*u, 1-2.5f*t2+1.5f*t3,
                          0.5f*t+2*t2-1.5f*t3, -0.5f*t2*u};
          }
          keys.push_back(key);
        }
        varyingCount += count;
      }
      base += n;
    }
  }

  template<typename T>
  PXR_NS::VtArray<T> evaluate(const PXR_NS::VtArray<T> &values, bool varying = false) const
  {
    if (varying && values.size() != size_t(varyingCount)) return {};
    PXR_NS::VtArray<T> out(keys.size());
    for (size_t i = 0; i < keys.size(); ++i) {
      const Key &k = keys[i];
      if (varying) {
        out[i] = values[k.left]*(1-k.t) + values[k.right]*k.t;
        continue;
      }
      for (int j : k.index) if (size_t(j) >= values.size()) return {};
      out[i] = values[k.index[0]]*k.weight[0];
      for (int j = 1; j < 4; ++j) out[i] += values[k.index[j]]*k.weight[j];
    }
    return out;
  }
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
