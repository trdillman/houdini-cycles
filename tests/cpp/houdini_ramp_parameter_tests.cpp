/* SPDX-License-Identifier: Apache-2.0 */
#include "houdini_ramp_parameters.h"
#include "node_util.h"
#include "scene/shader_nodes.h"
#include "kernel/svm/ramp_util.h"

#include <pxr/base/js/json.h>
#include <pxr/usd/usd/stage.h>
#include <pxr/usd/usd/primRange.h>
#include <pxr/usd/usdShade/shader.h>

#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <sstream>

PXR_NAMESPACE_USING_DIRECTIVE
using namespace ccl;
using namespace HdCycles;

namespace {
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}

double Number(const JsValue &value)
{
  return value.IsReal() ? value.GetReal() : double(value.GetInt64());
}

hdcycles_ramps::Parameters Read(const UsdShadeShader &shader, const char *authored, const char *native)
{
  hdcycles_ramps::Parameters parameters;
  for (const char *suffix : {"", "_basis", "_keys", "_values"}) {
    VtValue value;
    Require(shader.GetInput(TfToken(std::string(authored) + suffix)).Get(&value),
            "Real SDK fixture omitted a ramp component");
    parameters.emplace(TfToken(std::string(native) + suffix), std::move(value));
  }
  return parameters;
}

void Reject(const NodeType &type, const hdcycles_ramps::Parameters &parameters)
{
  bool rejected = false;
  try { (void)hdcycles_ramps::Normalize(type, parameters); }
  catch (const std::invalid_argument &) { rejected = true; }
  Require(rejected, "Invalid ramp sidecars did not fail explicitly");
}
}

int main(int argc, char **argv)
{
  try {
    Require(argc == 2, "Expected real Hython-authored fixture directory");
    const std::filesystem::path root(argv[1]);
    std::ifstream input(root / "ramp_cases.json");
    std::stringstream buffer;
    buffer << input.rdbuf();
    const auto document = JsParseString(buffer.str()).GetJsObject();
    const auto &cases = document.at("cases").GetJsArray();
    Require(cases.size() == 9, "Houdini ramp fixture denominator changed");
    size_t compared = 0;
    VtVec3fArray mixed_colors;
    VtVec3fArray linear_colors;
    VtVec3fArray green_edit;
    for (const auto &record : cases) {
      const auto &object = record.GetJsObject();
      const std::string name = object.at("name").GetString();
      const auto &reference = object.at("reference").GetJsObject();
      const auto stage = UsdStage::Open((root / (name + ".usda")).string());
      Require(bool(stage), "Could not open actual HUSD-authored stage");
      UsdShadeShader shader;
      for (const auto &prim : stage->Traverse()) {
        if (prim.HasAttribute(TfToken("inputs:float_curve"))) {
          shader = UsdShadeShader(prim);
          break;
        }
      }
      Require(bool(shader), "Actual HUSD stage has no ramp shader");
      for (int kind = 0; kind < 5; ++kind) {
        unique_ptr<ShaderNode> node;
        const char *authored;
        const char *native;
        if (kind == 0) { node = make_unique<FloatCurveNode>(); authored = "float_curve"; native = "curve"; }
        else if (kind == 1) { node = make_unique<RGBCurvesNode>(); authored = "color_curve"; native = "curves"; }
        else if (kind == 2) { node = make_unique<VectorCurvesNode>(); authored = "vector_curve"; native = "curves"; }
        else if (kind == 3) { node = make_unique<RGBRampNode>(); authored = "color_curve"; native = "ramp"; }
        else { node = make_unique<RGBRampNode>(); authored = "float_curve"; native = "ramp_alpha"; }
        const auto parameters = Read(shader, authored, native);
        Require(parameters.at(TfToken(std::string(native) + "_basis")).IsHolding<VtTokenArray>(),
                "Mixed-basis authoring regressed to one scalar token");
        const auto normalized = hdcycles_ramps::Normalize(*node->type, parameters);
        Require(normalized.size() == 1, "Ramp sidecars leaked into native socket assignment");
        const auto *socket = node->type->find_input(ustring(native));
        std::string diagnostic;
        Require(TrySetNodeValue(node.get(), *socket, normalized.at(TfToken(native)), &diagnostic),
                diagnostic.c_str());
        const auto &expected = reference.at(authored).GetJsArray();
        Require(expected.size() == hdcycles_ramps::kSamples, "Incomplete hou.Ramp reference");
        if (kind == 0 || kind == 4) {
          const auto &array = node->get_float_array(*socket);
          Require(array.size() == hdcycles_ramps::kSamples, "Scalar ramp table has wrong size");
          for (size_t i = 0; i < array.size(); ++i) {
            const float lookup = float_ramp_lookup(array.data(), float(i) / 255.0f, true, true, int(array.size()));
            Require(std::abs(double(array[i]) - Number(expected[i])) < 3e-5 &&
                        std::abs(double(lookup) - Number(expected[i])) < 3e-5,
                    "Native float curve/alpha lookup differs from actual hou.Ramp");
            ++compared;
          }
        }
        else {
          const auto &array = node->get_float3_array(*socket);
          Require(array.size() == hdcycles_ramps::kSamples, "Three-channel table has wrong size");
          for (size_t i = 0; i < array.size(); ++i) {
            const float3 lookup = rgb_ramp_lookup(array.data(), float(i) / 255.0f, true, true, int(array.size()));
            const float components[] = {array[i].x, array[i].y, array[i].z};
            const float looked_up[] = {lookup.x, lookup.y, lookup.z};
            for (int channel = 0; channel < 3; ++channel) {
              const double target = Number(expected[i].GetJsArray()[channel]);
              Require(std::abs(double(components[channel]) - target) < 3e-5 &&
                          std::abs(double(looked_up[channel]) - target) < 3e-5,
                      "Native independent RGB/vector channel differs from actual hou.Ramp");
              ++compared;
            }
          }
          if (kind == 1 && name == "mixed") mixed_colors = normalized.at(TfToken(native)).Get<VtVec3fArray>();
          if (kind == 1 && name == "linear") linear_colors = normalized.at(TfToken(native)).Get<VtVec3fArray>();
          if (kind == 1 && name == "mixed_green_edit") green_edit = normalized.at(TfToken(native)).Get<VtVec3fArray>();
        }
        Require(hdcycles_ramps::Normalize(*node->type, normalized) == normalized,
                "Existing baked native arrays were changed");
        if (name == "linear") {
          auto legacy = parameters;
          legacy[TfToken(std::string(native) + "_basis")] = VtValue(TfToken("linear"));
          Require(hdcycles_ramps::Normalize(*node->type, legacy) == normalized,
                  "Legacy uniform-token ramp no longer matches native table");
          legacy[TfToken(std::string(native) + "_basis")] = VtValue(std::string("linear"));
          Require(hdcycles_ramps::Normalize(*node->type, legacy) == normalized,
                  "Legacy uniform-string ramp no longer matches native table");
          auto invalid = parameters;
          invalid.erase(TfToken(std::string(native) + "_values")); Reject(*node->type, invalid);
          invalid = parameters; invalid[TfToken(native)] = VtValue(4); Reject(*node->type, invalid);
          invalid = parameters; invalid[TfToken(native)] = normalized.at(TfToken(native)); Reject(*node->type, invalid);
          invalid = parameters; invalid[TfToken(std::string(native) + "_basis")] = VtValue(TfToken("unknown"));
          Reject(*node->type, invalid);
          invalid = parameters; invalid[TfToken(std::string(native) + "_basis")] = VtValue(VtTokenArray{TfToken("linear")});
          Reject(*node->type, invalid);
          invalid = parameters;
          invalid[TfToken(std::string(native) + "_keys")] = VtValue(VtFloatArray{0.5f, 0.2f, 0.9f});
          Reject(*node->type, invalid);
          invalid = parameters;
          invalid[TfToken(std::string(native) + "_keys")] = VtValue(VtFloatArray{0.f, std::numeric_limits<float>::quiet_NaN(), 1.f});
          Reject(*node->type, invalid);
          invalid = parameters;
          invalid[TfToken(std::string(native) + "_values")] = VtValue(VtFloatArray{0.f, 0.f, std::numeric_limits<float>::infinity()});
          Reject(*node->type, invalid);
        }
      }
    }
    Require(mixed_colors != linear_colors && mixed_colors[100] != linear_colors[100],
            "Per-knot basis edit did not causally change the native table");
    Require(green_edit.size() == mixed_colors.size() && green_edit[150][1] != mixed_colors[150][1],
            "Middle green-channel edit did not change the native lookup table");
    for (size_t i = 0; i < mixed_colors.size(); ++i) {
      Require(green_edit[i][0] == mixed_colors[i][0] && green_edit[i][2] == mixed_colors[i][2],
              "Middle green-channel edit changed an independent red/blue channel");
    }
    std::cout << "Real HUSD/Houdini ramp -> native float/RGB/vector/alpha tables and SVM lookups: "
              << compared << " component comparisons passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
