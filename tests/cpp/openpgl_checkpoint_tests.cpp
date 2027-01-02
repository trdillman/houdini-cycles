/* SPDX-License-Identifier: Apache-2.0 */
#include <openpgl/cpp/OpenPGL.h>
#include <cmath>
#include <filesystem>
#include <iostream>
#include <stdexcept>

namespace {
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}

void AddSamples(openpgl::cpp::SampleStorage &samples, int begin, int count)
{
  for (int i = begin; i < begin + count; ++i) {
    const float angle = 6.28318530718f * float(i % 128) / 128.0f;
    const float height = 0.8f + 0.19f * float(i % 17) / 17.0f;
    const float radius = std::sqrt(1.0f - height * height);
    openpgl::cpp::SampleData sample{};
    sample.position = {float(i % 16) / 16.0f, float((i / 16) % 16) / 16.0f, 0.0f};
    sample.direction = {radius * std::cos(angle), radius * std::sin(angle), height};
    sample.weight = sample.pdf = 1.0f;
    sample.distance = 2.0f;
    samples.AddSample(sample);
  }
}

float Query(openpgl::cpp::Field &field)
{
  openpgl::cpp::SurfaceSamplingDistribution distribution(&field);
  float selector = 0.5f;
  Require(distribution.Init(&field, {0.5f, 0.5f, 0.0f}, selector), "Restored field query failed");
  return distribution.PDF({0.1f, 0.1f, 0.9899494937f});
}
}

int main(int argc, char **argv)
{
  try {
    Require(argc == 2, "Expected an output directory");
    const std::filesystem::path directory(argv[1]);
    std::filesystem::create_directories(directory);
    const auto field_path = directory / "field.bin";
    const auto sample_path = directory / "pending.bin";
    openpgl::cpp::Device device(PGL_DEVICE_TYPE_CPU_4, 2);
    openpgl::cpp::FieldConfig configuration;
    configuration.Init(PGL_SPATIAL_STRUCTURE_KDTREE,
                       PGL_DIRECTIONAL_DISTRIBUTION_PARALLAX_AWARE_VMM, true);
    openpgl::cpp::Field field(&device, configuration);
    openpgl::cpp::SampleStorage samples;
    Require(field.Store(field_path.string()), "Could not store untrained native field");
    Require(samples.Store(sample_path.string()), "Could not store empty pending samples");
    {
      openpgl::cpp::Field untrained(&device, field_path.string());
      openpgl::cpp::SampleStorage empty(sample_path.string());
      Require(untrained.GetIteration() == 0 && empty.GetSizeSurface() == 0 &&
                  empty.GetSizeVolume() == 0 && empty.Validate(),
              "Untrained field or empty samples could not resume");
    }
    AddSamples(samples, 0, 2048);
    field.Update(samples);
    samples.Clear();
    AddSamples(samples, 2048, 1024);
    Require(field.Store(field_path.string()), "Could not store native trained field");
    Require(samples.Store(sample_path.string()), "Could not store pending samples");
    openpgl::cpp::Field restored(&device, field_path.string());
    openpgl::cpp::SampleStorage pending(sample_path.string());
    Require(restored.Validate() && pending.Validate(), "Native restored state is invalid");
    Require(restored.GetIteration() == field.GetIteration(), "Training iteration was lost");
    Require(pending.GetSizeSurface() == samples.GetSizeSurface() &&
                pending.GetSizeVolume() == samples.GetSizeVolume(), "Pending samples were lost");
    const float before = Query(field), after = Query(restored);
    Require(std::isfinite(before) && before > 0 && before == after,
            "Field restore changed the learned probability distribution");
    field.Update(samples);
    restored.Update(pending);
    Require(restored.GetIteration() == 2 && restored.Validate(), "Restored training did not continue");
    Require(Query(field) == Query(restored), "Restored pending training changed the next distribution");
    std::filesystem::remove(field_path);
    std::filesystem::remove(sample_path);
    std::cout << "openpgl_checkpoint_tests: trained field, pending samples and next update match\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
