/* SPDX-FileCopyrightText: 2026 hdCycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "kernel/device/cpu/compat.h"
#include "kernel/device/cpu/globals.h"
#include <OSL/oslexec.h>
#include "util/string.h"
#include "util/param.h"
// Exercise native OSL closure setup without starting the OSL runtime.
#ifndef __OSL__
#  define HDCYCLES_TEST_LOCAL_OSL
#  define __OSL__
#endif
#include "kernel/closure/bsdf_phong_ramp.h"
#include "kernel/closure/bsdf_diffuse_ramp.h"
#include "kernel/closure/bsdf_burley.h"
#ifdef HDCYCLES_TEST_LOCAL_OSL
#  undef __OSL__
#  undef HDCYCLES_TEST_LOCAL_OSL
#endif
#include "kernel/svm/closure.h"
#include "kernel/osl/closures_setup.h"
#include "scene/shader.tables"
#include <cmath>
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <vector>

namespace {
using namespace ccl;
void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}
SVMInputFloat Scalar(float value) { return {__float_as_uint(value)}; }
SVMInputFloat3 Color(float value) { return {Scalar(value), Scalar(value), Scalar(value)}; }
struct Material {
  Profiler profiler;
  KernelGlobalsCPU base{};
  ThreadKernelGlobalsCPU globals{base, nullptr, profiler, 0};
  std::vector<float> tables;
  SVMNodePrincipledBsdfData data{};
  std::vector<std::unique_ptr<ShaderData>> evaluated;
  Material()
  {
    auto table = [&](const auto &values, int &offset) {
      offset = int(tables.size());
      tables.insert(tables.end(), std::begin(values), std::end(values));
    };
    table(table_ggx_E, globals.data.tables.ggx_E);
    table(table_ggx_Eavg, globals.data.tables.ggx_Eavg);
    table(table_ggx_glass_E, globals.data.tables.ggx_glass_E);
    table(table_ggx_glass_Eavg, globals.data.tables.ggx_glass_Eavg);
    table(table_ggx_glass_inv_E, globals.data.tables.ggx_glass_inv_E);
    table(table_ggx_glass_inv_Eavg, globals.data.tables.ggx_glass_inv_Eavg);
    table(table_ggx_gen_schlick_ior_s, globals.data.tables.ggx_gen_schlick_ior_s);
    globals.lookup_table = {tables.data(), int(tables.size())};
    globals.data.integrator.caustics_reflective = true;
    globals.data.integrator.caustics_refractive = true;
    data.distribution = CLOSURE_BSDF_MICROFACET_MULTI_GGX_GLASS_ID;
    data.ior = Scalar(1.5f);
    data.roughness = Scalar(0.2f);
    data.transmission_roughness = Scalar(-1);
    data.transmission_weight = Scalar(1);
    data.base_color = Color(1);
    data.alpha = Scalar(1);
    data.specular_tint = Color(1);
    data.specular_ior_level = Scalar(0.5f);
    data.normal_offset = data.tangent_offset = data.coat_normal_offset = SVM_STACK_INVALID;
    data.transmission_dispersion_abbe_number = Scalar(20);
  }
  const ShaderData &Evaluate(float roughness, float transmission, bool back = false,
                      bool thin = false, PathRayVisibility visibility = PATH_RAY_VISIBILITY_CAMERA,
                      float mu = 1.0f)
  {
    data.roughness = Scalar(roughness);
    data.transmission_roughness = Scalar(transmission);
    data.thin_wall.value = thin ? 1 : 0;
    data.thin_wall.offset = SVM_STACK_INVALID;
    globals.svm_nodes = {reinterpret_cast<const uint *>(&data), int(sizeof(data) / sizeof(uint))};
    evaluated.push_back(std::make_unique<ShaderData>());
    ShaderData &sd = *evaluated.back();
    sd.N = sd.Ng = sd.wi = make_float3(0, 0, 1);
    sd.wi = make_float3(std::sqrt(1.0f - mu * mu), 0, mu);
    sd.opposite_ior = 1;
    sd.num_closure_left = MAX_CLOSURE;
    if (back) sd.runtime_flag |= SR_BACKFACING;
    float stack[SVM_STACK_SIZE]{};
    SVMNodeClosureBsdf node{};
    node.closure_type = CLOSURE_BSDF_PRINCIPLED_ID;
    node.mix_weight_offset = SVM_STACK_INVALID;
    const int next = svm_node_closure_bsdf<KERNEL_FEATURE_NODE_MASK_SURFACE, SHADER_TYPE_SURFACE>(
        &globals, &sd, stack, one_spectrum(), node, visibility, 0, 0);
    Require(next == sizeof(data) / sizeof(uint), "SVM stream layout did not advance past the actual Principled data");
    return sd;
  }
};
const MicrofacetBsdf &Lobe(const ShaderData &sd, int index)
{
  return *reinterpret_cast<const MicrofacetBsdf *>(&sd.closure[index]);
}
void Close(float actual, float expected, const char *message)
{
  if (std::abs(actual - expected) >= 1e-6f) std::cerr << "actual=" << actual << " expected=" << expected << '\n';
  Require(std::abs(actual - expected) < 1e-6f, message);
}
void IndependentLobesAndFallback()
{
  Material m;
  const auto &automatic = m.Evaluate(0.2f, -1);
  const auto &equal = m.Evaluate(0.2f, 0.2f);
  Require(automatic.num_closure == 1 && equal.num_closure == 1,
          "default/equal roughness must retain the existing combined glass closure");
  Close(Lobe(automatic, 0).alpha_x, 0.04f, "default sentinel does not follow reflection roughness");
  Close(Lobe(automatic, 0).weight.x, Lobe(equal, 0).weight.x, "equal roughness changed native closure energy");
  const auto &split = m.Evaluate(0.2f, 0.6f);
  Require(split.num_closure == 2, "different roughness did not allocate actual independent glass lobes");
  Close(Lobe(split, 0).alpha_x, 0.04f, "transmission roughness changed reflection width");
  Close(Lobe(split, 1).alpha_x, 0.36f, "transmission roughness did not control refraction width");
  const auto &rougher = m.Evaluate(0.2f, 0.8f);
  Close(Lobe(rougher, 0).alpha_x, Lobe(split, 0).alpha_x, "transmission-only edit changed reflection width");
  Close(Lobe(rougher, 1).alpha_x, 0.64f, "transmission-only edit did not change actual refraction width");
  const auto *reflection = reinterpret_cast<const FresnelGeneralizedSchlick *>(Lobe(split, 0).fresnel);
  const auto *refraction = reinterpret_cast<const FresnelGeneralizedSchlick *>(Lobe(split, 1).fresnel);
  Require(is_zero(reflection->tint.transmittance) && is_zero(refraction->tint.reflectance),
          "split closures double-count the other Fresnel lobe");
}
void BackfacesCausticsAndThinWalls()
{
  Material m;
  const auto &inside = m.Evaluate(0.2f, 0.6f, true);
  Require(inside.num_closure == 1, "inside split closures would gain energy at total internal reflection");
  Close(Lobe(inside, 0).alpha_x, 0.36f, "inside glass does not use the donor transmission roughness policy");
  m.globals.data.integrator.caustics_reflective = false;
  const auto &refraction = m.Evaluate(0.2f, 0.6f, false, false, PATH_RAY_VISIBILITY_DIFFUSE);
  Require(refraction.num_closure == 1, "disabled reflective caustics still allocated a reflection lobe");
  Close(Lobe(refraction, 0).alpha_x, 0.36f, "refraction-only caustic lobe lost its independent roughness");
  m.globals.data.integrator.caustics_reflective = true;
  const auto &thin = m.Evaluate(0.2f, 0.6f, false, true);
  Require(thin.num_closure == 2, "thin glass did not retain reflection and transmission closures");
  Close(Lobe(thin, 0).alpha_x, 0.04f, "thin-wall reflection follows refraction roughness");
  Close(Lobe(thin, 1).alpha_x, bsdf_thin_glass_transmission_alpha(0.36f, 1.5f),
        "thin-wall transmission has the wrong native roughness remapping");
  const auto &smooth = m.Evaluate(0.2f, 0.0f, false, true);
  Close(Lobe(smooth, 0).alpha_x, 0.04f, "smooth transmission changed thin-wall reflection");
  Close(Lobe(smooth, 1).alpha_x, 0.0f, "an explicitly smooth thin-wall transmission is not smooth");
}
void NativeOslThinClosure()
{
  Material m;
  for (const float transmission_alpha : {0.36f, 0.0f}) {
    ShaderData sd{};
    sd.N = sd.Ng = sd.wi = make_float3(0, 0, 1);
    sd.opposite_ior = 1;
    sd.num_closure_left = MAX_CLOSURE;
    ThinGlassClosure closure{};
    closure.N = sd.N;
    closure.reflection_tint = closure.transmission_tint = one_float3();
    closure.ior = 1.5f;
    closure.alpha = 0.04f;
    closure.transmission_alpha = transmission_alpha;
    closure.use_transmission_alpha = true;
    osl_closure_thin_glass_setup(&m.globals, &sd, PATH_RAY_VISIBILITY_CAMERA,
                                 0, one_float3(), &closure, nullptr);
    Require(sd.num_closure == 2, "native OSL thin glass failed to allocate both lobes");
    Close(Lobe(sd, 0).alpha_x, 0.04f, "native OSL transmission alpha changed reflection");
    Close(Lobe(sd, 1).alpha_x, bsdf_thin_glass_transmission_alpha(transmission_alpha, 1.5f),
          "native OSL optional transmission alpha is disconnected");
  }
  ShaderData sd{};
  sd.N = sd.Ng = sd.wi = make_float3(0, 0, 1);
  sd.opposite_ior = 1;
  sd.num_closure_left = MAX_CLOSURE;
  ThinGlassClosure legacy{};
  legacy.N = sd.N;
  legacy.reflection_tint = legacy.transmission_tint = one_float3();
  legacy.ior = 1.5f;
  legacy.alpha = 0.04f;
  osl_closure_thin_glass_setup(&m.globals, &sd, PATH_RAY_VISIBILITY_CAMERA,
                               0, one_float3(), &legacy, nullptr);
  Close(Lobe(sd, 1).alpha_x, bsdf_thin_glass_transmission_alpha(0.04f, 1.5f),
        "existing OSL thin_glass callers changed roughness without opting in");
}
void NativeGlassWhiteFurnace()
{
  Material m;
  constexpr int count = 20000;
  for (const bool back : {false, true}) {
    for (const float mu : {1.0f, 0.5f, 0.1f}) {
      const auto &sd = m.Evaluate(0.2f, 0.6f, back, false, PATH_RAY_VISIBILITY_CAMERA, mu);
      double sum = 0;
      for (int sample = 0; sample < count; ++sample) {
        const float3 random = make_float3(hash_uint2_to_float(sample, 71),
                                          hash_uint2_to_float(sample, 72),
                                          hash_uint2_to_float(sample, 73));
        for (int lobe = 0; lobe < sd.num_closure; ++lobe) {
          Spectrum value;
          float3 wo;
          float pdf, eta;
          float2 roughness;
          const int label = bsdf_microfacet_ggx_sample(&m.globals, &sd.closure[lobe], sd.Ng,
              sd.wi, random, &value, &wo, &pdf, &roughness, &eta);
          if (label == LABEL_NONE || !(pdf > 0)) continue;
          const float energy = average(sd.closure[lobe].weight * value) / pdf;
          Require(std::isfinite(energy) && energy >= 0, "native glass sample produced invalid energy");
          sum += energy;
        }
      }
      const double mean = sum / count;
      std::cout << "white_furnace back=" << back << " mu=" << mu << " mean=" << mean << '\n';
      Require(mean > 0.85 && mean < 1.08,
              "split glass loses or gains excessive energy with the actual native albedo tables");
    }
  }
}
}
int main()
{
  try {
    IndependentLobesAndFallback();
    BackfacesCausticsAndThinWalls();
    NativeOslThinClosure();
    NativeGlassWhiteFurnace();
    std::cout << "4 native Principled SVM/OSL transmission roughness groups passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
