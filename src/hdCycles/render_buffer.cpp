/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "render_buffer.h"
#include "session.h"
#include "util/half.h"

#include <pxr/base/gf/vec3i.h>
#include <pxr/base/gf/vec4f.h>

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

uint64_t NextResourceRequestSerial()
{
  static std::atomic<uint64_t> serial{0};
  return serial.fetch_add(1, std::memory_order_relaxed) + 1;
}

void RenderBufferDiag(const char *event, const void *buffer = nullptr)
{
  const char *diagFile = std::getenv("HDCYCLES_IPR_DISPLAY_DIAG_FILE");
  if (std::getenv("HDCYCLES_IPR_DISPLAY_DIAG") == nullptr && !diagFile) {
    return;
  }
  if (buffer) {
    std::fprintf(stderr, "HDCYCLES_IPR_DISPLAY_DIAG event=%s buffer=%p\n", event, buffer);
  }
  else {
    std::fprintf(stderr, "HDCYCLES_IPR_DISPLAY_DIAG event=%s\n", event);
  }
  std::fflush(stderr);

  if (diagFile) {
    if (FILE *file = std::fopen(diagFile, "a")) {
      if (buffer) {
        std::fprintf(file, "HDCYCLES_IPR_DISPLAY_DIAG event=%s buffer=%p\n", event, buffer);
      }
      else {
        std::fprintf(file, "HDCYCLES_IPR_DISPLAY_DIAG event=%s\n", event);
      }
      std::fclose(file);
    }
  }
}

bool InitializeOnAllocate()
{
  static const bool enabled = std::getenv("HDCYCLES_INITIALIZE_RENDER_BUFFER_ON_ALLOCATE") !=
                              nullptr;
  return enabled;
}

bool MapReturnsNull()
{
  static const bool enabled = std::getenv("HDCYCLES_RENDER_BUFFER_MAP_RETURNS_NULL") != nullptr;
  return enabled;
}

bool CpuMapNullUntilResource()
{
  static const bool enabled = []() {
    const char *value = std::getenv("HDCYCLES_RENDER_BUFFER_CPU_MAP_POLICY");
    return value && std::strcmp(value, "null_until_resource") == 0;
  }();
  return enabled;
}

bool PreserveCpuMapUntilDisplayUpload()
{
  static const bool enabled = []() {
    const char *value = std::getenv("HDCYCLES_RENDER_BUFFER_CPU_MAP_POLICY");
    return value == nullptr || std::strcmp(value, "preserve_until_display_upload") == 0;
  }();
  return enabled;
}

bool HgiColorResourceMode()
{
  static const bool enabled = []() {
    const char *value = std::getenv("HDCYCLES_RENDER_BUFFER_RESOURCE_MODE");
    const bool enabledByDefault = value == nullptr;
    return enabledByDefault || std::strcmp(value, "solid_color_hgi") == 0 ||
           std::strcmp(value, "viewport_color_hgi") == 0;
  }();
  return enabled;
}

bool IsHgiColorResourceFormat(const HdFormat format)
{
  return format == HdFormatFloat16Vec3 || format == HdFormatFloat16Vec4 ||
         format == HdFormatFloat32Vec3 || format == HdFormatFloat32Vec4;
}

HgiFormat ToHgiColorFormat(const HdFormat format)
{
  switch (format) {
    case HdFormatFloat16Vec3:
      return HgiFormatFloat16Vec3;
    case HdFormatFloat16Vec4:
      return HgiFormatFloat16Vec4;
    case HdFormatFloat32Vec3:
      return HgiFormatFloat32Vec3;
    case HdFormatFloat32Vec4:
      return HgiFormatFloat32Vec4;
    default:
      return HgiFormatInvalid;
  }
}

bool MapOnlyColorFormats()
{
  static const bool enabled = std::getenv("HDCYCLES_RENDER_BUFFER_MAP_ONLY_COLOR_FORMATS") !=
                              nullptr;
  return enabled;
}

void FillBlackOpaqueFallback(std::vector<uint8_t> &data,
                             const unsigned int width,
                             const unsigned int height,
                             const HdFormat format)
{
  std::fill(data.begin(), data.end(), uint8_t(0));

  const size_t pixelCount = size_t(width) * size_t(height);
  switch (format) {
    case HdFormatUNorm8Vec4:
      for (size_t i = 0; i < pixelCount; ++i) {
        data[i * 4 + 3] = 255;
      }
      break;
    case HdFormatFloat16Vec4: {
      half *pixels = reinterpret_cast<half *>(data.data());
      const half alpha = float_to_half_image(1.0f);
      for (size_t i = 0; i < pixelCount; ++i) {
        pixels[i * 4 + 3] = alpha;
      }
      break;
    }
    case HdFormatFloat32Vec4: {
      float *pixels = reinterpret_cast<float *>(data.data());
      for (size_t i = 0; i < pixelCount; ++i) {
        pixels[i * 4 + 3] = 1.0f;
      }
      break;
    }
    default:
      break;
  }
}

}  // namespace

HdCyclesRenderBuffer::HdCyclesRenderBuffer(const SdfPath &bprimId) : HdRenderBuffer(bprimId)
{
  RenderBufferDiag("render_buffer_ctor", this);
}

HdCyclesRenderBuffer::HdCyclesRenderBuffer(const SdfPath &bprimId, Hgi *hgi)
    : HdRenderBuffer(bprimId), _hgi(hgi)
{
  RenderBufferDiag("render_buffer_ctor", this);
}

HdCyclesRenderBuffer::~HdCyclesRenderBuffer()
{
  _DestroyTextureResource();
  RenderBufferDiag("render_buffer_dtor", this);
}

void HdCyclesRenderBuffer::Finalize(HdRenderParam *renderParam)
{
  RenderBufferDiag("render_buffer_finalize_enter", this);
  // Remove this render buffer from AOV bindings
  // This ensures that 'OutputDriver' does not attempt to write to it anymore
  static_cast<HdCyclesSession *>(renderParam)->RemoveAovBinding(this);

  HdRenderBuffer::Finalize(renderParam);
  RenderBufferDiag("render_buffer_finalize_return", this);
}

bool HdCyclesRenderBuffer::Allocate(const GfVec3i &dimensions,
                                    HdFormat format,
                                    bool /*multiSampled*/)
{
  RenderBufferDiag("render_buffer_allocate_enter", this);
  if (dimensions[2] != 1) {
    TF_RUNTIME_ERROR("HdCyclesRenderBuffer::Allocate called with dimensions that are not 2D.");
    RenderBufferDiag("render_buffer_allocate_return_bad_depth", this);
    return false;
  }

  const size_t newSize = dimensions[0] * dimensions[1] * HdDataSizeOfFormat(format);
  const bool resourceEligible = HgiColorResourceMode() && _hgi && IsHgiColorResourceFormat(format);
  if (_width == static_cast<unsigned int>(dimensions[0]) &&
      _height == static_cast<unsigned int>(dimensions[1]) && _format == format &&
      _dataSize == newSize && (!resourceEligible || _textureResource))
  {
    RenderBufferDiag("render_buffer_allocate_return_unchanged", this);
    return true;
  }

  if (IsMapped()) {
    TF_RUNTIME_ERROR("HdCyclesRenderBuffer::Allocate called while buffer is mapped.");
    RenderBufferDiag("render_buffer_allocate_return_mapped", this);
    return false;
  }

  _width = dimensions[0];
  _height = dimensions[1];
  _format = format;
  _dataSize = newSize;
  _resourceUsed = false;
  _cpuPixelsClearedForResource = false;
  _DestroyTextureResource();

  if (std::getenv("HDCYCLES_IPR_DISPLAY_DIAG") != nullptr) {
    std::fprintf(stderr,
                 "HDCYCLES_IPR_DISPLAY_DIAG event=render_buffer_allocate_details buffer=%p "
                 "width=%u height=%u format=%d data_size=%zu init_on_allocate=%d\n",
                 static_cast<void *>(this),
                 _width,
                 _height,
                 int(_format),
                 _dataSize,
                 int(InitializeOnAllocate()));
    std::fflush(stderr);
  }

  if (InitializeOnAllocate()) {
    _data.resize(_dataSize);
    FillBlackOpaqueFallback(_data, _width, _height, _format);
  }

  if (resourceEligible) {
    _CreateTextureResource();
  }

  RenderBufferDiag("render_buffer_allocate_return", this);
  return true;
}

void HdCyclesRenderBuffer::_Deallocate()
{
  RenderBufferDiag("render_buffer_deallocate_enter", this);
  _DestroyTextureResource();
  _width = 0u;
  _height = 0u;
  _format = HdFormatInvalid;

  _data.clear();
  _data.shrink_to_fit();
  _dataSize = 0;

  RenderBufferDiag("render_buffer_deallocate_return", this);
}

bool HdCyclesRenderBuffer::_CreateTextureResource()
{
  if (!_hgi || !IsHgiColorResourceFormat(_format)) {
    return false;
  }

  if (_textureResource) {
    RenderBufferDiag("render_buffer_resource_recreate", this);
    _DestroyTextureResource();
  }

  HgiTextureDesc texDesc;
  texDesc.usage = HgiTextureUsageBitsColorTarget | HgiTextureUsageBitsShaderRead;
  texDesc.format = ToHgiColorFormat(_format);
  texDesc.type = HgiTextureType2D;
  texDesc.dimensions = GfVec3i(_width, _height, 1);
  texDesc.sampleCount = HgiSampleCount1;

  _textureResource = _hgi->CreateTexture(texDesc);
  if (!_textureResource) {
    RenderBufferDiag("render_buffer_hgi_resource_create_failed", this);
    return false;
  }

  {
    const std::lock_guard<std::mutex> lock(_resourceMutex);
    _resource = VtValue(_textureResource);
  }
  RenderBufferDiag("render_buffer_hgi_resource_created", this);
  return true;
}

void HdCyclesRenderBuffer::_DestroyTextureResource()
{
  if (_hgi && _textureResource) {
    _hgi->DestroyTexture(&_textureResource);
    RenderBufferDiag("render_buffer_resource_destroy", this);
  }
  const std::lock_guard<std::mutex> lock(_resourceMutex);
  _resource = VtValue();
}

bool HdCyclesRenderBuffer::HasResource() const
{
  const std::lock_guard<std::mutex> lock(_resourceMutex);
  return !_resource.IsEmpty();
}

void *HdCyclesRenderBuffer::Map()
{
  RenderBufferDiag("render_buffer_map_enter", this);
  const bool hasResource = HasResource();
  // Houdini SceneViewer is unstable when it consumes HDCycles viewport color
  // through CPU Map(); resource-backed buffers must be presented through Hgi.
  if (hasResource && !PreserveCpuMapUntilDisplayUpload()) {
    RenderBufferDiag("render_buffer_map_return_null_resource_backed", this);
    return nullptr;
  }
  if (hasResource) {
    RenderBufferDiag("render_buffer_map_preserve_cpu_fallback_resource_backed", this);
  }
  if (CpuMapNullUntilResource() && !hasResource) {
    RenderBufferDiag("render_buffer_map_return_null_no_resource", this);
    return nullptr;
  }
  if (MapReturnsNull()) {
    RenderBufferDiag("render_buffer_map_return_forced_null", this);
    return nullptr;
  }
  if (MapOnlyColorFormats() && _format != HdFormatFloat16Vec4 && _format != HdFormatFloat32Vec4) {
    RenderBufferDiag("render_buffer_map_return_non_color_forced_null", this);
    return nullptr;
  }

  _dataMutex.lock();
  if (_data.size() != _dataSize) {
    _data.resize(_dataSize);
  }

  ++_mapped;

  RenderBufferDiag("render_buffer_map_return", this);
  return _data.data();
}

void HdCyclesRenderBuffer::Unmap()
{
  RenderBufferDiag("render_buffer_unmap_enter", this);
  if (_mapped <= 0) {
    RenderBufferDiag("render_buffer_unmap_return_not_mapped", this);
    return;
  }
  --_mapped;
  _dataMutex.unlock();
  RenderBufferDiag("render_buffer_unmap_return", this);
}

bool HdCyclesRenderBuffer::IsMapped() const
{
  return _mapped != 0;
}

void HdCyclesRenderBuffer::Resolve() {}

bool HdCyclesRenderBuffer::IsConverged() const
{
  RenderBufferDiag("render_buffer_is_converged", this);
  return _converged;
}

void HdCyclesRenderBuffer::SetConverged(bool converged)
{
  _converged = converged;
}

bool HdCyclesRenderBuffer::IsResourceUsed() const
{
  return _resourceUsed;
}

void HdCyclesRenderBuffer::ClearCpuPixelsForResource()
{
  if (_cpuPixelsClearedForResource.exchange(true)) {
    return;
  }

  const std::lock_guard<std::mutex> lock(_dataMutex);
  std::fill(_data.begin(), _data.end(), uint8_t{0});
  RenderBufferDiag("render_buffer_cpu_pixels_cleared_for_hgi", this);
}

VtValue HdCyclesRenderBuffer::GetResource(bool multiSampled) const
{
  TF_UNUSED(multiSampled);

  if (HgiColorResourceMode() && HasResource()) {
    _resourceUsed = true;
    _resourceRequestSerial.store(NextResourceRequestSerial(), std::memory_order_relaxed);
    RenderBufferDiag("render_buffer_resource_requested", this);
  }

  VtValue resource;
  {
    const std::lock_guard<std::mutex> lock(_resourceMutex);
    resource = _resource;
  }

  if (resource.IsEmpty()) {
    RenderBufferDiag("render_buffer_get_resource_return_empty_no_resource", this);
  }
  else {
    RenderBufferDiag("render_buffer_get_resource_return_resource", this);
  }
  RenderBufferDiag("render_buffer_get_resource", this);
  return resource;
}

void HdCyclesRenderBuffer::SetResource(const VtValue &resource)
{
  RenderBufferDiag("render_buffer_set_resource", this);
  const std::lock_guard<std::mutex> lock(_resourceMutex);
  _resource = resource;
}

HgiTextureHandle HdCyclesRenderBuffer::GetNativeTextureResource() const
{
  const std::lock_guard<std::mutex> lock(_resourceMutex);
  return _textureResource;
}

std::vector<uint8_t> HdCyclesRenderBuffer::CopyPixels() const
{
  const std::lock_guard<std::mutex> lock(_dataMutex);
  return _data;
}

namespace {

struct SimpleConversion {
  static float convert(const float value)
  {
    return value;
  }
};
struct IdConversion {
  static int32_t convert(const float value)
  {
    return static_cast<int32_t>(value) - 1;
  }
};
struct UInt8Conversion {
  static uint8_t convert(const float value)
  {
    return static_cast<uint8_t>(value * 255.f);
  }
};
struct SInt8Conversion {
  static int8_t convert(const float value)
  {
    return static_cast<int8_t>(value * 127.f);
  }
};
struct HalfConversion {
  static half convert(const float value)
  {
    return float_to_half_image(value);
  }
};

template<typename SrcT, typename DstT, typename Convertor = SimpleConversion>
void writePixels(const SrcT *srcPtr,
                 const GfVec2i &srcSize,
                 const int srcChannelCount,
                 DstT *dstPtr,
                 const GfVec2i &dstSize,
                 const int dstChannelCount,
                 const Convertor &convertor = {})
{
  const auto writeSize = GfVec2i(GfMin(srcSize[0], dstSize[0]), GfMin(srcSize[1], dstSize[1]));
  const auto writeChannelCount = GfMin(srcChannelCount, dstChannelCount);

  for (int y = 0; y < writeSize[1]; ++y) {
    for (int x = 0; x < writeSize[0]; ++x) {
      for (int c = 0; c < writeChannelCount; ++c) {
        dstPtr[x * dstChannelCount + c] = convertor.convert(srcPtr[x * srcChannelCount + c]);
      }
    }
    srcPtr += srcSize[0] * srcChannelCount;
    dstPtr += dstSize[0] * dstChannelCount;
  }
}

}  // namespace

void HdCyclesRenderBuffer::WritePixels(const float *srcPixels,
                                       const PXR_NS::GfVec2i &srcOffset,
                                       const GfVec2i &srcDims,
                                       const int srcChannels,
                                       bool isId)
{
  uint8_t *dstPixels = _data.data();

  const size_t formatSize = HdDataSizeOfFormat(_format);
  dstPixels += srcOffset[1] * (formatSize * _width) + srcOffset[0] * formatSize;

  switch (_format) {
    case HdFormatUNorm8:
    case HdFormatUNorm8Vec2:
    case HdFormatUNorm8Vec3:
    case HdFormatUNorm8Vec4:
      writePixels(srcPixels,
                  srcDims,
                  srcChannels,
                  dstPixels,
                  GfVec2i(_width, _height),
                  1 + (_format - HdFormatUNorm8),
                  UInt8Conversion());
      break;

    case HdFormatSNorm8:
    case HdFormatSNorm8Vec2:
    case HdFormatSNorm8Vec3:
    case HdFormatSNorm8Vec4:
      writePixels(srcPixels,
                  srcDims,
                  srcChannels,
                  dstPixels,
                  GfVec2i(_width, _height),
                  1 + (_format - HdFormatSNorm8),
                  SInt8Conversion());
      break;

    case HdFormatFloat16:
    case HdFormatFloat16Vec2:
    case HdFormatFloat16Vec3:
    case HdFormatFloat16Vec4:
      writePixels(srcPixels,
                  srcDims,
                  srcChannels,
                  reinterpret_cast<half *>(dstPixels),
                  GfVec2i(_width, _height),
                  1 + (_format - HdFormatFloat16),
                  HalfConversion());
      break;

    case HdFormatFloat32:
    case HdFormatFloat32Vec2:
    case HdFormatFloat32Vec3:
    case HdFormatFloat32Vec4:
      writePixels(srcPixels,
                  srcDims,
                  srcChannels,
                  reinterpret_cast<float *>(dstPixels),
                  GfVec2i(_width, _height),
                  1 + (_format - HdFormatFloat32));
      break;

    case HdFormatInt32:
      // Special case for ID AOVs (see 'HdCyclesMesh::Sync')
      if (isId) {
        writePixels(srcPixels,
                    srcDims,
                    srcChannels,
                    reinterpret_cast<int *>(dstPixels),
                    GfVec2i(_width, _height),
                    1,
                    IdConversion());
      }
      else {
        writePixels(srcPixels,
                    srcDims,
                    srcChannels,
                    reinterpret_cast<int *>(dstPixels),
                    GfVec2i(_width, _height),
                    1);
      }
      break;
    case HdFormatInt32Vec2:
    case HdFormatInt32Vec3:
    case HdFormatInt32Vec4:
      writePixels(srcPixels,
                  srcDims,
                  srcChannels,
                  reinterpret_cast<int *>(dstPixels),
                  GfVec2i(_width, _height),
                  1 + (_format - HdFormatInt32));
      break;

    default:
      TF_RUNTIME_ERROR("HdCyclesRenderBuffer::WritePixels called with unsupported format.");
      break;
  }
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
