// SPDX-License-Identifier: Apache-2.0
#include "cycles_houdini/render_checkpoint.h"

#include <chrono>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <string>

namespace fs = std::filesystem;
using cycles_houdini::CheckpointError;
using cycles_houdini::ReadRenderCheckpoint;
using cycles_houdini::RenderCheckpoint;
using cycles_houdini::WriteRenderCheckpoint;

namespace {
int failures = 0;

void Expect(const bool condition, const std::string &message)
{
  if (!condition) {
    ++failures;
    std::cerr << "FAIL: " << message << '\n';
  }
}

template<typename Function> void ExpectRejected(Function function, const std::string &message)
{
  try {
    function();
    Expect(false, message);
  }
  catch (const CheckpointError &) {
  }
}

RenderCheckpoint Snapshot()
{
  RenderCheckpoint checkpoint;
  checkpoint.identity = "scene-content-and-build-identity";
  checkpoint.layout = "Combined:4;SampleCount:1;Crypto:8;crop=0,0,2,1";
  checkpoint.width = 2;
  checkpoint.height = 1;
  checkpoint.pass_stride = 13;
  checkpoint.rendered_samples = 16;
  checkpoint.sample_offset = 32;
  checkpoint.adaptive_sampling_threshold = 0.0375f;
  checkpoint.pixels.resize(26);
  for (size_t i = 0; i < checkpoint.pixels.size(); ++i) {
    checkpoint.pixels[i] = static_cast<float>(i) * 0.0625f;
  }
  // Cryptomatte ids are bits, not finite colors. They must survive unchanged.
  const uint32_t id_bits = 0x7fc01234;
  std::memcpy(&checkpoint.pixels[6], &id_bits, sizeof(id_bits));
  return checkpoint;
}

void AlterByte(const fs::path &path, const std::streamoff offset)
{
  std::fstream file(path, std::ios::binary | std::ios::in | std::ios::out);
  file.seekg(offset);
  char byte = 0;
  file.read(&byte, 1);
  byte ^= 0x40;
  file.seekp(offset);
  file.write(&byte, 1);
}
}  // namespace

int main()
{
  const auto unique = std::chrono::steady_clock::now().time_since_epoch().count();
  const fs::path directory = fs::temp_directory_path() / ("hc-checkpoint-test-" + std::to_string(unique));
  fs::create_directory(directory);
  const fs::path path = directory / "frame-0001.checkpoint";
  auto checkpoint = Snapshot();
  checkpoint.states.push_back({"openpgl.field", 1, {0, 255, 17, 42, 0}});
  checkpoint.states.push_back({"optix.temporal", 1, {127, 1, 0, 0, 0, 128}});
  WriteRenderCheckpoint(path, checkpoint);
  const auto restored = ReadRenderCheckpoint(path, checkpoint.identity, checkpoint.layout);
  Expect(restored.width == checkpoint.width && restored.height == checkpoint.height &&
             restored.pass_stride == checkpoint.pass_stride, "film dimensions survive restart");
  Expect(restored.rendered_samples == 16 && restored.sample_offset == 32 &&
             restored.adaptive_sampling_threshold == checkpoint.adaptive_sampling_threshold,
         "scheduler sample range and adaptive threshold survive restart");
  Expect(restored.pixels.size() == checkpoint.pixels.size() &&
             std::memcmp(restored.pixels.data(), checkpoint.pixels.data(),
                         checkpoint.pixels.size() * sizeof(float)) == 0,
         "unprocessed accumulation, counts and Cryptomatte ids are bit-exact");
  Expect(restored.states.size() == 2 && restored.states[0].type == "openpgl.field" &&
             restored.states[0].bytes == checkpoint.states[0].bytes &&
             restored.states[1].bytes == checkpoint.states[1].bytes,
         "required engine-state chunks survive bit-exactly");
  ExpectRejected([&] { ReadRenderCheckpoint(path, checkpoint.identity, checkpoint.layout,
                                           checkpoint.pixels.size() * sizeof(float) + 10); },
                 "all state chunks share the film memory budget");

  ExpectRejected([&] { ReadRenderCheckpoint(path, "edited-scene", checkpoint.layout); },
                 "edited scene must fail closed");
  ExpectRejected([&] { ReadRenderCheckpoint(path, checkpoint.identity, "different-pass-order"); },
                 "incompatible pass layout must fail closed");
  ExpectRejected([&] { ReadRenderCheckpoint(path, checkpoint.identity, checkpoint.layout, 4); },
                 "payload allocation respects caller memory budget");

  auto invalid = checkpoint;
  invalid.states.push_back(invalid.states.front());
  ExpectRejected([&] { WriteRenderCheckpoint(path, invalid); }, "duplicate state tags are rejected");
  invalid = checkpoint;
  invalid.states[0].type = "unknown.required.state";
  ExpectRejected([&] { WriteRenderCheckpoint(path, invalid); }, "unknown required state is rejected");
  invalid = checkpoint;
  invalid.states[0].version = 2;
  ExpectRejected([&] { WriteRenderCheckpoint(path, invalid); }, "unknown state version is rejected");
  invalid = checkpoint;
  invalid.pixels.pop_back();
  ExpectRejected([&] { WriteRenderCheckpoint(path, invalid); }, "invalid replacement is rejected");
  Expect(ReadRenderCheckpoint(path, checkpoint.identity, checkpoint.layout).rendered_samples == 16,
         "failed write preserves previous complete checkpoint");

  checkpoint.rendered_samples = 32;
  checkpoint.path_trace_finished = true;
  WriteRenderCheckpoint(path, checkpoint);
  const auto replacement = ReadRenderCheckpoint(path, checkpoint.identity, checkpoint.layout);
  Expect(replacement.rendered_samples == 32 && replacement.path_trace_finished,
         "atomic replacement publishes new progress and completion");
  Expect(std::distance(fs::directory_iterator(directory), fs::directory_iterator()) == 1,
         "successful checkpoint leaves no temporary files or directories");

  AlterByte(path, 68 + checkpoint.identity.size() + checkpoint.layout.size());
  ExpectRejected([&] { ReadRenderCheckpoint(path, checkpoint.identity, checkpoint.layout); },
                 "accumulation bit corruption is detected");
  WriteRenderCheckpoint(path, checkpoint);
  AlterByte(path, fs::file_size(path) - 17);
  ExpectRejected([&] { ReadRenderCheckpoint(path, checkpoint.identity, checkpoint.layout); },
                 "required state payload corruption is detected");
  WriteRenderCheckpoint(path, checkpoint);
  fs::resize_file(path, fs::file_size(path) - 1);
  ExpectRejected([&] { ReadRenderCheckpoint(path, checkpoint.identity, checkpoint.layout); },
                 "truncated checkpoint cannot resume");
  WriteRenderCheckpoint(path, checkpoint);
  {
    std::ofstream extra(path, std::ios::binary | std::ios::app);
    extra.put('x');
  }
  ExpectRejected([&] { ReadRenderCheckpoint(path, checkpoint.identity, checkpoint.layout); },
                 "trailing payload bytes are rejected");

  invalid = checkpoint;
  invalid.width = invalid.height = invalid.pass_stride = std::numeric_limits<uint32_t>::max();
  ExpectRejected([&] { WriteRenderCheckpoint(path, invalid); }, "dimension overflow is rejected");
  invalid = checkpoint;
  invalid.rendered_samples = 0;
  ExpectRejected([&] { WriteRenderCheckpoint(path, invalid); }, "zero-sample snapshot is rejected");
  invalid = checkpoint;
  invalid.sample_offset = std::numeric_limits<int>::max();
  ExpectRejected([&] { WriteRenderCheckpoint(path, invalid); }, "sample range overflow is rejected");
  invalid = checkpoint;
  invalid.adaptive_sampling_threshold = std::numeric_limits<float>::quiet_NaN();
  ExpectRejected([&] { WriteRenderCheckpoint(path, invalid); }, "nonfinite adaptive threshold is rejected");
  fs::remove(path);
  fs::remove(directory);
  return failures ? 1 : 0;
}
