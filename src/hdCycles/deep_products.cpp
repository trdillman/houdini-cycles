/* SPDX-License-Identifier: Apache-2.0 */
#include "deep_products.h"
#include <pxr/imaging/hd/camera.h>
#include <pxr/imaging/hd/renderIndex.h>
#include <pxr/imaging/hd/tokens.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <iomanip>
#include <limits>
#include <locale>
#include <set>
#include <sstream>
#include <tuple>

namespace HdCycles {
using namespace PXR_NS;
namespace {
VtValue Setting(const VtDictionary &settings, const char *name)
{
  for (const auto &key : {std::string("cycles:") + name, std::string(name)}) {
    const auto found = settings.find(key);
    if (found != settings.end()) return found->second;
  }
  const std::string suffix = std::string(":") + name;
  for (const auto &setting : settings) {
    if (setting.first.size() >= suffix.size() &&
        setting.first.compare(setting.first.size() - suffix.size(), suffix.size(), suffix) == 0)
      return setting.second;
  }
  return VtValue();
}
std::string String(const VtValue &value)
{
  if (value.IsHolding<TfToken>()) return value.UncheckedGet<TfToken>().GetString();
  return VtValue::Cast<std::string>(value).GetWithDefault(std::string());
}
} // namespace

bool DeepOutputsEqual(const DeepOutput &a, const DeepOutput &b)
{
  return std::tie(a.path, a.cameraPath, a.resolution, a.dataWindow, a.slots, a.zTolerance,
                  a.zBias, a.worldDepth, a.excludeHoldouts, a.colorOpacity,
                  a.sourceColorSpace, a.outputColorSpace) ==
         std::tie(b.path, b.cameraPath, b.resolution, b.dataWindow, b.slots, b.zTolerance,
                  b.zBias, b.worldDepth, b.excludeHoldouts, b.colorOpacity,
                  b.sourceColorSpace, b.outputColorSpace);
}
bool operator==(const DeepRenderProduct &a, const DeepRenderProduct &b)
{
  return DeepOutputsEqual(a.output, b.output) &&
         std::tie(a.pixelAspectRatio, a.conformPolicy, a.disableMotionBlur, a.disableDepthOfField) ==
         std::tie(b.pixelAspectRatio, b.conformPolicy, b.disableMotionBlur, b.disableDepthOfField);
}

std::optional<CameraUtilConformWindowPolicy> DeepProductWindowPolicy(const TfToken &policy)
{
  if (policy == TfToken("expandAperture")) return CameraUtilFit;
  if (policy == TfToken("cropAperture")) return CameraUtilCrop;
  if (policy == TfToken("adjustApertureWidth")) return CameraUtilMatchVertically;
  if (policy == TfToken("adjustApertureHeight")) return CameraUtilMatchHorizontally;
  if (policy == TfToken("adjustPixelAspectRatio")) return CameraUtilDontConform;
  return std::nullopt;
}

bool ResolveDeepProducts(const HdRenderSettings::RenderProducts &products,
                         std::vector<DeepRenderProduct> &result, std::string &error)
{
  std::vector<DeepRenderProduct> pending;
  std::set<std::string> paths;
  error.clear();
  for (const auto &product : products) {
    const std::string type = product.type.GetString();
    const auto storage = product.namespacedSettings.find("driver:parameters:OpenEXR:storage");
    const bool deepStorage = storage != product.namespacedSettings.end() && String(storage->second) == "deep";
    if (type != "cycles:deep" && type != "karma:deep" && type != "deepRaster" &&
        type != "deep" && !deepStorage) continue;
    DeepRenderProduct resolved;
    auto &out = resolved.output;
    out.path = product.name.GetString();
    out.cameraPath = product.cameraPath.GetString();
    out.resolution = {product.resolution[0], product.resolution[1]};
    resolved.pixelAspectRatio = product.pixelAspectRatio;
    resolved.conformPolicy = product.aspectRatioConformPolicy;
    resolved.disableMotionBlur = product.disableMotionBlur;
    resolved.disableDepthOfField = product.disableDepthOfField;
    if (!product.dataWindowNDC.IsEmpty()) {
      out.dataWindow = {product.dataWindowNDC.GetMin()[0], product.dataWindowNDC.GetMin()[1],
                        product.dataWindowNDC.GetMax()[0], product.dataWindowNDC.GetMax()[1]};
    }
    const auto &settings = product.namespacedSettings;
    out.slots = VtValue::Cast<int>(Setting(settings, "deep_slots")).GetWithDefault(8);
    const VtValue tolerance = Setting(settings, "deep_z_tolerance");
    out.zTolerance = VtValue::Cast<float>(tolerance).GetWithDefault(1e-3f);
    if (tolerance.IsEmpty()) out.zBias = VtValue::Cast<float>(Setting(settings, "dcmzbias")).GetWithDefault(0.0f);
    out.worldDepth = VtValue::Cast<float>(Setting(settings, "deep_world_depth")).GetWithDefault(3.0f);
    out.excludeHoldouts = VtValue::Cast<bool>(Setting(settings, "deep_exclude_holdouts")).GetWithDefault(false);
    out.colorOpacity = VtValue::Cast<int>(Setting(settings, "dcmofsize")).GetWithDefault(1) == 3;
    out.sourceColorSpace = String(Setting(settings, "sourceColorSpace"));
    out.outputColorSpace = String(Setting(settings, "outputColorSpace"));
    const bool finiteWindow = std::all_of(out.dataWindow.begin(), out.dataWindow.end(),
                                         [](float x) { return std::isfinite(x); });
    if (out.path.empty() || !paths.insert(out.path).second) error = "Deep products require distinct nonempty output paths";
    else if (out.slots < 1 || out.slots > 64) error = "Deep product slots must be in 1..64";
    else if (!std::isfinite(out.zTolerance) || out.zTolerance <= 0 ||
             !std::isfinite(out.zBias) || out.zBias < 0 ||
             !std::isfinite(out.worldDepth) || out.worldDepth < 0)
      error = "Deep product depth settings must be finite with positive tolerance and nonnegative bias/range";
    else if (!std::isfinite(resolved.pixelAspectRatio) || resolved.pixelAspectRatio <= 0)
      error = "Deep product pixel aspect ratio must be finite and positive";
    else if (!finiteWindow || out.dataWindow[2] <= out.dataWindow[0] || out.dataWindow[3] <= out.dataWindow[1])
      error = "Deep product crop must be finite and nonempty";
    else if (out.resolution[0] < 0 || out.resolution[1] < 0 ||
             ((out.resolution[0] == 0) != (out.resolution[1] == 0)))
      error = "Deep product resolution must contain two positive dimensions or inherit both";
    else if (!resolved.conformPolicy.IsEmpty() && !DeepProductWindowPolicy(resolved.conformPolicy))
      error = "Deep product aspect ratio conform policy is unsupported";
    if (!error.empty()) return false;
    pending.push_back(std::move(resolved));
  }
  result = std::move(pending);
  return true;
}

bool MakeDeepProductFraming(const DeepRenderProduct &product, const CameraUtilFraming &fallback,
                            CameraUtilFraming &result, std::string &error)
{
  auto resolution = product.output.resolution;
  if (resolution[0] == 0 && resolution[1] == 0 && fallback.IsValid()) {
    resolution = {int(fallback.displayWindow.GetSize()[0]), int(fallback.displayWindow.GetSize()[1])};
  }
  if (resolution[0] <= 0 || resolution[1] <= 0) {
    error = "Deep product requires a positive resolution or valid active-pass framing";
    return false;
  }
  const auto &crop = product.output.dataWindow;
  const double minx = std::floor(double(crop[0]) * resolution[0]);
  const double miny = std::floor(double(crop[1]) * resolution[1]);
  const double maxx = std::ceil(double(crop[2]) * resolution[0]);
  const double maxy = std::ceil(double(crop[3]) * resolution[1]);
  const double limit = std::numeric_limits<int>::max() / 2;
  if (!std::isfinite(minx) || !std::isfinite(miny) || !std::isfinite(maxx) || !std::isfinite(maxy) ||
      minx < -limit || miny < -limit || maxx > limit || maxy > limit ||
      maxx <= minx || maxy <= miny || maxx - minx > limit || maxy - miny > limit) {
    error = "Deep product crop exceeds the supported integer raster range";
    return false;
  }
  /* Hydra framing is top-down, authored NDC and native Cycles buffers are bottom-up. */
  result = CameraUtilFraming(GfRange2f(GfVec2f(0), GfVec2f(resolution[0], resolution[1])),
      GfRect2i(GfVec2i(int(minx), resolution[1] - int(maxy)), int(maxx - minx), int(maxy - miny)),
      product.pixelAspectRatio);
  error.clear();
  return true;
}

HdRenderPassStateSharedPtr MakeDeepProductPassState(const DeepRenderProduct &product,
    HdRenderIndex *index, const HdRenderPassStateSharedPtr &fallback, std::string &error)
{
  auto result = std::make_shared<HdRenderPassState>();
  const HdCamera *camera = fallback->GetCamera();
  if (!product.output.cameraPath.empty()) {
    camera = dynamic_cast<const HdCamera *>(index->GetSprim(HdPrimTypeTokens->camera,
                                                           SdfPath(product.output.cameraPath)));
  }
  if (!camera) {
    error = "Deep product camera is not present in the Hydra render index: " + product.output.cameraPath;
    return {};
  }
  CameraUtilFraming framing;
  CameraUtilFraming fallbackFraming = fallback->GetFraming();
  if (!fallbackFraming.IsValid()) {
    const auto viewport = fallback->GetViewport();
    fallbackFraming = CameraUtilFraming(GfRect2i(GfVec2i(0), int(viewport[2]), int(viewport[3])));
  }
  if (!MakeDeepProductFraming(product, fallbackFraming, framing, error)) return {};
  result->SetCamera(camera);
  result->SetFraming(framing);
  result->SetOverrideWindowPolicy(DeepProductWindowPolicy(product.conformPolicy));
  /* Capture goes to the native deep writer; never overwrite another product's Hydra buffers. */
  result->SetAovBindings({});
  return result;
}

DeepRenderProduct DeepProductForExecution(const DeepRenderProduct &product,
    const SdfPath &camera, const CameraUtilFraming &framing)
{
  DeepRenderProduct result = product;
  result.output.cameraPath = camera.GetString();
  result.output.resolution = {int(framing.displayWindow.GetSize()[0]),
                              int(framing.displayWindow.GetSize()[1])};
  result.pixelAspectRatio = framing.pixelAspectRatio;
  return result;
}

std::string DeepProductCheckpointKey(const DeepRenderProduct &product)
{
  const auto &out = product.output;
  std::ostringstream text;
  text.imbue(std::locale::classic());
  text << std::setprecision(std::numeric_limits<float>::max_digits10)
       << out.path.size() << ':' << out.path << out.cameraPath.size() << ':' << out.cameraPath
       << '|' << out.resolution[0] << ',' << out.resolution[1];
  for (float value : out.dataWindow) text << ',' << value;
  text << '|' << out.slots << ',' << out.zTolerance << ',' << out.zBias << ',' << out.worldDepth
       << ',' << out.excludeHoldouts << ',' << out.colorOpacity << ',' << product.pixelAspectRatio
       << ',' << product.conformPolicy << ',' << product.disableMotionBlur << ',' << product.disableDepthOfField
       << '|' << out.sourceColorSpace.size() << ':' << out.sourceColorSpace
       << out.outputColorSpace.size() << ':' << out.outputColorSpace;
  uint64_t hash = 14695981039346656037ULL;
  for (unsigned char c : text.str()) hash = (hash ^ c) * 1099511628211ULL;
  std::ostringstream result;
  result << std::hex << std::setw(16) << std::setfill('0') << hash;
  return result.str();
}
} // namespace HdCycles
