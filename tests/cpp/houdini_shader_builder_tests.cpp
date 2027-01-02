/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "houdini_shader_builder.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include <pxr/imaging/hd/materialConnectionSchema.h>
#include <pxr/imaging/hd/materialNodeParameterSchema.h>
#include <pxr/imaging/hd/materialNodeSchema.h>
#include <pxr/imaging/hd/retainedDataSource.h>
#include <pxr/usd/sdf/assetPath.h>
#include <cmath>
#include "util/hash.h"
#include <iostream>
#include <stdexcept>

PXR_NAMESPACE_USING_DIRECTIVE
using namespace ccl;

namespace {
void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}

HdMaterialNetworkSchema Network(const char *id,
    const std::vector<std::pair<TfToken, VtValue>> &values = {},
    const char *source = nullptr, const char *output = "out")
{
  std::vector<TfToken> names;
  std::vector<HdDataSourceBaseHandle> parameters;
  for (const auto &[name, value] : values) {
    names.push_back(name);
    parameters.push_back(HdMaterialNodeParameterSchema::Builder()
        .SetValue(HdRetainedSampledDataSource::New(value)).Build());
  }
  HdContainerDataSourceHandle typeInfo;
  if (source) typeInfo = HdRetainedContainerDataSource::New(TfToken("sourceAsset"),
      HdRetainedTypedSampledDataSource<SdfAssetPath>::New(SdfAssetPath(source)));
  const auto node = HdMaterialNodeSchema::Builder()
      .SetNodeIdentifier(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(id)))
      .SetParameters(HdRetainedContainerDataSource::New(names.size(), names.data(), parameters.data()))
      .SetNodeTypeInfo(typeInfo).Build();
  const auto terminal = HdMaterialConnectionSchema::Builder()
      .SetUpstreamNodePath(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken("root")))
      .SetUpstreamNodeOutputName(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(output))).Build();
  return HdMaterialNetworkSchema(HdMaterialNetworkSchema::Builder()
      .SetNodes(HdRetainedContainerDataSource::New(TfToken("root"), node))
      .SetTerminals(HdRetainedContainerDataSource::New(TfToken("surface"), terminal)).Build());
}

template<typename Node> Node *Find(ShaderGraph *graph)
{
  for (ShaderNode *node : graph->nodes) {
    if (node->type == Node::get_node_type()) return static_cast<Node *>(node);
  }
  throw std::runtime_error("Expected native closure missing from translated graph");
}
}

int main()
{
  try {
    auto hair = HdCycles::BuildHoudiniShaderGraph(SdfPath("/hair"), Network("kma_hair", {
        {TfToken("melanin"), VtValue(0.7f)}, {TfToken("roughness"), VtValue(0.4f)}}), nullptr);
    auto *hairNode = Find<PrincipledHairBsdfNode>(hair.get());
    Require(hairNode->get_model() == NODE_PRINCIPLED_HAIR_CHIANG, "Hair uses the Chiang closure");
    Require(std::abs(hairNode->get_melanin() - 0.7f) < 1e-5f, "Hair melanin is not retained");
    Require(hair->output()->input("Surface")->link != nullptr, "Hair terminal is disconnected");
    auto advancedHair = HdCycles::BuildHoudiniShaderGraph(SdfPath("/advancedHair"), Network("kma_hair", {
        {TfToken("roughness_advanced"), VtValue(1)}, {TfToken("roughness_ttscale"), VtValue(1.5f)},
        {TfToken("roughness_trtscale"), VtValue(0.7f)}, {TfToken("customHairID"), VtValue(1)},
        {TfToken("hairID"), VtValue(42.0f)}, {TfToken("randSeed"), VtValue(7)},
        {TfToken("tint"), VtValue(GfVec3f(0.2f, 0.5f, 1.4f))}}), nullptr);
    auto *advancedNode = Find<PrincipledHairBsdfNode>(advancedHair.get());
    Require(advancedNode->get_tt_roughness_scale() == 1.5f &&
            advancedNode->get_trt_roughness_scale() == 0.7f, "Advanced Hair lobe controls were dropped");
    Require(advancedNode->get_closure_weight().z == 1.4f &&
            advancedNode->get_closure_weight().x == 0.2f, "Colored Hair tint became a clamped gray weight");
    Require(advancedNode->input("Random")->link != nullptr &&
            Find<CombineXYZNode>(advancedHair.get())->get_z() == 7.0f,
            "Hair identity and seed do not feed native randomization");
    const auto identityHash = [](int id, int seed) {
      auto graph = HdCycles::BuildHoudiniShaderGraph(SdfPath("/identity"), Network("kma_hair", {
          {TfToken("customHairID"), VtValue(1)}, {TfToken("hairID"), VtValue(id)},
          {TfToken("randSeed"), VtValue(seed)}}), nullptr);
      auto *coordinates = Find<CombineXYZNode>(graph.get());
      auto *noise = Find<WhiteNoiseTextureNode>(graph.get());
      // This is the production WhiteNoise4D hash used by SVM.
      return hash_float4_to_float(make_float4(coordinates->get_x(), coordinates->get_y(),
                                             coordinates->get_z(), noise->get_w()));
    };
    Require(identityHash(16777216, 0) != identityHash(16777217, 0),
            "Adjacent large Hair IDs collapsed to the same native random value");
    Require(identityHash(-2147483647 - 1, 0) != identityHash(-2147483647, 0),
            "Adjacent negative Hair IDs collapsed to the same native random value");
    Require(identityHash(42, 16777216) != identityHash(42, 16777217),
            "Adjacent large Hair seeds collapsed to the same native random value");
    Require(identityHash(42, -2147483647 - 1) != identityHash(42, -2147483647),
            "Adjacent negative Hair seeds collapsed to the same native random value");
    auto principled = HdCycles::BuildHoudiniShaderGraph(SdfPath("/principled"), Network("", {
        {TfToken("metallic"), VtValue(0.6f)}, {TfToken("rough"), VtValue(0.2f)},
        {TfToken("transparency"), VtValue(0.35f)}, {TfToken("emitint"), VtValue(3.0f)}},
        "opdef:/Vop/principledshader::2.0?SurfaceVexCode"), nullptr);
    auto *bsdf = Find<PrincipledBsdfNode>(principled.get());
    Require(bsdf->get_metallic() == 0.6f && bsdf->get_roughness() == 0.2f,
            "VEX Principled source asset did not select the full builder");
    Require(bsdf->get_transmission_weight() == 0.35f && bsdf->get_emission_strength() == 3.0f,
            "VEX Principled transmission or emission was dropped");
    auto classic = HdCycles::BuildHoudiniShaderGraph(SdfPath("/classic"), Network("", {
        {TfToken("refr_enable"), VtValue(1)}, {TfToken("refr_model"), VtValue(std::string("ggx"))},
        {TfToken("refr_rough"), VtValue(0.65f)}},
        "opdef:/Vop/classicshader?SurfaceVexCode"), nullptr);
    Require(Find<PrincipledBsdfNode>(classic.get())->get_transmission_roughness() == 0.65f,
            "Classic independent refraction roughness was dropped");
    bool rejected = false;
    try {
      HdCycles::BuildHoudiniShaderGraph(SdfPath("/bad"), Network("kma_hair", {}, nullptr, "typo"), nullptr);
    }
    catch (const std::runtime_error &) { rejected = true; }
    Require(rejected, "Unknown authored Houdini terminal output was accepted");
    rejected = false;
    try {
      HdCycles::BuildHoudiniShaderGraph(SdfPath("/badType"), Network("kma_hair", {
          {TfToken("thicknessScale"), VtValue(std::string("invalid"))}}), nullptr);
    }
    catch (const std::runtime_error &) { rejected = true; }
    Require(rejected, "Invalid authored Hair controller silently used its default");
    std::cout << "Houdini Hair, VEX Principled and Classic native graph contracts passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
