/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * Modified for Houdini Cycles: upstream 5.3 APIs and standalone host tests.
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "deep_output.h"
#include "deep_samples.h"
#include "integrator/path_trace_tile.h"

#include "util/log.h"
#include "util/path.h"
#include "util/time.h"

#include <OpenImageIO/deepdata.h>
#include <OpenImageIO/filesystem.h>
#include <OpenImageIO/imageio.h>

#ifdef WITH_OCIO
#  include <OpenColorIO/OpenColorIO.h>
#endif

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <vector>
#ifdef _WIN32
#  include <windows.h>
#endif

HDCYCLES_NAMESPACE_OPEN_SCOPE

const char *const kDeepPassPrefix = "Deep";
const char *const kDeepSampleCountPass = "DeepSampleCount";
const char *const kDeepBeautyPass = "DeepBeauty";

namespace {

#ifdef WITH_OCIO
namespace OCIO = OCIO_NAMESPACE;

/* The conversion husk applies to the beauty of an EXR at `path`: from scene linear (or `source`)
 * to `output`, else to the OCIO file rule's space of the path; none when only the Default rule
 * matches, as husk does. Null when it changes nothing or fails (logged). `space` is set to the
 * output space, empty on failure. */
OCIO::ConstCPUProcessorRcPtr ColorProcessor(const std::string &path,
                                            const std::string &source,
                                            const std::string &output,
                                            std::string &space)
{
  space.clear();
  try {
    const OCIO::ConstConfigRcPtr config = OCIO::GetCurrentConfig();
    const std::string from = source.empty() ? OCIO::ROLE_SCENE_LINEAR : source;
    const std::string to = !output.empty() ? output :
                           config->filepathOnlyMatchesDefaultRule(path.c_str()) ?
                                             from :
                                             config->getColorSpaceFromFilepath(path.c_str());
    const OCIO::ConstProcessorRcPtr processor = config->getProcessor(from.c_str(), to.c_str());
    OCIO::ConstCPUProcessorRcPtr cpu = processor->isNoOp() ? nullptr :
                                                             processor->getDefaultCPUProcessor();
    const OCIO::ConstColorSpaceRcPtr toSpace = config->getColorSpace(to.c_str());
    space = toSpace ? toSpace->getName() : to;
    return cpu;
  }
  catch (const OCIO::Exception &exception) {
    LOG_WARNING << "Deep output " << path << ": colors left in scene linear, "
                << exception.what();
  }
  return nullptr;
}
#endif

}  // namespace

bool WriteDeepOutput(const CCL_NS::OutputDriver::Tile &tile,
                     const int slots,
                     const std::string &sampleCountPass,
                     const std::string &beautyPass,
                     const float exposure,
                     const CCL_NS::int2 origin,
                     const CCL_NS::int2 displaySize,
                     const bool colorOpacity,
                     const std::string &sourceColorSpace,
                     const std::string &outputColorSpace,
                     const std::string &path,
                     const float pixelAspectRatio)
{
  if (slots < 1 || slots > 64 || path.empty() || tile.size.x <= 0 || tile.size.y <= 0 ||
      displaySize.x <= 0 || displaySize.y <= 0 ||
      !std::isfinite(pixelAspectRatio) || pixelAspectRatio <= 0.0f) {
    LOG_WARNING << "Invalid deep output configuration";
    return false;
  }
  const double startTime = CCL_NS::time_dt();
  const int width = tile.size.x;
  const int height = tile.size.y;
  const size_t numPixels = size_t(width) * height;

  /* Read native deep slots, never derive depth layers from the flat beauty. */
  std::vector<float> samples(numPixels);
  std::vector<std::vector<float>> passes(2 * size_t(slots), std::vector<float>(numPixels * 4));
  std::vector<float> beauty(numPixels * 4, 0.0f);
  if (!tile.get_pass_pixels(sampleCountPass, 1, samples.data())) {
    LOG_WARNING << "Deep output " << path << ": missing sample count pass";
    return false;
  }
  for (size_t i = 0; i < passes.size(); ++i) {
    char name[32];
    snprintf(name, sizeof(name), "%s%02d", kDeepPassPrefix, int(i));
    if (!tile.get_pass_pixels(name, 4, passes[i].data())) {
      LOG_WARNING << "Deep output " << path << ": missing deep pass " << name;
      return false;
    }
  }
  const bool beautyRead = !beautyPass.empty() &&
    tile.get_pass_pixels(beautyPass, 4, beauty.data());
  const double readTime = CCL_NS::time_dt() - startTime;

  /* Samples per pixel: the sample count pass holds the fraction of the tile's samples. */
  const float tileSamples = float(tile.get_num_samples());
  if (!(tileSamples > 0.0f)) {
    LOG_WARNING << "Deep output " << path << ": tile has no completed samples";
    return false;
  }
  for (float &count : samples) {
    count = std::round(count * tileSamples);
  }

  /* The beauty alpha is required for the shadow coverage that Cycles composites. */
  if (!beautyPass.empty() && !beautyRead) {
    LOG_WARNING << "Deep output " << path << ": missing beauty pass " << beautyPass;
    return false;
  }

  /* Cycles' rows go up, the file's down: the data window flipped in the display window. Karma's
   * channel order; id is the object's Cryptomatte id (its name's hash). */
  const int opacity = colorOpacity ? 3 : 0;
  OIIO::ImageSpec spec(width, height, 7 + opacity, OIIO::TypeDesc::FLOAT);
  spec.x = origin.x;
  spec.y = displaySize.y - (origin.y + height);
  spec.full_x = 0;
  spec.full_y = 0;
  spec.full_width = displaySize.x;
  spec.full_height = displaySize.y;
  spec.channelnames = {"R", "G", "B", "A"};
  if (colorOpacity) {
    spec.channelnames.insert(spec.channelnames.end(), {"RA", "GA", "BA"});
  }
  spec.channelnames.insert(spec.channelnames.end(), {"Z", "ZBack", "id"});
  spec.alpha_channel = 3;
  spec.z_channel = 4 + opacity;
  spec.deep = true;
  spec.attribute("compression", "zips");
  spec.attribute("PixelAspectRatio", pixelAspectRatio);

  /* The colors in the space husk writes the beauty in, tagged. A linear conversion of each
   * sample's share of the pixel keeps the flattened sum the converted beauty. */
  std::string colorSpace;
#ifdef WITH_OCIO
  const OCIO::ConstCPUProcessorRcPtr toFile = ColorProcessor(
      path, sourceColorSpace, outputColorSpace, colorSpace);
#endif
  if (!colorSpace.empty()) {
    spec.attribute("oiio:ColorSpace", colorSpace);
  }

  /* "Over" samples front to back: a pixel's slot holds the coverage c_k it takes of the pixel,
   * the sample alpha is c_k / (1 - sum of c_j in front), the color the same way, so the
   * flattened sum is the sum of the slots. */
  OIIO::DeepData deep;
  deep.init(spec);
  std::vector<std::vector<DeepSample>> pixelSamples(numPixels);
  std::vector<unsigned int> counts(numPixels, 0);
  std::vector<DeepSample> gathered;
  for (int y = 0; y < height; ++y) {
    for (int x = 0; x < width; ++x) {
      const size_t pixel = size_t(y) * width + x;
      const size_t filePixel = size_t(height - 1 - y) * width + x;
      if (samples[pixel] > 0.0f) {
        deep_samples_from_slots(passes, pixel, samples[pixel], beauty[pixel * 4 + 3], gathered);
        pixelSamples[filePixel] = gathered;
        counts[filePixel] = unsigned(gathered.size());
      }
    }
  }
  deep.set_all_samples(counts);
  for (size_t pixel = 0; pixel < numPixels; ++pixel) {
    float covered = 0.0f;
    int index = 0;
    for (const DeepSample &sample : pixelSamples[pixel]) {
      const float behind = std::max(1.0f - covered, 1e-6f);
      float rgb[3] = {
          sample.rgb[0] * exposure, sample.rgb[1] * exposure, sample.rgb[2] * exposure};
#ifdef WITH_OCIO
      if (toFile) {
        toFile->applyRGB(rgb);
      }
#endif
      for (int c = 0; c < 3; ++c) {
        deep.set_deep_value(pixel, c, index, rgb[c] / behind);
      }
      const float alpha = std::clamp(sample.coverage / behind, 0.0f, 1.0f);
      for (int c = 3; c < 4 + opacity; ++c) {
        deep.set_deep_value(pixel, c, index, alpha);
      }
      deep.set_deep_value(pixel, 4 + opacity, index, sample.z);
      deep.set_deep_value(pixel, 5 + opacity, index, sample.z_back);
      deep.set_deep_value(pixel, 6 + opacity, index, sample.id);
      covered += sample.coverage;
      ++index;
    }
  }

  /* Written next to the file, then moved over it: readers never see half a file. */
  path_create_directories(path);
  const std::string temporary = OIIO::Filesystem::unique_path(path + ".%%%%%%%%.tmp.exr");
  const std::unique_ptr<OIIO::ImageOutput> out = OIIO::ImageOutput::create(path);
  if (!out || !out->open(temporary, spec) || !out->write_deep_image(deep) || !out->close()) {
    LOG_WARNING << "Deep output " << path << ": "
                << (out ? out->geterror() : OIIO::geterror());
    std::error_code ec;
    std::filesystem::remove(temporary, ec);
    return false;
  }
  std::error_code ec;
#ifdef _WIN32
  // Windows filesystem::rename does not replace an existing destination.
  if (!MoveFileExW(std::filesystem::path(temporary).c_str(),
                   std::filesystem::path(path).c_str(),
                   MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
    ec = std::error_code(int(GetLastError()), std::system_category());
  }
#else
  std::filesystem::rename(temporary, path, ec);
#endif
  if (ec) {
    LOG_WARNING << "Deep output " << path << ": " << ec.message();
    std::filesystem::remove(temporary, ec);
    return false;
  }
  LOG_INFO << "Wrote deep output " << path << " (read " << readTime << " s, total "
           << CCL_NS::time_dt() - startTime << " s)";
  return true;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
