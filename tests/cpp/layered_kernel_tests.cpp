/* SPDX-FileCopyrightText: 2026 Blender Foundation
 * SPDX-License-Identifier: Apache-2.0 */
#include "kernel/device/cpu/compat.h"
#include "kernel/device/cpu/globals.h"
#include "kernel/closure/bsdf_layered.h"

#include <cmath>
#include <iostream>
#include <stdexcept>

namespace {
using namespace ccl;
void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}

LayeredBsdf MakeLayer(const float3 tint, const float scatter)
{
  LayeredBsdf bsdf{};
  bsdf.N = make_float3(0, 0, 1);
  bsdf.weight = one_spectrum();
  bsdf.sample_weight = 1;
  bsdf_layered_setup(&bsdf, bsdf.N, make_float3(0.8f), false, 0.3f, 0.0f,
                     0.3f, 1.5f, tint, scatter, false);
  return bsdf;
}

float3 MeanNormalValue(const LayeredBsdf &bsdf)
{
  float3 sum = zero_float3();
  const float3 normal = make_float3(0, 0, 1);
  for (int seed = 0; seed < 2048; ++seed) {
    float pdf = 0;
    const auto value = bsdf_layered_eval(nullptr, reinterpret_cast<const ShaderClosure *>(&bsdf), normal, normal, uint(seed), &pdf);
    Require(std::isfinite(value.x) && value.x >= 0 && pdf > 0,
            "layered random walk produces nonfinite value or invalid density");
    sum += value;
  }
  return sum / 2048;
}

void ActualMediumChangesTheBsdf()
{
  const auto clear = MeanNormalValue(MakeLayer(one_float3(), 0));
  const auto tinted = MeanNormalValue(MakeLayer(make_float3(0.2f, 0.9f, 0.9f), 0));
  Require(tinted.x < clear.x * 0.8f && tinted.x < tinted.y,
          "absorbing layer tint does not attenuate transmitted base reflection");
  const auto scattering = MeanNormalValue(MakeLayer(make_float3(0.5f), 1));
  const auto absorbing = MeanNormalValue(MakeLayer(make_float3(0.5f), 0));
  Require(std::abs(scattering.x - absorbing.x) > 0.0005f,
          "scattering medium control does not change the actual layered random walk");
}

void SampleAndEvalAgree()
{
  const auto bsdf = MakeLayer(make_float3(0.6f, 0.8f, 0.9f), 0.2f);
  const float3 normal = make_float3(0, 0, 1);
  const float3 wi = normalize(make_float3(0.4f, 0.2f, 1));
  int accepted = 0;
  for (int i = 0; i < 10000; ++i) {
    const float3 random = make_float3(hash_uint2_to_float(i, 1), hash_uint2_to_float(i, 2),
                                     hash_uint2_to_float(i, 3));
    float3 sampled_value, wo;
    float sampled_pdf = 0;
    const int label = bsdf_layered_sample(nullptr, reinterpret_cast<const ShaderClosure *>(&bsdf), normal, wi, random, uint(i),
                                           &sampled_value, &wo, &sampled_pdf);
    if (label == LABEL_NONE) continue;
    ++accepted;
    float evaluated_pdf = 0;
    const auto evaluated_value = bsdf_layered_eval(nullptr, reinterpret_cast<const ShaderClosure *>(&bsdf), wi, wo, uint(i), &evaluated_pdf);
    Require(sampled_pdf > 0 && std::abs(sampled_pdf - evaluated_pdf) < 1e-6f,
            "layered sample/evaluation densities disagree, breaking MIS");
    Require(len(sampled_value - evaluated_value) < 1e-5f * (1 + len(evaluated_value)),
            "layered sample/evaluation random walk values disagree");
  }
  Require(accepted > 9000, "layered sampler loses most valid reflection directions");
}
} // namespace

int main()
{
  try {
    ActualMediumChangesTheBsdf();
    SampleAndEvalAgree();
    std::cout << "2 native layered BSDF kernel groups passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
