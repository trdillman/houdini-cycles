// SPDX-License-Identifier: Apache-2.0
// Run only under the workstation GPU owner. The CPU loader test writes the
// lossless mip/topology blobs and expected values from the native Ptex library.
#include <cmath>
#include <cstdint>
#include <cuda_runtime.h>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

#define ccl_device_inline __device__ __forceinline__
#define ccl_device_noinline __device__ __noinline__
__device__ float clamp(float v, float lo, float hi)
{
  return fminf(fmaxf(v, lo), hi);
}
__device__ int clamp(int v, int lo, int hi)
{
  return min(max(v, lo), hi);
}
#include "util/ptex_filter_types.h"
struct PtexAccess {
  const float4 *data;
  const float4 *table;
};
__device__ PtexRGBA ReadData(PtexAccess ctx, int index)
{
  float4 v = ctx.data[index];
  PtexRGBA p;
  p.x = v.x;
  p.y = v.y;
  p.z = v.z;
  p.w = v.w;
  return p;
}
__device__ PtexRGBA ReadTable(PtexAccess ctx, int index)
{
  float4 v = ctx.table[index];
  PtexRGBA p;
  p.x = v.x;
  p.y = v.y;
  p.z = v.z;
  p.w = v.w;
  return p;
}
#define PTEX_READ_DATA(ctx, index) ReadData(ctx, index)
#define PTEX_READ_TABLE(ctx, index) ReadTable(ctx, index)
#include "util/ptex_filter.h"

struct Sample {
  int32_t face, filter;
  float u, v, dxu, dxv, dyu, dyv, expected[4];
};
__global__ void Evaluate(
    PtexAccess ctx, const Sample *samples, float4 *results, int count, int ablation)
{
  int i = int(blockIdx.x * blockDim.x + threadIdx.x);
  if (i >= count)
    return;
  Sample s = samples[i];
  if (ablation == 1)
    s.dxu = s.dxv = s.dyu = s.dyv = 0;
  if (ablation == 3 && int(ctx.table[0].y) != 0)
    s.filter = 0;
  PtexRGBA p = ptex_native_filter(ctx, s.face, s.u, s.v, s.dxu, s.dxv, s.dyu, s.dyv, s.filter);
  results[i] = make_float4(p.x, p.y, p.z, p.w);
}
void Cuda(cudaError_t error)
{
  if (error != cudaSuccess)
    throw std::runtime_error(cudaGetErrorString(error));
}
void Check(const std::filesystem::path &path, int ablation)
{
  std::ifstream file(path, std::ios::binary);
  uint32_t header[4];
  file.read(reinterpret_cast<char *>(header), sizeof(header));
  if (!file || header[0] != 0x50545832 || header[1] % 4 || header[2] % 4 || header[3] == 0)
    throw std::runtime_error("invalid native Ptex GPU fixture");
  std::vector<float4> data(header[1] / 4), table(header[2] / 4), actual(header[3]);
  std::vector<Sample> samples(header[3]);
  file.read(reinterpret_cast<char *>(data.data()), std::streamsize(data.size() * sizeof(float4)));
  file.read(reinterpret_cast<char *>(table.data()),
            std::streamsize(table.size() * sizeof(float4)));
  file.read(reinterpret_cast<char *>(samples.data()),
            std::streamsize(samples.size() * sizeof(Sample)));
  if (!file)
    throw std::runtime_error("truncated native Ptex GPU fixture");
  if (ablation == 2)
    for (int face = 0; face < int(table[0].x); face++)
      table[3 + 3 * face] = make_float4(-1, -1, -1, -1);
  float4 *device_data = nullptr, *device_table = nullptr, *device_results = nullptr;
  Sample *device_samples = nullptr;
  Cuda(cudaMalloc(&device_data, data.size() * sizeof(float4)));
  Cuda(cudaMalloc(&device_table, table.size() * sizeof(float4)));
  Cuda(cudaMalloc(&device_samples, samples.size() * sizeof(Sample)));
  Cuda(cudaMalloc(&device_results, actual.size() * sizeof(float4)));
  Cuda(cudaMemcpy(device_data, data.data(), data.size() * sizeof(float4), cudaMemcpyHostToDevice));
  Cuda(cudaMemcpy(
      device_table, table.data(), table.size() * sizeof(float4), cudaMemcpyHostToDevice));
  Cuda(cudaMemcpy(
      device_samples, samples.data(), samples.size() * sizeof(Sample), cudaMemcpyHostToDevice));
  Evaluate<<<(samples.size() + 63) / 64, 64>>>(
      {device_data, device_table}, device_samples, device_results, int(samples.size()), ablation);
  Cuda(cudaGetLastError());
  Cuda(cudaDeviceSynchronize());
  Cuda(cudaMemcpy(
      actual.data(), device_results, actual.size() * sizeof(float4), cudaMemcpyDeviceToHost));
  Cuda(cudaFree(device_data));
  Cuda(cudaFree(device_table));
  Cuda(cudaFree(device_samples));
  Cuda(cudaFree(device_results));
  for (size_t i = 0; i < samples.size(); i++)
    for (int c = 0; c < 4; c++) {
      const float value = reinterpret_cast<const float *>(&actual[i])[c];
      if (!std::isfinite(value) || std::abs(value - samples[i].expected[c]) > 2e-4f) {
        std::cerr << path.filename() << " sample=" << i << " face=" << samples[i].face
                  << " mode=" << samples[i].filter << " channel=" << c << " device=" << value
                  << " native=" << samples[i].expected[c] << '\n';
        throw std::runtime_error("CUDA Ptex filter differs from native reference");
      }
    }
  std::cout << path.filename() << ": " << samples.size()
            << " native-reference GPU samples passed\n";
}
int main(int argc, char **argv)
{
  try {
    if (argc < 2)
      throw std::runtime_error(
          "usage: ptex_cuda_filter_tests <fixture directory> "
          "[--ablate-footprint|--ablate-topology|--ablate-triangle]");
    int ablation = 0;
    if (argc > 2) {
      std::string flag = argv[2];
      ablation = flag == "--ablate-footprint" ? 1 :
                 flag == "--ablate-topology"  ? 2 :
                 flag == "--ablate-triangle"  ? 3 :
                                                0;
      if (ablation == 0)
        throw std::runtime_error("unknown ablation");
    }
    size_t files = 0;
    for (const auto &entry : std::filesystem::directory_iterator(argv[1]))
      if (entry.path().string().ends_with(".gpu.bin")) {
        Check(entry.path(), ablation);
        files++;
      }
    if (files == 0)
      throw std::runtime_error("no native Ptex GPU fixtures");
    std::cout << "ptex_cuda_filter_tests: " << files << " native fixture files passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
