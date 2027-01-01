/* SPDX-FileCopyrightText: 2026 Blender Foundation
 * SPDX-License-Identifier: Apache-2.0 */
#include "kernel/device/cpu/compat.h"
#include "kernel/device/cpu/globals.h"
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
SVMInputFloat Scalar(float value)
{
  return SVMInputFloat{__float_as_uint(value)};
}
SVMInputFloat3 Color(float x, float y, float z)
{
  return SVMInputFloat3{Scalar(x), Scalar(y), Scalar(z)};
}

void FilmAndSpecularControls()
{
  float stack[SVM_STACK_SIZE] = {};
  SVMNodeOpenPBRBsdfData data{};
  data.thin_film_weight = Scalar(0.75f);
  data.thin_film_thickness = Scalar(0.5f);
  data.thin_film_ior = Scalar(1.33f);
  const auto film = openpbr_thinfilm(data, stack);
  Require(film.thickness == 500 && film.weight == 0.75f, "OpenPBR film units or weight are incorrect");
  data.specular_weight = Scalar(2);
  data.specular_color = Color(3, 2, 1);
  data.specular_ior = Scalar(1.5f);
  data.specular_roughness = Scalar(0.2f);
  data.specular_retroreflectivity = Scalar(0.6f);
  Coat coat{};
  const Specular specular = openpbr_specular(data, stack, coat);
  Require(specular.weight == 2 && specular.color.x == 1,
          "OpenPBR weight above one or bounded color mapping is incorrect");
  Require(specular.retroreflectivity == 0.6f, "OpenPBR retroreflection control is disconnected");
  Require(specular.ior > 1.5f, "OpenPBR specular weight does not modulate the dielectric interface");
}

void CoatRougheningAndDarkening()
{
  float stack[SVM_STACK_SIZE] = {};
  SVMNodeOpenPBRBsdfData data{};
  data.geometry_coat_normal_offset = SVM_STACK_INVALID;
  data.geometry_tangent_offset = SVM_STACK_INVALID;
  data.coat_darkening = Scalar(1);
  float3 tangent;
  Coat coat{};
  coat.weight = 1;
  coat.roughness = 0.6f;
  coat.ior = 1;
  const float index_matched = openpbr_specular_roughness(data, stack, &tangent, 0.2f, coat).x;
  coat.ior = 1.5f;
  const float refracting = openpbr_specular_roughness(data, stack, &tangent, 0.2f, coat).x;
  Require(std::abs(index_matched - 0.04f) < 1e-6f, "index matched coat roughens the base");
  Require(refracting > index_matched * 2, "coat IOR/roughness do not roughen the specular lobe");

  Base base{};
  base.color = make_float3(0.25f, 0.5f, 0.75f);
  base.weight = 1;
  Specular specular{};
  specular.color = one_float3();
  specular.weight = 1;
  specular.ior = 1.5f;
  specular.roughness = 0.3f;
  Transmission transmission{};
  Subsurface subsurface{};
  const float3 normal = make_float3(0, 0, 1);
  const float3 dark = openpbr_coat_darkening(data, stack, normal, normal, base, coat,
                                           transmission, specular, subsurface);
  Require(dark.x > 0 && dark.x < 1 && dark.z < 1, "coat internal reflections fail to darken the base");
  data.coat_darkening = Scalar(0);
  const float3 disabled = openpbr_coat_darkening(data, stack, normal, normal, base, coat,
                                               transmission, specular, subsurface);
  Require(disabled.x == 1 && disabled.y == 1 && disabled.z == 1,
          "disabled coat darkening still attenuates the base");
}
} // namespace

int main()
{
  try {
    FilmAndSpecularControls();
    CoatRougheningAndDarkening();
    std::cout << "2 native OpenPBR kernel groups passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
