/* SPDX-License-Identifier: Apache-2.0 */
#include "deep_products.h"
#include <cmath>
#include <iostream>
#include <limits>
#include <stdexcept>

namespace {
using namespace HdCycles;
using namespace PXR_NS;
void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}
HdRenderSettings::RenderProduct Product(const char *name, const char *camera, int width, int height)
{
  HdRenderSettings::RenderProduct result{};
  result.type = TfToken("cycles:deep");
  result.name = TfToken(name);
  result.cameraPath = SdfPath(camera);
  result.resolution = GfVec2i(width, height);
  result.pixelAspectRatio = 1;
  result.aspectRatioConformPolicy = TfToken("expandAperture");
  result.dataWindowNDC = GfRange2f(GfVec2f(0), GfVec2f(1));
  result.disableMotionBlur = false;
  result.disableDepthOfField = false;
  return result;
}
void DistinctProductsAndAtomicValidation()
{
  auto front = Product("front.exr", "/Front", 80, 40);
  auto side = Product("side.exr", "/Side", 96, 64);
  side.dataWindowNDC = GfRange2f(GfVec2f(0.25f, 0.125f), GfVec2f(0.75f, 0.625f));
  side.pixelAspectRatio = 2;
  side.disableMotionBlur = true;
  side.disableDepthOfField = true;
  side.namespacedSettings["cycles:deep_slots"] = VtValue(12);
  std::vector<DeepRenderProduct> result;
  std::string error;
  Require(ResolveDeepProducts({front, side}, result, error) && result.size() == 2,
          "distinct-camera deep products are rejected or collapsed");
  Require(result[0].output.cameraPath == "/Front" && result[1].output.cameraPath == "/Side" &&
              result[1].output.resolution[0] == 96 && result[1].output.slots == 12 &&
              result[1].pixelAspectRatio == 2 && result[1].disableMotionBlur && result[1].disableDepthOfField,
          "resolved product loses a camera, raster, capture, or lens override");
  const auto good = result;
  side.name = front.name;
  Require(!ResolveDeepProducts({front, side}, result, error) && result == good,
          "invalid duplicate paths partially replace the validated product set");
  side.name = TfToken("side.exr");
  side.namespacedSettings["cycles:deep_slots"] = VtValue(0);
  Require(!ResolveDeepProducts({side}, result, error), "invalid native capture capacity is silently clamped");
  side.namespacedSettings["cycles:deep_slots"] = VtValue(8);
  side.pixelAspectRatio = std::numeric_limits<float>::quiet_NaN();
  Require(!ResolveDeepProducts({side}, result, error), "nonfinite product pixel aspect enters camera setup");
}
void ExactRasterAndOverscan()
{
  DeepRenderProduct product;
  product.output.resolution = {80, 40};
  product.output.dataWindow = {0.25f, 0.125f, 0.75f, 0.625f};
  product.pixelAspectRatio = 2;
  CameraUtilFraming framing;
  std::string error;
  Require(MakeDeepProductFraming(product, {}, framing, error), "valid product crop has no framing");
  Require(framing.dataWindow.GetMin() == GfVec2i(20, 15) &&
              framing.dataWindow.GetWidth() == 40 && framing.dataWindow.GetHeight() == 20 &&
              framing.displayWindow.GetSize() == GfVec2f(80, 40) && framing.pixelAspectRatio == 2,
          "bottom-up authored crop does not map to the exact top-down Hydra raster");
  product.output.dataWindow = {-0.25f, -0.5f, 1.25f, 1.5f};
  Require(MakeDeepProductFraming(product, {}, framing, error) &&
              framing.dataWindow.GetMin() == GfVec2i(-20, -20) &&
              framing.dataWindow.GetWidth() == 120 && framing.dataWindow.GetHeight() == 80,
          "product overscan is clamped to the display window");
  product.output.resolution = {0, 0};
  product.output.dataWindow = {0, 0, 1, 1};
  Require(MakeDeepProductFraming(product, framing, framing, error) &&
              framing.displayWindow.GetSize() == GfVec2f(80, 40),
          "inherited product resolution uses the crop dimensions instead of the film");
}
void IndependentCheckpointIdentityAndPolicies()
{
  DeepRenderProduct first;
  first.output.path = "first.exr";
  first.output.cameraPath = "/Camera";
  first.output.resolution = {80, 40};
  const auto original = DeepProductCheckpointKey(first);
  Require(original == DeepProductCheckpointKey(first), "product checkpoint key is unstable");
  auto other = first;
  other.output.cameraPath = "/OtherCamera";
  Require(original != DeepProductCheckpointKey(other), "different cameras reuse accumulation checkpoints");
  other = first;
  other.pixelAspectRatio = 2;
  Require(original != DeepProductCheckpointKey(other), "different pixel aspects reuse accumulation checkpoints");
  other = first;
  other.disableMotionBlur = true;
  Require(original != DeepProductCheckpointKey(other), "different motion settings reuse accumulation checkpoints");
  DeepRenderProduct inherited;
  inherited.output.path = "inherited.exr";
  const CameraUtilFraming small(GfRect2i(GfVec2i(0), 80, 40));
  const CameraUtilFraming large(GfRect2i(GfVec2i(0), 96, 64));
  const auto actual = DeepProductForExecution(inherited, SdfPath("/Camera"), small);
  Require(actual.output.cameraPath == "/Camera" && actual.output.resolution[0] == 80,
          "inherited product execution identity omits resolved values");
  Require(DeepProductCheckpointKey(actual) != DeepProductCheckpointKey(
              DeepProductForExecution(inherited, SdfPath("/OtherCamera"), small)) &&
          DeepProductCheckpointKey(actual) != DeepProductCheckpointKey(
              DeepProductForExecution(inherited, SdfPath("/Camera"), large)),
          "inherited camera or raster changes reuse batch/checkpoint identity");
  Require(DeepProductWindowPolicy(TfToken("adjustApertureWidth")) == CameraUtilMatchVertically &&
              DeepProductWindowPolicy(TfToken("adjustApertureHeight")) == CameraUtilMatchHorizontally &&
              DeepProductWindowPolicy(TfToken("adjustPixelAspectRatio")) == CameraUtilDontConform,
          "render product conform policies change the wrong aperture dimension");
}
} // namespace
int main()
{
  try {
    DistinctProductsAndAtomicValidation();
    ExactRasterAndOverscan();
    IndependentCheckpointIdentityAndPolicies();
    std::cout << "3 native Hydra deep product groups passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
