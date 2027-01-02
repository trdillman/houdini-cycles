/* SPDX-FileCopyrightText: 2026 Blender Foundation
 * SPDX-License-Identifier: Apache-2.0 */
#include "kernel/device/cpu/compat.h"
#include "kernel/device/cpu/globals.h"
#include "kernel/integrator/state_util.h"
#include "kernel/integrator/volume_stack.h"
#include "kernel/closure/bsdf_transparent.h"
#include "kernel/closure/openpbr_util.h"

#include <cmath>
#include <iostream>
#include <stdexcept>

namespace {
using namespace ccl;
void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}
struct Media {
  Profiler profiler;
  KernelGlobalsCPU base{};
  ThreadKernelGlobalsCPU globals{base, nullptr, profiler, 0};
  KernelObject objects[5]{};
  KernelShader shaders[5]{};
  IntegratorStateCPU state{};
  Media()
  {
    globals.objects = {objects, 5};
    globals.shaders = {shaders, 5};
    globals.data.kernel_features = KERNEL_FEATURE_DIELECTRIC_PRIORITY;
    for (auto &object : objects) object.dielectric_priority = -1;
    state.dielectric_stack[0].shader = SHADER_NONE;
    state.volume_stack[0].object = 77;
    state.volume_stack[0].shader = 99;
  }
  ShaderData Surface(int index, float ior = 1.0f, bool back = false)
  {
    ShaderData sd{};
    sd.object = index;
    sd.shader = index;
    sd.medium_ior = ior;
    sd.opposite_ior = 1;
    sd.num_closure_left = MAX_CLOSURE;
    if (back) sd.runtime_flag = SR_BACKFACING;
    dielectric_stack_setup_surface(&globals, &state, &sd);
    return sd;
  }
  void Enter(const ShaderData &sd, int label = LABEL_TRANSMIT)
  {
    dielectric_stack_enter_exit(&globals, &state, &sd, label);
    Require(state.volume_stack[0].object == 77 && state.volume_stack[0].shader == 99,
            "dielectric interfaces corrupt the native volume integration stack");
  }
};

void PriorityAndPhysicalInterfaces()
{
  Media media;
  media.globals.data.integrator.dielectric_default_priority = 2;
  media.shaders[0].volume_stack_priority = 8;
  media.objects[0].dielectric_priority = 3;
  Require(dielectric_priority(&media.globals, 0, 0) == 3, "object priority does not override material");
  media.objects[1].dielectric_priority = 2;
  media.Enter(media.Surface(0, 1.5f));
  auto water = media.Surface(1, 1.333f);
  Require(water.runtime_flag & SR_PRIORITY_MASKED, "lower priority overlap remains a visible interface");
  Require(bsdf_dielectric_priority_masked(&water, one_spectrum(), 0, 1.333f),
          "masked medium does not produce the native transparent closure");
  media.Enter(water, LABEL_TRANSMIT | LABEL_TRANSPARENT);
  auto glass_exit = media.Surface(0, 1.5f, true);
  Require(!(glass_exit.runtime_flag & SR_PRIORITY_MASKED) &&
              std::abs(glass_exit.opposite_ior - 1.333f) < 1e-6f,
          "glass-water boundary refracts against air instead of the remaining medium");
  const float air_fresnel = fresnel_dielectric_cos(1, 1.5f);
  const float water_fresnel = fresnel_dielectric_cos(1, 1.5f / glass_exit.opposite_ior);
  Require(water_fresnel < air_fresnel / 5, "relative medium IOR has no physical Fresnel consequence");
  media.Enter(glass_exit);
  Require(media.state.dielectric_stack[0].object == 1, "leaving glass loses the overlapping water");
  media.Enter(media.Surface(1, 1, true));
  Require(media.state.dielectric_stack[0].shader == SHADER_NONE,
          "texture-disabled exit leaves a stale refractive medium");
}

void TiesCutoutsThinWallsAndCapacity()
{
  Media media;
  for (auto &object : media.objects) object.dielectric_priority = 3;
  media.Enter(media.Surface(0, 1.5f));
  auto equal = media.Surface(1, 1.333f);
  Require(equal.opposite_ior == 1.5f, "equal priorities fail to nest in Schmidt/Budge mode");
  media.globals.data.integrator.dielectric_default_priority = 1;
  equal = media.Surface(1, 1.333f);
  Require(equal.opposite_ior == 1, "Karma equal priorities unexpectedly merge interfaces");
  media.Enter(media.Surface(1, 1.333f), LABEL_TRANSMIT | LABEL_TRANSPARENT);
  Require(media.state.dielectric_stack[1].shader == SHADER_NONE,
          "an unmasked alpha cutout enters the dielectric medium");
  media.Enter(media.Surface(1, 1));
  Require(media.state.dielectric_stack[1].shader == SHADER_NONE, "a fog boundary enters a dielectric medium");
  media.shaders[1].volume_stack_priority = 7;
  media.Enter(media.Surface(1, 0));
  Require(media.state.dielectric_stack[1].shader == SHADER_NONE, "thin wall inserts an interior medium");
  media.Enter(media.Surface(1, 1.333f));
  media.Enter(media.Surface(2, 1.4f));
  media.Enter(media.Surface(3, 1.6f));
  Require(media.state.dielectric_stack[MAX_DIELECTRIC_STACK_SIZE - 1].shader == SHADER_NONE,
          "full dielectric stack overwrites its terminator");
  media.Enter(media.Surface(1, 1, true));
  Require(media.state.dielectric_stack[1].object == 2 && media.state.dielectric_stack[2].shader == SHADER_NONE,
          "interior stack removal loses or duplicates another medium");
}

void DisabledFeatureAndOpenPBR()
{
  Media media;
  media.shaders[0].volume_stack_priority = 4;
  media.globals.data.kernel_features = 0;
  media.Enter(media.Surface(0, 1.5f));
  Require(media.state.dielectric_stack[0].shader == SHADER_NONE, "disabled priority still tracks media");
  float stack[SVM_STACK_SIZE]{};
  SVMNodeOpenPBRBsdfData data{};
  data.specular_weight = {__float_as_uint(1.0f)};
  data.specular_ior = {__float_as_uint(1.5f)};
  Coat coat{};
  const auto specular = openpbr_specular(data, stack, coat, 1.333f);
  Require(std::abs(specular.ior - 1.5f / 1.333f) < 1e-6f,
          "OpenPBR specular closure ignores the actual exterior medium");
}
} // namespace

int main()
{
  try {
    PriorityAndPhysicalInterfaces();
    TiesCutoutsThinWallsAndCapacity();
    DisabledFeatureAndOpenPBR();
    std::cout << "3 native nested dielectric kernel groups passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
