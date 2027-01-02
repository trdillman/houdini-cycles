/* SPDX-License-Identifier: Apache-2.0 */
#include <openpgl/cpp/OpenPGL.h>
#include <cmath>
#include <iostream>
#include <stdexcept>

namespace {
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}
}

int main()
{
  try {
    openpgl::cpp::Device device(PGL_DEVICE_TYPE_CPU_4, 2);
    openpgl::cpp::FieldConfig configuration;
    configuration.Init(PGL_SPATIAL_STRUCTURE_KDTREE,
                       PGL_DIRECTIONAL_DISTRIBUTION_PARALLAX_AWARE_VMM, true);
    openpgl::cpp::Field field(&device, configuration);
    openpgl::cpp::SampleStorage samples;
    for (int i = 0; i < 2048; ++i) {
      const float angle = 6.28318530718f * float(i % 128) / 128.0f;
      const float height = 0.8f + 0.19f * float(i % 17) / 17.0f;
      const float radius = std::sqrt(1.0f - height * height);
      openpgl::cpp::SampleData sample{};
      sample.position = {float(i % 16) / 16.0f, float((i / 16) % 16) / 16.0f, 0.0f};
      sample.direction = {radius * std::cos(angle), radius * std::sin(angle), height};
      sample.weight = 1.0f;
      sample.pdf = 1.0f;
      sample.distance = 2.0f;
      samples.AddSample(sample);
    }
    Require(samples.Validate(), "OpenPGL sample validation failed");
    Require(samples.GetSizeSurface() == 2048, "OpenPGL lost surface samples");
    field.Update(samples);
    Require(field.GetIteration() == 1, "OpenPGL training did not advance");
    Require(field.Validate(), "OpenPGL trained field is invalid");
    openpgl::cpp::SurfaceSamplingDistribution distribution(&field);
    float selector = 0.5f;
    Require(distribution.Init(&field, {0.5f, 0.5f, 0.0f}, selector), "OpenPGL field query failed");
    const auto direction = distribution.Sample({0.35f, 0.65f});
    const float pdf = distribution.PDF(direction);
    Require(std::isfinite(pdf) && pdf > 0.0f, "OpenPGL sampling produced invalid PDF");
    std::cout << "openpgl_runtime_tests: CPU trained 2048 samples, queried field, finite PDF=" << pdf << '\n';
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
