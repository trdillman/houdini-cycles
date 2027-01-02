// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <cstdint>
#include <filesystem>
#include <stdexcept>
#include <string>
#include <vector>

namespace cycles_houdini {

struct RenderCheckpointState {
  std::string type;
  uint32_t version = 1;
  std::vector<unsigned char> bytes;
};

struct RenderCheckpoint {
  std::string identity;
  std::string layout;
  uint32_t width = 0;
  uint32_t height = 0;
  uint32_t pass_stride = 0;
  uint64_t rendered_samples = 0;
  uint64_t sample_offset = 0;
  float adaptive_sampling_threshold = 0.0f;
  bool path_trace_finished = false;
  // Unprocessed film, including adaptive per-pixel counts and Cryptomatte ranks.
  std::vector<float> pixels;
  // Required engine state; unknown types/versions are rejected on read.
  std::vector<RenderCheckpointState> states;
};

class CheckpointError : public std::runtime_error {
 public:
  using std::runtime_error::runtime_error;
};

// A failed write leaves the previous complete checkpoint intact. The checksum
// detects accidental corruption; it is not an authenticity or trust boundary.
void WriteRenderCheckpoint(const std::filesystem::path &path, const RenderCheckpoint &checkpoint);

RenderCheckpoint ReadRenderCheckpoint(const std::filesystem::path &path,
                                      const std::string &expected_identity,
                                      const std::string &expected_layout,
                                      uint64_t max_payload_bytes = uint64_t(8) << 30);

}  // namespace cycles_houdini
