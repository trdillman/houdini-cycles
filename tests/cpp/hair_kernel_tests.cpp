/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "kernel/device/cpu/compat.h"
#include "kernel/device/cpu/globals.h"
#include "kernel/closure/bsdf_principled_hair_chiang.h"
#include "util/hash.h"
#include <cmath>
#include <iostream>
#include <stdexcept>

namespace {
using namespace ccl;
void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}

ChiangHairBSDF Hair(ShaderData *sd, float tt, float trt)
{
  ChiangHairBSDF bsdf{};
  bsdf.v = 0.3f;
  bsdf.s = 0.3f;
  bsdf.m0_roughness = 1.0f;
  bsdf.alpha = 0.03f;
  bsdf.eta = 1.55f;
  bsdf.sigma = make_spectrum(0.1f);
  bsdf.tt_roughness_scale = tt;
  bsdf.trt_roughness_scale = trt;
  bsdf_hair_chiang_setup(sd, &bsdf);
  return bsdf;
}
}

int main()
{
  try {
    Profiler profiler;
    KernelGlobalsCPU base{};
    ThreadKernelGlobalsCPU globals{base, nullptr, profiler, 0};
    globals.data.film.rgb_to_y = make_float4(0.2126f, 0.7152f, 0.0722f, 0.0f);
    ShaderData sd{};
    sd.wi = make_float3(0, 1, 0);
    sd.Ng = sd.N = make_float3(0, 1, 0);
    sd.dPdu = make_float3(1, 0, 0);
    auto baseline = Hair(&sd, 0.25f, 4.0f);
    auto changedTT = Hair(&sd, 2.0f, 4.0f);
    auto changedTRT = Hair(&sd, 0.25f, 0.5f);
    double changedTTDistance = 0, changedTRTDistance = 0;
    constexpr int count = 8192;
    for (int i = 0; i < count; ++i) {
      const float3 random = make_float3(hash_uint2_to_float(i, 1), hash_uint2_to_float(i, 2),
                                       hash_uint2_to_float(i, 3));
      for (auto *bsdf : {&baseline, &changedTT, &changedTRT}) {
        Spectrum sampled;
        float3 wo;
        float samplePdf, evalPdf;
        float2 roughness;
        bsdf_hair_chiang_sample(&globals, reinterpret_cast<ShaderClosure *>(bsdf), &sd,
                               random, &sampled, &wo, &samplePdf, &roughness);
        const Spectrum evaluated = bsdf_hair_chiang_eval(&globals, &sd,
            reinterpret_cast<ShaderClosure *>(bsdf), wo, &evalPdf);
        Require(std::isfinite(samplePdf) && samplePdf > 0 && std::isfinite(evalPdf),
                "Hair sample produced a nonfinite density");
        Require(std::abs(samplePdf - evalPdf) < 2e-4f * std::max(samplePdf, 1.0f),
                "Hair sampling and evaluation disagree after changing a lobe scale");
        Require(len(sampled - evaluated) < 2e-4f * std::max(len(evaluated), 1.0f),
                "Hair sample throughput disagrees with evaluation");
        if (bsdf != &baseline) {
          float ignored;
          const auto original = bsdf_hair_chiang_eval(&globals, &sd,
              reinterpret_cast<ShaderClosure *>(&baseline), wo, &ignored);
          (bsdf == &changedTT ? changedTTDistance : changedTRTDistance) += len(original - evaluated);
        }
      }
    }
    Require(changedTTDistance / count > 0.01, "TT scale is an ineffective control");
    Require(changedTRTDistance / count > 0.001, "TRT scale is an ineffective control");
    auto clamped = Hair(&sd, 0.0f, 0.0f);
    Require(clamped.tt_roughness_scale > 0 && clamped.trt_roughness_scale > 0,
            "Zero lobe scale permits singular variance");
    std::cout << "Native Hair lobe ablations and sample/eval consistency passed (24576 samples)\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
