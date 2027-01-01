/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "output_driver.h"
#include "deep_output.h"
#include "render_buffer.h"
#include "session.h"
#include "lpe_output.h"

#include "integrator/path_trace_tile.h"
#include "session/session.h"
#include "scene/scene.h"
#include "scene/film.h"

#include <cstdio>
#include <cstdlib>
#include <algorithm>
#include <array>
#include <sstream>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

const TfToken kAlphaAov("alpha");
const TfToken kCryptomatteObjectAov("cryptomatte_object");
const TfToken kCryptomatteObject01Aov("cryptomatte_object01");
const TfToken kCryptomatteMaterialAov("cryptomatte_material");
const TfToken kCryptomatteMaterial01Aov("cryptomatte_material01");
const TfToken kCryptomatteAssetAov("cryptomatte_asset");
const TfToken kCryptomatteAsset01Aov("cryptomatte_asset01");

bool DenoiseDiagnosticsEnabled()
{
  return std::getenv("HDCYCLES_DENOISE_OUTPUT_DIAG") != nullptr;
}

void WriteDenoiseRequestDiagnostic(const TfToken &aovName, const size_t channels)
{
  if (!DenoiseDiagnosticsEnabled()) {
    return;
  }
  std::fprintf(stderr,
               "HDCYCLES_DENOISE_OUTPUT_DIAG requested=%s channels=%zu\n",
               aovName.GetText(),
               channels);
  std::fflush(stderr);
  const char *path = std::getenv("HDCYCLES_IPR_DISPLAY_DIAG_FILE");
  if (path != nullptr && path[0] != '\0') {
    if (FILE *file = std::fopen(path, "a")) {
      std::fprintf(file,
                   "HDCYCLES_DENOISE_OUTPUT_DIAG requested=%s channels=%zu\n",
                   aovName.GetText(),
                   channels);
      std::fclose(file);
    }
  }
}

void WriteDenoiseSelectionDiagnostic(const char *selection,
                                     const bool guidingAlbedo,
                                     const bool guidingNormal)
{
  if (!DenoiseDiagnosticsEnabled()) {
    return;
  }
  std::fprintf(stderr,
               "HDCYCLES_DENOISE_OUTPUT_DIAG selected=%s guiding_albedo=%d guiding_normal=%d\n",
               selection,
               guidingAlbedo ? 1 : 0,
               guidingNormal ? 1 : 0);
  std::fflush(stderr);
  const char *path = std::getenv("HDCYCLES_IPR_DISPLAY_DIAG_FILE");
  if (path != nullptr && path[0] != '\0') {
    if (FILE *file = std::fopen(path, "a")) {
      std::fprintf(
          file,
          "HDCYCLES_DENOISE_OUTPUT_DIAG selected=%s guiding_albedo=%d guiding_normal=%d\n",
          selection,
          guidingAlbedo ? 1 : 0,
          guidingNormal ? 1 : 0);
      std::fclose(file);
    }
  }
}

void WriteIprDisplayEvent(const char *event)
{
  const char *path = std::getenv("HDCYCLES_IPR_DISPLAY_DIAG_FILE");
  if (std::getenv("HDCYCLES_IPR_DISPLAY_DIAG") == nullptr && !path) {
    return;
  }

  std::fprintf(stderr, "HDCYCLES_IPR_DISPLAY_DIAG event=%s\n", event);
  std::fflush(stderr);
  if (path && path[0] != '\0') {
    if (FILE *file = std::fopen(path, "a")) {
      std::fprintf(file, "HDCYCLES_IPR_DISPLAY_DIAG event=%s\n", event);
      std::fclose(file);
    }
  }
}

struct CryptomattePair {
  float id;
  float coverage;
};

bool GetCryptomatteLayerNames(const TfToken &aovName,
                              TfToken &baseName,
                              TfToken &secondName,
                              int &requestedLayer)
{
  for (const auto &names : {std::array<TfToken, 2>{kCryptomatteObjectAov,
                                                   kCryptomatteObject01Aov},
                            std::array<TfToken, 2>{kCryptomatteMaterialAov,
                                                   kCryptomatteMaterial01Aov},
                            std::array<TfToken, 2>{kCryptomatteAssetAov,
                                                   kCryptomatteAsset01Aov}})
  {
    if (aovName == names[0] || aovName == names[1]) {
      baseName = names[0];
      secondName = names[1];
      requestedLayer = aovName == names[1] ? 1 : 0;
      return true;
    }
  }
  return false;
}

bool GetCryptomattePixels(const OutputDriver::Tile &tile,
                          const TfToken &aovName,
                          float *pixels)
{
  TfToken baseName;
  TfToken secondName;
  int requestedLayer = 0;
  if (!GetCryptomatteLayerNames(aovName, baseName, secondName, requestedLayer)) {
    return false;
  }

  const size_t pixelCount = size_t(tile.size.x) * size_t(tile.size.y);
  std::vector<float> basePixels(pixelCount * 4);
  if (!tile.get_pass_pixels(baseName.GetString(), 4, basePixels.data())) {
    return false;
  }

  std::vector<float> secondPixels(pixelCount * 4);
  if (!tile.get_pass_pixels(secondName.GetString(), 4, secondPixels.data())) {
    if (requestedLayer == 0) {
      std::copy(basePixels.begin(), basePixels.end(), pixels);
      return true;
    }
    return false;
  }

  for (size_t pixel = 0; pixel < pixelCount; ++pixel) {
    const size_t offset = pixel * 4;
    std::array<CryptomattePair, 4> pairs = {
        CryptomattePair{basePixels[offset], basePixels[offset + 1]},
        CryptomattePair{basePixels[offset + 2], basePixels[offset + 3]},
        CryptomattePair{secondPixels[offset], secondPixels[offset + 1]},
        CryptomattePair{secondPixels[offset + 2], secondPixels[offset + 3]},
    };
    std::stable_sort(pairs.begin(), pairs.end(), [](const auto &left, const auto &right) {
      return left.coverage > right.coverage;
    });

    const size_t pairOffset = size_t(requestedLayer) * 2;
    pixels[offset] = pairs[pairOffset].id;
    pixels[offset + 1] = pairs[pairOffset].coverage;
    pixels[offset + 2] = pairs[pairOffset + 1].id;
    pixels[offset + 3] = pairs[pairOffset + 1].coverage;
  }
  return true;
}

bool GetAlphaPixels(const HdCyclesSession *renderParam,
                    const OutputDriver::Tile &tile,
                    const TfToken &aovName,
                    float *pixels)
{
  const size_t pixelCount = size_t(tile.size.x) * size_t(tile.size.y);
  std::vector<float> rgba(4 * pixelCount);
  bool found = tile.get_pass_pixels(renderParam->GetAovPassName(aovName.GetString()),
                                    4, rgba.data());
  if (!found) {
    if (const auto *pathTraceTile = dynamic_cast<const PathTraceTile *>(&tile)) {
      found = pathTraceTile->get_pass_pixels(
          PASS_COMBINED, PassMode::DENOISED, 4, rgba.data());
    }
  }
  if (!found) {
    found = tile.get_pass_pixels(HdAovTokens->color.GetString(), 4, rgba.data());
  }
  if (!found) {
    found = tile.get_pass_pixels(aovName.GetString(), 4, rgba.data());
  }
  if (!found) {
    return false;
  }

  for (size_t pixel = 0; pixel < pixelCount; ++pixel) {
    pixels[pixel] = rgba[(4 * pixel) + 3];
  }
  return true;
}

// Read by exact pass identity; arbitrary expressions must never fall back by type.
bool GetLpePixels(const HdCyclesSession *renderParam, const OutputDriver::Tile &tile,
                  const HdRenderPassAovBinding &binding,
                  const CyclesPassMapping &mapping,
                  const size_t channels,
                  float *pixels)
{
  if (channels < 1 || channels > 4) {
    return false;
  }
  const size_t count = size_t(tile.size.x) * size_t(tile.size.y);
  const size_t readChannels = std::max(channels, size_t(Pass::get_info(
      mapping.type, mapping.mode, mapping.includeAlbedo, mapping.isLightgroup).num_components));
  if (DenoiseDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_AOV_SOURCE authored=%s source=%s unoccluded=%s coverage=%s samples=%d\n",
                 binding.aovName.GetText(),
                 renderParam->GetAovPassName(binding.aovName.GetString()).c_str(),
                 mapping.unoccluded.empty() ? "-" : renderParam->GetAovPassName(
                     LpeUnoccludedPassName(binding.aovName.GetString())).c_str(),
                 mapping.lpeHoldout ? renderParam->GetAovPassName(kLpeHoldoutCoveragePass).c_str() : "-",
                 tile.get_num_samples());
    std::fflush(stderr);
  }
  std::vector<float> light(count * readChannels);
  if (!tile.get_pass_pixels(renderParam->GetAovPassName(binding.aovName.GetString()),
                            int(readChannels), light.data())) {
    return false;
  }
  std::vector<float> unoccluded;
  if (!mapping.unoccluded.empty()) {
    unoccluded.resize(light.size());
    if (!tile.get_pass_pixels(renderParam->GetAovPassName(LpeUnoccludedPassName(binding.aovName.GetString())),
                              int(readChannels), unoccluded.data())) {
      return false;
    }
  }
  std::vector<float> coverage;
  if (mapping.lpeHoldout && channels == 4) {
    coverage.resize(count * 3);
    if (!tile.get_pass_pixels(renderParam->GetAovPassName(kLpeHoldoutCoveragePass), 3, coverage.data())) {
      return false;
    }
  }
  hdcycles::TransformLpePixels(light.data(), unoccluded.empty() ? nullptr : unoccluded.data(),
                             coverage.empty() ? nullptr : coverage.data(), count, readChannels,
                             channels, mapping.lpeNegated, pixels);
  return true;
}

bool GetAovPixels(const HdCyclesSession *renderParam, const OutputDriver::Tile &tile,
                  const HdRenderPassAovBinding &aovBinding,
                  const size_t channels,
                  float *pixels)
{
  const TfToken &aovName = aovBinding.aovName;
  CyclesPassMapping lpeMapping;
  if (ResolveAovBindingPassMapping(aovBinding, lpeMapping) &&
      (lpeMapping.isLpe || lpeMapping.isLightgroup)) {
    return GetLpePixels(renderParam, tile, aovBinding, lpeMapping, channels, pixels);
  }
  if (aovName == kAlphaAov && channels == 1) {
    return GetAlphaPixels(renderParam, tile, aovName, pixels);
  }

  WriteDenoiseRequestDiagnostic(aovName, channels);
  // The named pass carries its own requested mode; a noisy beauty and its denoised
  // copy must not both read the unnamed Combined/DENOISED buffer.
  if (ResolveAovBindingPassMapping(aovBinding, lpeMapping) && lpeMapping.type != PASS_CRYPTOMATTE) {
    const bool read = GetLpePixels(renderParam, tile, aovBinding, lpeMapping, channels, pixels);
    if (read && aovName == HdAovTokens->color) {
      bool guidingAlbedo = false, guidingNormal = false;
      if (DenoiseDiagnosticsEnabled()) {
        if (const auto *pathTraceTile = dynamic_cast<const PathTraceTile *>(&tile)) {
          std::vector<float> guides(3 * size_t(tile.size.x) * size_t(tile.size.y));
          guidingAlbedo = pathTraceTile->get_pass_pixels(
              PASS_DENOISING_ALBEDO, PassMode::NOISY, 3, guides.data());
          guidingNormal = pathTraceTile->get_pass_pixels(
              PASS_DENOISING_NORMAL, PassMode::NOISY, 3, guides.data());
        }
      }
      WriteDenoiseSelectionDiagnostic("named_aov", guidingAlbedo, guidingNormal);
    }
    return read;
  }
  if (channels == 4 && GetCryptomattePixels(tile, aovName, pixels)) {
    return true;
  }
  if (tile.get_pass_pixels(renderParam->GetAovPassName(aovName.GetString()), static_cast<int>(channels), pixels)) {
    return true;
  }

  return false;
}

void WriteInspectionPixelRange(const TfToken &aovName,
                               const size_t valueCount,
                               const float *pixels)
{
  const char *path = std::getenv("HDCYCLES_IPR_DISPLAY_DIAG_FILE");
  if ((std::getenv("HDCYCLES_IPR_DISPLAY_DIAG") == nullptr && !path) ||
      valueCount == 0)
  {
    return;
  }
  const auto range = std::minmax_element(pixels, pixels + valueCount);
  char message[256];
  std::snprintf(message,
                sizeof(message),
                "HDCYCLES_IPR_DISPLAY_DIAG event=output_driver_selected_aov_range "
                "name=%s min=%g max=%g values=%zu\n",
                aovName.GetText(),
                *range.first,
                *range.second,
                valueCount);
  std::fputs(message, stderr);
  std::fflush(stderr);
  if (path && path[0] != '\0') {
    if (FILE *file = std::fopen(path, "a")) {
      std::fputs(message, file);
      std::fclose(file);
    }
  }
}

void PrepareViewportInspectionPixels(const TfToken &aovName,
                                     const size_t channels,
                                     const size_t pixelCount,
                                     float *pixels)
{
  if (aovName != HdAovTokens->normal || channels < 3) {
    return;
  }

  // Cycles normal passes retain signed [-1, 1] vectors for compositing. A
  // Scene Viewer display texture clamps negative components, so remap only the
  // selected viewport copy into [0, 1]. Raw EXR and non-display AOV buffers
  // remain untouched.
  for (size_t pixel = 0; pixel < pixelCount; ++pixel) {
    for (size_t channel = 0; channel < 3; ++channel) {
      const size_t index = pixel * channels + channel;
      pixels[index] = pixels[index] * 0.5f + 0.5f;
    }
  }
}

bool ShouldUseHgiBeautyOutput(const HdCyclesSession *renderParam,
                              const HdCyclesRenderBuffer *renderBuffer,
                              const TfToken &aovName)
{
  return aovName == HdAovTokens->color && renderParam != nullptr &&
         renderParam->IsDisplaySupported() && renderBuffer != nullptr &&
         renderBuffer->IsResourceUsed() && renderBuffer->HasResource();
}

}  // namespace

HdCyclesOutputDriver::HdCyclesOutputDriver(HdCyclesSession *renderParam)
    : _renderParam(renderParam)
{
}

bool HdCyclesOutputDriver::read_render_tile(const Tile &tile)
{
  const BakeSettings bake = _renderParam->GetBakeSettings();
  if (bake.object.empty()) return false;
  Scene *scene = _renderParam->session->scene.get();
  std::unique_lock sceneLock(scene->mutex, std::try_to_lock);
  if (!sceneLock.owns_lock()) {
    _renderParam->session->progress.set_error("Cycles bake scene is unavailable for snapshot");
    return false;
  }
  const uint64_t sceneVersion = _renderParam->GetSceneContentVersion();
  {
    std::vector<std::string> sources;
    std::istringstream input(bake.sources);
    for (std::string path; input >> path;) sources.push_back(path);
    std::shared_ptr<const BakeSources> previous;
    {
      const std::lock_guard<std::mutex> lock(_bakeMeshMutex);
      previous = _bakeMesh.sources;
    }
    BakeMesh snapshot = SnapshotBakeMesh(scene, bake, sources, unsigned(sceneVersion), previous);
    const std::lock_guard<std::mutex> lock(_bakeMeshMutex);
    _bakeMesh = std::move(snapshot);
    _bakeMeshSettings = bake;
    _bakeSceneVersion = sceneVersion;
  }
  const std::lock_guard<std::mutex> lock(_bakeMeshMutex);
  if (!(_bakeMeshSettings == bake) || _bakeSceneVersion != sceneVersion ||
      !_bakeMesh.valid() || !BakeMeshCurrent(_bakeMesh, scene)) {
    _renderParam->session->progress.set_error("Cycles bake target or UV snapshot is unavailable");
    return false;
  }
  sceneLock.unlock();
  if (!FillBakeTile(_bakeMesh, tile)) {
    _renderParam->session->progress.set_error("Cycles could not initialize bake input passes");
    return false;
  }
  return true;
}

void HdCyclesOutputDriver::write_render_tile(const Tile &tile)
{
  update_render_tile(tile);

  const DeepOutput deep = _renderParam->GetDeepOutput();
  if (deep.slots > 0) {
    const DeepRasterWindow window = _renderParam->GetDeepRasterWindow();
    // A partial tile must never replace a previously written part of the image.
    // Deep products disable automatic tiling and preserve the USD crop window.
    if (tile.offset.x != 0 || tile.offset.y != 0 ||
        tile.size.x != window.width || tile.size.y != window.height) {
      _renderParam->session->progress.set_error("Cycles deep output requires a complete final render buffer");
      return;
    }
    if (!WriteDeepOutput(tile, deep.slots, _renderParam->GetDeepSampleCountPass(),
                         _renderParam->GetDeepBeautyPass(),
                         _renderParam->session->scene->film->get_exposure(),
                         make_int2(window.x, window.y),
                         make_int2(window.full_width, window.full_height),
                         deep.colorOpacity, deep.sourceColorSpace, deep.outputColorSpace, deep.path,
                         window.pixel_aspect_ratio)) {
      _renderParam->session->progress.set_error("Cycles could not write the deep EXR render product");
      return;
    }
  }

  // Update convergence state of all render buffers
  for (const HdRenderPassAovBinding &aovBinding : _renderParam->GetAovBindings()) {
    if (auto *const renderBuffer = static_cast<HdCyclesRenderBuffer *>(aovBinding.renderBuffer)) {
      if (ShouldUseHgiBeautyOutput(_renderParam, renderBuffer, aovBinding.aovName)) {
        WriteIprDisplayEvent("output_driver_defer_hgi_beauty_convergence");
        continue;
      }
      renderBuffer->SetConverged(true);
    }
  }
}

bool HdCyclesOutputDriver::update_render_tile(const Tile &tile)
{
  std::vector<float> pixels;

  for (const HdRenderPassAovBinding &aovBinding : _renderParam->GetAovBindings()) {
    if (auto *const renderBuffer = static_cast<HdCyclesRenderBuffer *>(aovBinding.renderBuffer)) {
      bool hasViewportDisplay = false;
      bool isSelectedViewportAov = false;
      {
        const thread_scoped_lock lock = _renderParam->LockDisplayAovBinding();
        const HdRenderPassAovBinding &displayAovBinding =
            _renderParam->GetDisplayAovBindingLocked();
        hasViewportDisplay = displayAovBinding.renderBuffer != nullptr;
        isSelectedViewportAov = displayAovBinding.renderBuffer == renderBuffer;
      }
      const bool isViewportAuxiliary = aovBinding.aovName == HdAovTokens->depth ||
                                       aovBinding.aovName == HdAovTokens->primId ||
                                       aovBinding.aovName == HdAovTokens->elementId ||
                                       aovBinding.aovName == HdAovTokens->instanceId;
      if (hasViewportDisplay && !isSelectedViewportAov && !isViewportAuxiliary) {
        WriteIprDisplayEvent("output_driver_defer_unselected_viewport_aov");
        continue;
      }

      // Cycles already writes viewport beauty into the display driver's GL
      // interop buffer when a display driver is active. When no display driver
      // is installed (e.g. husk batch rendering), always write CPU pixels so
      // EXR output is non-black and converges cleanly.
      if (ShouldUseHgiBeautyOutput(_renderParam, renderBuffer, aovBinding.aovName)) {
        renderBuffer->ClearCpuPixelsForResource();
        WriteIprDisplayEvent("output_driver_skip_cpu_beauty_for_hgi");
        continue;
      }

      const HdFormat format = renderBuffer->GetFormat();
      if (format == HdFormatInvalid) {
        continue;  // Skip invalid AOV bindings
      }

      const size_t channels = HdGetComponentCount(format);
      pixels.resize(channels * tile.size.x * tile.size.y);

      // GPU readback can include kernel work and device synchronization. Do it
      // before Map() so Houdini readers never wait behind that work on the
      // render buffer's data mutex. Map only for the bounded CPU publication.
      if (!GetAovPixels(_renderParam, tile, aovBinding, channels, pixels.data())) {
        TF_RUNTIME_ERROR("Could not find pass for AOV '%s'", aovBinding.aovName.GetText());
        continue;
      }
      const BakeSettings bake = _renderParam->GetBakeSettings();
      CyclesPassMapping bakeMapping;
      if (!bake.object.empty() && ResolveAovBindingPassMapping(aovBinding, bakeMapping) &&
          bakeMapping.type == PASS_NORMAL) {
        const std::lock_guard<std::mutex> lock(_bakeMeshMutex);
        if (_bakeMeshSettings == bake && _bakeMesh.valid()) {
          ConvertBakeNormals(_bakeMesh, tile, pixels.data(), int(channels),
                             BakeNormalSpace(_renderParam->bakeNormalSpace.load()));
        }
      }
      if (hasViewportDisplay && isSelectedViewportAov) {
        PrepareViewportInspectionPixels(aovBinding.aovName,
                                        channels,
                                        size_t(tile.size.x) * size_t(tile.size.y),
                                        pixels.data());
        WriteInspectionPixelRange(aovBinding.aovName, pixels.size(), pixels.data());
      }

      const bool isId = aovBinding.aovName == HdAovTokens->primId ||
                        aovBinding.aovName == HdAovTokens->elementId ||
                        aovBinding.aovName == HdAovTokens->instanceId;
      if (!renderBuffer->Map()) {
        continue;
      }
      renderBuffer->WritePixels(pixels.data(),
                                GfVec2i(tile.offset.x, tile.offset.y),
                                GfVec2i(tile.size.x, tile.size.y),
                                channels,
                                isId);
      renderBuffer->Unmap();
    }
  }

  return true;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
