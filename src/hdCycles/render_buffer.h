/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"

#include <pxr/imaging/hd/renderBuffer.h>
#include <pxr/imaging/hgi/hgi.h>
#include <pxr/imaging/hgi/texture.h>

#include <atomic>
#include <cstdint>
#include <mutex>

HDCYCLES_NAMESPACE_OPEN_SCOPE

class HdCyclesRenderBuffer final : public PXR_NS::HdRenderBuffer {
 public:
  HdCyclesRenderBuffer(const PXR_NS::SdfPath &bprimId);
  HdCyclesRenderBuffer(const PXR_NS::SdfPath &bprimId, PXR_NS::Hgi *hgi);
  ~HdCyclesRenderBuffer() override;

  void Finalize(PXR_NS::HdRenderParam *renderParam) override;

  bool Allocate(const PXR_NS::GfVec3i &dimensions,
                PXR_NS::HdFormat format,
                bool multiSampled) override;

  unsigned int GetWidth() const override
  {
    return _width;
  }

  unsigned int GetHeight() const override
  {
    return _height;
  }

  unsigned int GetDepth() const override
  {
    return 1u;
  }

  PXR_NS::HdFormat GetFormat() const override
  {
    return _format;
  }

  bool IsMultiSampled() const override
  {
    return false;
  }

  void *Map() override;

  void Unmap() override;

  bool IsMapped() const override;

  void Resolve() override;

  bool IsConverged() const override;

  void SetConverged(bool converged);

  bool IsResourceUsed() const;

  bool HasResource() const;

  void ClearCpuPixelsForResource();

  uint64_t GetResourceRequestSerial() const
  {
    return _resourceRequestSerial.load(std::memory_order_relaxed);
  }

  PXR_NS::VtValue GetResource(bool multiSampled = false) const override;

  void SetResource(const PXR_NS::VtValue &resource);

  // The buffer owns this native-format texture independently of the color
  // presentation texture. Scalar/depth buffers intentionally retain CPU Map.
  PXR_NS::HgiTextureHandle GetNativeTextureResource() const;

  std::vector<uint8_t> CopyPixels() const;

  void WritePixels(const float *pixels,
                   const PXR_NS::GfVec2i &offset,
                   const PXR_NS::GfVec2i &dims,
                   const int channels,
                   bool isId = false);

 private:
  void _Deallocate() override;
  bool _CreateTextureResource();
  void _DestroyTextureResource();

  unsigned int _width = 0u;
  unsigned int _height = 0u;
  PXR_NS::HdFormat _format = PXR_NS::HdFormatInvalid;
  size_t _dataSize = 0;

  std::vector<uint8_t> _data;
  mutable std::mutex _dataMutex;
  mutable std::mutex _resourceMutex;
  PXR_NS::VtValue _resource;
  PXR_NS::Hgi *_hgi = nullptr;
  PXR_NS::HgiTextureHandle _textureResource;
  mutable std::atomic_bool _resourceUsed = false;
  mutable std::atomic<uint64_t> _resourceRequestSerial{0};
  std::atomic_bool _cpuPixelsClearedForResource = false;

  std::atomic_int _mapped = 0;
  std::atomic_bool _converged = false;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
