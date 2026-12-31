// SPDX-License-Identifier: Apache-2.0
#include "cycles_houdini/render_checkpoint.h"

#include <array>
#include <chrono>
#include <cmath>
#include <cstring>
#include <fstream>
#include <limits>
#include <random>

#ifdef _WIN32
#  define NOMINMAX
#  include <windows.h>
#endif

namespace cycles_houdini {
namespace {

constexpr char kMagic[8] = {'H', 'C', 'Y', 'C', 'C', 'P', '0', '1'};
constexpr uint64_t kFixedBytes = 72;  // Header (64) and trailing checksum (8).
constexpr uint32_t kMaxTextBytes = 1024 * 1024;
constexpr uint64_t kFnvOffset = 14695981039346656037ull;
constexpr uint64_t kFnvPrime = 1099511628211ull;

bool IsLittleEndian()
{
  const uint32_t word = 1;
  return *reinterpret_cast<const unsigned char *>(&word) == 1;
}

void HashBytes(uint64_t &hash, const void *bytes, const size_t count)
{
  const auto *data = static_cast<const unsigned char *>(bytes);
  for (size_t i = 0; i < count; ++i) {
    hash = (hash ^ data[i]) * kFnvPrime;
  }
}

uint64_t PixelCount(const RenderCheckpoint &checkpoint)
{
  if (checkpoint.width == 0 || checkpoint.height == 0 || checkpoint.pass_stride == 0) {
    throw CheckpointError("Checkpoint dimensions and pass stride must be positive");
  }
  const uint64_t area = uint64_t(checkpoint.width) * checkpoint.height;
  if (area > std::numeric_limits<uint64_t>::max() / checkpoint.pass_stride / sizeof(float)) {
    throw CheckpointError("Checkpoint dimensions overflow the payload size");
  }
  return area * checkpoint.pass_stride;
}

void Validate(const RenderCheckpoint &checkpoint)
{
  if (checkpoint.identity.empty() || checkpoint.layout.empty() ||
      checkpoint.identity.size() > kMaxTextBytes || checkpoint.layout.size() > kMaxTextBytes) {
    throw CheckpointError("Checkpoint requires bounded scene identity and film layout");
  }
  if (checkpoint.rendered_samples == 0 ||
      checkpoint.rendered_samples > uint64_t(std::numeric_limits<int>::max()) ||
      checkpoint.sample_offset > uint64_t(std::numeric_limits<int>::max()) - checkpoint.rendered_samples) {
    throw CheckpointError("Checkpoint sample range is invalid");
  }
  if (!std::isfinite(checkpoint.adaptive_sampling_threshold) ||
      checkpoint.adaptive_sampling_threshold < 0.0f) {
    throw CheckpointError("Checkpoint adaptive threshold is invalid");
  }
  if (PixelCount(checkpoint) != checkpoint.pixels.size()) {
    throw CheckpointError("Checkpoint payload does not match its film layout");
  }
}

struct Writer {
  std::ofstream stream;
  uint64_t checksum = kFnvOffset;

  explicit Writer(const std::filesystem::path &path) : stream(path, std::ios::binary | std::ios::trunc)
  {
    if (!stream) {
      throw CheckpointError("Cannot create checkpoint temporary file");
    }
  }

  void Bytes(const void *data, const size_t size)
  {
    stream.write(static_cast<const char *>(data), static_cast<std::streamsize>(size));
    if (!stream) {
      throw CheckpointError("Checkpoint write failed");
    }
    HashBytes(checksum, data, size);
  }

  void Word(const uint64_t value, const size_t size)
  {
    std::array<unsigned char, 8> bytes{};
    for (size_t i = 0; i < size; ++i) {
      bytes[i] = static_cast<unsigned char>(value >> (8 * i));
    }
    Bytes(bytes.data(), size);
  }
};

struct Reader {
  std::ifstream stream;
  uint64_t checksum = kFnvOffset;

  explicit Reader(const std::filesystem::path &path) : stream(path, std::ios::binary)
  {
    if (!stream) {
      throw CheckpointError("Cannot open requested checkpoint");
    }
  }

  void Bytes(void *data, const size_t size)
  {
    stream.read(static_cast<char *>(data), static_cast<std::streamsize>(size));
    if (!stream) {
      throw CheckpointError("Checkpoint is truncated or unreadable");
    }
    HashBytes(checksum, data, size);
  }

  uint64_t Word(const size_t size)
  {
    std::array<unsigned char, 8> bytes{};
    Bytes(bytes.data(), size);
    uint64_t value = 0;
    for (size_t i = 0; i < size; ++i) {
      value |= uint64_t(bytes[i]) << (8 * i);
    }
    return value;
  }
};

// Creating the scratch directory is exclusive even when independent render
// processes checkpoint into the same output directory.
struct Scratch {
  std::filesystem::path directory;
  std::filesystem::path file;

  explicit Scratch(const std::filesystem::path &parent)
  {
    std::random_device random;
    for (int attempt = 0; attempt < 32; ++attempt) {
      const auto name = ".cycles-checkpoint-" + std::to_string(random()) + "-" + std::to_string(random());
      const auto candidate = parent / name;
      std::error_code error;
      if (std::filesystem::create_directory(candidate, error)) {
        directory = candidate;
        file = directory / "pending";
        return;
      }
    }
    throw CheckpointError("Cannot allocate checkpoint temporary directory");
  }

  ~Scratch()
  {
    std::error_code error;
    std::filesystem::remove(file, error);
    std::filesystem::remove(directory, error);
  }
};

}  // namespace

void WriteRenderCheckpoint(const std::filesystem::path &path, const RenderCheckpoint &checkpoint)
{
  Validate(checkpoint);
  if (path.filename().empty()) {
    throw CheckpointError("Checkpoint must name a file");
  }
  const auto absolute = std::filesystem::absolute(path);
  std::filesystem::create_directories(absolute.parent_path());
  Scratch scratch(absolute.parent_path());
  Writer writer(scratch.file);
  writer.Bytes(kMagic, sizeof(kMagic));
  writer.Word(1, 4);
  writer.Word(checkpoint.width, 4);
  writer.Word(checkpoint.height, 4);
  writer.Word(checkpoint.pass_stride, 4);
  writer.Word(checkpoint.rendered_samples, 8);
  writer.Word(checkpoint.sample_offset, 8);
  uint32_t threshold_bits;
  std::memcpy(&threshold_bits, &checkpoint.adaptive_sampling_threshold, 4);
  writer.Word(threshold_bits, 4);
  writer.Word(checkpoint.path_trace_finished ? 1 : 0, 4);
  writer.Word(checkpoint.identity.size(), 4);
  writer.Word(checkpoint.layout.size(), 4);
  writer.Word(checkpoint.pixels.size(), 8);
  writer.Bytes(checkpoint.identity.data(), checkpoint.identity.size());
  writer.Bytes(checkpoint.layout.data(), checkpoint.layout.size());
  if (IsLittleEndian()) {
    writer.Bytes(checkpoint.pixels.data(), checkpoint.pixels.size() * sizeof(float));
  }
  else {
    for (const float pixel : checkpoint.pixels) {
      uint32_t bits;
      std::memcpy(&bits, &pixel, 4);
      writer.Word(bits, 4);
    }
  }
  const uint64_t checksum = writer.checksum;
  writer.Word(checksum, 8);
  writer.stream.flush();
  if (!writer.stream) {
    throw CheckpointError("Checkpoint flush failed");
  }
  writer.stream.close();
  if (!writer.stream) {
    throw CheckpointError("Checkpoint close failed");
  }
#ifdef _WIN32
  if (!MoveFileExW(scratch.file.c_str(), absolute.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
    throw CheckpointError("Cannot atomically replace checkpoint (Windows error " +
                          std::to_string(GetLastError()) + ")");
  }
#else
  std::filesystem::rename(scratch.file, absolute);
#endif
}

RenderCheckpoint ReadRenderCheckpoint(const std::filesystem::path &path,
                                      const std::string &expected_identity,
                                      const std::string &expected_layout,
                                      const uint64_t max_payload_bytes)
{
  const uint64_t file_size = std::filesystem::file_size(path);
  if (file_size < kFixedBytes) {
    throw CheckpointError("Checkpoint is shorter than its header");
  }
  Reader reader(path);
  char magic[8];
  reader.Bytes(magic, 8);
  if (std::memcmp(magic, kMagic, 8) != 0 || reader.Word(4) != 1) {
    throw CheckpointError("Unsupported checkpoint format");
  }
  RenderCheckpoint checkpoint;
  checkpoint.width = static_cast<uint32_t>(reader.Word(4));
  checkpoint.height = static_cast<uint32_t>(reader.Word(4));
  checkpoint.pass_stride = static_cast<uint32_t>(reader.Word(4));
  checkpoint.rendered_samples = reader.Word(8);
  checkpoint.sample_offset = reader.Word(8);
  const uint32_t threshold_bits = static_cast<uint32_t>(reader.Word(4));
  std::memcpy(&checkpoint.adaptive_sampling_threshold, &threshold_bits, 4);
  const uint64_t finished = reader.Word(4);
  if (finished > 1) {
    throw CheckpointError("Invalid checkpoint completion flag");
  }
  checkpoint.path_trace_finished = finished != 0;
  const uint64_t identity_size = reader.Word(4);
  const uint64_t layout_size = reader.Word(4);
  const uint64_t count = reader.Word(8);
  if (identity_size > kMaxTextBytes || layout_size > kMaxTextBytes ||
      count > max_payload_bytes / sizeof(float) || count > std::numeric_limits<size_t>::max() / sizeof(float) ||
      count != PixelCount(checkpoint) ||
      count > (std::numeric_limits<uint64_t>::max() - kFixedBytes - identity_size - layout_size) / sizeof(float) ||
      file_size != kFixedBytes + identity_size + layout_size + count * sizeof(float)) {
    throw CheckpointError("Checkpoint payload size or film layout is invalid");
  }
  checkpoint.identity.resize(static_cast<size_t>(identity_size));
  checkpoint.layout.resize(static_cast<size_t>(layout_size));
  reader.Bytes(checkpoint.identity.data(), checkpoint.identity.size());
  reader.Bytes(checkpoint.layout.data(), checkpoint.layout.size());
  if (expected_identity.empty() || checkpoint.identity != expected_identity ||
      expected_layout.empty() || checkpoint.layout != expected_layout) {
    throw CheckpointError("Checkpoint belongs to a different scene, build, or film layout");
  }
  checkpoint.pixels.resize(static_cast<size_t>(count));
  if (IsLittleEndian()) {
    reader.Bytes(checkpoint.pixels.data(), checkpoint.pixels.size() * sizeof(float));
  }
  else {
    for (float &pixel : checkpoint.pixels) {
      const uint32_t bits = static_cast<uint32_t>(reader.Word(4));
      std::memcpy(&pixel, &bits, 4);
    }
  }
  const uint64_t checksum = reader.checksum;
  if (reader.Word(8) != checksum) {
    throw CheckpointError("Checkpoint checksum does not match its contents");
  }
  Validate(checkpoint);
  return checkpoint;
}

}  // namespace cycles_houdini
