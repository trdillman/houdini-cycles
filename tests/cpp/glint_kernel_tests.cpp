/* SPDX-FileCopyrightText: 2026 hdCycles contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Statistical cases adapted from Devanshu Tak's hcycles-cycles
 * kernel_microfacet_glint_test.cpp at 8f2b049e38bd703d75c3b214f71c2d7c955f6026. */
#include "kernel/device/cpu/compat.h"
#include "kernel/device/cpu/globals.h"
#include "kernel/closure/bsdf_microfacet_glint.h"
#include "util/hash.h"

#include <cmath>
#include <iostream>
#include <stdexcept>

namespace {
using namespace ccl;
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}

void BinomialMean()
{
  constexpr int count = 200000;
  for (const float n : {0.3f, 1.0f, 2.0f, 3.0f, 10.0f, 100.0f, 1e5f}) {
    for (const float p : {1e-4f, 0.01f, 0.3f, 0.9f}) {
      double sum = 0;
      for (int i = 0; i < count; ++i) {
        sum += microfacet_glint_binomial(n, p, hash_uint2_to_float(i, 3),
                                        hash_uint2_to_float(i, 4));
      }
      const double expected = double(n) * p;
      const double sigma = std::sqrt(expected * (1 - p) / count + expected * expected / count);
      Require(std::abs(sum / count - expected) < 5 * sigma + 0.02 * expected,
              "binomial count loses its expected microfacet density");
    }
  }
}

void DistributionMeanAndVariance()
{
  constexpr int count = 400000;
  for (const float3 h : {make_float3(0, 0, 1), normalize(make_float3(0.2f, -0.1f, 1))}) {
    const float distribution = bsdf_aniso_D<MicrofacetType::GGX>(0.3f, 0.3f, h);
    for (const float density : {1e4f, 1e6f, 1e8f}) {
      for (const float randomness : {0.0f, 1.0f}) {
        MicrofacetGlint glint{};
        glint.duv_dx = make_float2(1e-3f, 0);
        glint.duv_dy = make_float2(0, 1e-3f);
        glint.density = density;
        glint.cell_size = 0.04f;
        glint.randomness = randomness;
        double sum = 0, squares = 0;
        for (int i = 0; i < count; ++i) {
          glint.uv = make_float2(hash_uint2_to_float(i, 1), hash_uint2_to_float(i, 2)) * 1000;
          const float ratio = microfacet_glint_ratio(&glint, h, distribution);
          Require(std::isfinite(ratio) && ratio >= 0, "glint distribution is negative or nonfinite");
          sum += ratio;
          squares += double(ratio) * ratio;
        }
        const double mean = sum / count;
        Require(std::abs(mean - 1) < 0.05, "glints fail to preserve smooth GGX mean energy");
        if (density == 1e4f) {
          Require(squares / count - mean * mean > 0.1,
                  "sparse glints have become a smooth GGX proxy");
        }
      }
    }
  }
}

void FootprintFiltering()
{
  const float3 h = normalize(make_float3(0.05f, 0.1f, 1));
  const float distribution = bsdf_aniso_D<MicrofacetType::GGX>(0.2f, 0.2f, h);
  for (const float side : {1.4e-3f, 2.9e-3f, 5e-3f}) {
    MicrofacetGlint glint{};
    glint.duv_dx = make_float2(side, 0);
    glint.duv_dy = make_float2(0, side);
    glint.density = 1e7f;
    glint.cell_size = 0.02f;
    double sum = 0;
    constexpr int count = 400000;
    for (int i = 0; i < count; ++i) {
      glint.uv = make_float2(hash_uint2_to_float(i, 1), hash_uint2_to_float(i, 2)) * 1000;
      sum += microfacet_glint_ratio(&glint, h, distribution);
    }
    Require(std::abs(sum / count - 1) < 0.05, "footprint LOD blend changes mean energy");
  }
  MicrofacetGlint dense{};
  dense.uv = make_float2(0.3f, 0.7f);
  dense.duv_dx = make_float2(0.01f, 0);
  dense.duv_dy = make_float2(0, 0.01f);
  dense.density = 1e12f;
  dense.cell_size = 0.05f;
  Require(std::abs(microfacet_glint_ratio(&dense, h, distribution) - 1) < 0.01f,
          "dense footprint fails to converge to smooth GGX");
}
} // namespace

int main()
{
  try {
    BinomialMean();
    DistributionMeanAndVariance();
    FootprintFiltering();
    std::cout << "3 native glint kernel groups passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
