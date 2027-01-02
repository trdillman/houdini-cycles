/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "light_materialx.h"
#include "light_color_space.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "util/colorspace.h"
#include <pxr/imaging/hd/dataSourceMaterialNetworkInterface.h>
#include <pxr/imaging/hd/materialConnectionSchema.h>
#include <pxr/imaging/hd/materialNodeParameterSchema.h>
#include <pxr/imaging/hd/materialNodeSchema.h>
#include <pxr/imaging/hd/retainedDataSource.h>
#include <pxr/usd/sdf/assetPath.h>
#include <filesystem>
#include <OpenColorIO/OpenColorIO.h>
#include <fstream>
#include <iostream>
#include <stdexcept>

PXR_NAMESPACE_USING_DIRECTIVE
using namespace ccl;
namespace OCIO = OCIO_NAMESPACE;
namespace {
HdContainerDataSourceHandle Connection(const char *node)
{
  return HdMaterialConnectionSchema::Builder()
      .SetUpstreamNodePath(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(node)))
      .SetUpstreamNodeOutputName(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken("out"))).Build();
}
HdMaterialNetworkSchema Network(const std::string &file, const char *space, bool color)
{
  const auto parameter = HdMaterialNodeParameterSchema::Builder()
      .SetValue(HdRetainedTypedSampledDataSource<SdfAssetPath>::New(SdfAssetPath("relative.ppm", file)))
      .SetTypeName(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken("asset")))
      .SetColorSpace(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(space))).Build();
  const auto image = HdMaterialNodeSchema::Builder()
      .SetNodeIdentifier(HdRetainedTypedSampledDataSource<TfToken>::New(
          TfToken(color ? "ND_image_color3" : "ND_image_vector3")))
      .SetParameters(HdRetainedContainerDataSource::New(TfToken("file"), parameter)).Build();
  const HdDataSourceBaseHandle conversionLinks[] = {Connection("image")};
  const auto conversion = HdMaterialNodeSchema::Builder()
      .SetNodeIdentifier(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken("ND_convert_vector3_color3")))
      .SetInputConnections(HdRetainedContainerDataSource::New(TfToken("in"),
          HdRetainedSmallVectorDataSource::New(1, conversionLinks))).Build();
  const HdDataSourceBaseHandle links[] = {Connection(color ? "image" : "convert")};
  const auto surface = HdMaterialNodeSchema::Builder()
      .SetNodeIdentifier(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken("ND_standard_surface_surfaceshader")))
      .SetInputConnections(HdRetainedContainerDataSource::New(
          TfToken("base_color"), HdRetainedSmallVectorDataSource::New(1, links))).Build();
  const TfToken names[] = {TfToken("surface"), TfToken("image"), TfToken("convert")};
  const HdDataSourceBaseHandle values[] = {surface, image, conversion};
  return HdMaterialNetworkSchema(HdMaterialNetworkSchema::Builder()
      .SetNodes(HdRetainedContainerDataSource::New(color ? 2 : 3, names, values))
      .SetTerminals(HdRetainedContainerDataSource::New(TfToken("surface"), Connection("surface"))).Build());
}
void Check(const std::string &file, const char *space, const ustring expected, bool color = true)
{
  const auto network = Network(file, space, color);
  HdDataSourceMaterialNetworkInterface observed(SdfPath("/material"), network.GetContainer(), nullptr);
  const auto data = observed.GetNodeParameterData(TfToken("image"), TfToken("file"));
  if (data.colorSpace != TfToken(space) || !data.value.IsHolding<SdfAssetPath>())
    throw std::runtime_error("Actual Hydra parameter data lost colorspace or asset identity");
  auto graph = HdCycles::BuildMaterialXShaderGraph(SdfPath("/material"), network, nullptr);
  int images = 0;
  if (graph) for (auto *node : graph->nodes) if (node->type == ImageTextureNode::get_node_type()) {
    auto *image = static_cast<ImageTextureNode *>(node);
    ++images;
    if (image->get_colorspace() != expected || image->get_filename().string() != file)
      throw std::runtime_error(std::string("Native image colorspace/asset mismatch for ") + space +
          ": got " + image->get_colorspace().string());
  }
  if (images != 1) throw std::runtime_error("Actual compiler did not create exactly one native image lookup");
}
struct NativeFold : ShaderGraph {
  static void Apply(ShaderGraph *graph) { const auto fold = &NativeFold::constant_fold; (graph->*fold)(nullptr); }
};
void Literal(const char *space, const char *type = "color3", float alpha = 0.37f,
             bool working = false, bool preprocess = true, bool libraryDefault = false,
             bool p3 = false)
{
  auto config = OCIO::Config::Create();
  config->setMajorVersion(2);
  auto linear = OCIO::ColorSpace::Create(OCIO::REFERENCE_SPACE_SCENE);
  linear->setName("linear"); linear->addAlias("lin_rec709");
  config->addColorSpace(linear);
  config->setRole(OCIO::ROLE_SCENE_LINEAR, "linear");
  config->setRole(OCIO::ROLE_DEFAULT, "linear");
  auto gamma = OCIO::ColorSpace::Create(OCIO::REFERENCE_SPACE_SCENE);
  gamma->setName("g22_rec709");
  auto transform = OCIO::ExponentTransform::Create();
  const double exponent[] = {2.2, 2.2, 2.2, 1.0};
  transform->setValue(exponent);
  gamma->setTransform(transform, OCIO::COLORSPACE_DIR_TO_REFERENCE);
  config->addColorSpace(gamma);
  auto custom = OCIO::ColorSpace::Create(OCIO::REFERENCE_SPACE_SCENE);
  custom->setName("artist_custom");
  auto matrix = OCIO::MatrixTransform::Create();
  const double customMatrix[] = {1.1, 0.1, 0.0, 0.0, 0.0, 0.8, 0.05, 0.0,
                                 0.0, 0.0, 1.2, 0.0, 0.0, 0.0, 0.0, 1.0};
  matrix->setMatrix(customMatrix);
  custom->setTransform(matrix, OCIO::COLORSPACE_DIR_TO_REFERENCE);
  config->addColorSpace(custom);
  if (p3) {
    auto configuredP3 = custom->createEditableCopy();
    configuredP3->setName("srgb_displayp3");
    config->addColorSpace(configuredP3);
  }
  if (working) {
    auto target = OCIO::ColorSpace::Create(OCIO::REFERENCE_SPACE_SCENE);
    target->setName("artist_working");
    auto transform = OCIO::MatrixTransform::Create();
    const double targetMatrix[] = {0.8, 0.0, 0.04, 0.0, 0.0, 1.1, 0.0, 0.0,
                                   0.0, 0.0, 0.9, 0.0, 0.0, 0.0, 0.0, 1.0};
    transform->setMatrix(targetMatrix);
    target->setTransform(transform, OCIO::COLORSPACE_DIR_TO_REFERENCE);
    config->addColorSpace(target);
    config->setRole(OCIO::ROLE_SCENE_LINEAR, "artist_working");
  }
  OCIO::SetCurrentConfig(config);
  const bool four = std::string(type).back() == '4';
  const bool color = std::string(type).find("color") == 0;
  float expected[] = {0.2f, 0.5f, 0.8f};
  if (color && std::string(space) != "raw" && std::string(space) != "") {
    const char *source = std::string(space) == "gamma22" ? "g22_rec709" : space;
    if (config->getColorSpace(source))
      config->getProcessor(source, OCIO::ROLE_SCENE_LINEAR)->getDefaultCPUProcessor()->applyRGB(expected);
  }
  const VtValue operand = four ? VtValue(GfVec4f(0.2f, 0.5f, 0.8f, alpha)) :
                                 VtValue(GfVec3f(0.2f, 0.5f, 0.8f));
  const char *usdType = color ? four ? "color4f" : "color3f" : four ? "float4" : "float3";
  const auto value = HdMaterialNodeParameterSchema::Builder()
      .SetValue(HdRetainedSampledDataSource::New(operand))
      .SetTypeName(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(usdType)))
      .SetColorSpace(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(space))).Build();
  const auto source = HdMaterialNodeSchema::Builder()
      .SetNodeIdentifier(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(
          std::string(libraryDefault ? "ND_hdcycles_literal_" : "ND_constant_") + type + (libraryDefault ? "_default" : ""))))
      .SetParameters(libraryDefault ? nullptr : HdRetainedContainerDataSource::New(TfToken("value"), value)).Build();
  std::vector<TfToken> nodeNames{TfToken("constant")};
  std::vector<HdDataSourceBaseHandle> nodes{source};
  const auto append = [&](const char *name, const std::string &id, const char *input,
                          const char *upstream, HdContainerDataSourceHandle params = nullptr) {
    const HdDataSourceBaseHandle links[] = {Connection(upstream)};
    nodeNames.emplace_back(name);
    nodes.push_back(HdMaterialNodeSchema::Builder()
        .SetNodeIdentifier(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(id)))
        .SetParameters(params).SetInputConnections(HdRetainedContainerDataSource::New(TfToken(input),
            HdRetainedSmallVectorDataSource::New(1, links))).Build());
  };
  if (std::string(type) != "color3") append("rgb", std::string("ND_convert_") + type + "_color3", "in", "constant");
  const HdDataSourceBaseHandle links[] = {Connection(std::string(type) == "color3" ? "constant" : "rgb")};
  std::vector<TfToken> inputNames{TfToken("base_color")};
  std::vector<HdDataSourceBaseHandle> inputs{HdRetainedSmallVectorDataSource::New(1, links)};
  if (four) {
    const auto index = HdMaterialNodeParameterSchema::Builder()
        .SetValue(HdRetainedSampledDataSource::New(VtValue(3))).Build();
    append("alpha", std::string("ND_extract_") + type, "in", "constant",
           HdRetainedContainerDataSource::New(TfToken("index"), index));
    append("opacity", "ND_convert_float_color3", "in", "alpha");
    inputNames.emplace_back("opacity");
    const HdDataSourceBaseHandle links[] = {Connection("opacity")};
    inputs.push_back(HdRetainedSmallVectorDataSource::New(1, links));
  }
  const auto surface = HdMaterialNodeSchema::Builder()
      .SetNodeIdentifier(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken("ND_standard_surface_surfaceshader")))
      .SetInputConnections(HdRetainedContainerDataSource::New(inputNames.size(), inputNames.data(), inputs.data())).Build();
  nodeNames.emplace_back("surface"); nodes.push_back(surface);
  auto network = HdMaterialNetworkSchema(HdMaterialNetworkSchema::Builder()
      .SetNodes(HdRetainedContainerDataSource::New(nodeNames.size(), nodeNames.data(), nodes.data()))
      .SetTerminals(HdRetainedContainerDataSource::New(TfToken("surface"), Connection("surface"))).Build());
  auto graph = HdCycles::BuildMaterialXShaderGraph(SdfPath("/material"),
      preprocess ? HdCycles::SceneLinearColors(network, SdfPath("/material")) : network, nullptr);
  NativeFold::Apply(graph.get());
  for (auto *node : graph->nodes) if (node->type == PrincipledBsdfNode::get_node_type()) {
    const auto *closure = static_cast<PrincipledBsdfNode *>(node);
    const float3 actual = closure->get_base_color();
    if (len(actual - make_float3(expected[0], expected[1], expected[2])) > 2e-5f)
      throw std::runtime_error("Literal colorspace did not use the actual OCIO working context");
    if (four && std::abs(closure->get_alpha() - alpha) > 1e-6f)
      throw std::runtime_error("Actual extract index3 did not preserve the fourth component/alpha");
    return;
  }
  throw std::runtime_error("Literal native closure missing");
}
}
int main(int argc, char **argv)
{
  try {
    if (argc != 2) throw std::runtime_error("Expected an owned temporary image path");
    const auto path = std::filesystem::absolute(argv[1]);
    { std::ofstream file(path); file << "P3\n1 1\n255\n128 64 32\n"; }
    if (!std::filesystem::is_regular_file(path)) throw std::runtime_error("Cannot create native probe image");
    Check(path.generic_string(), "raw", u_colorspace_data);
    Check(path.generic_string(), "srgb_texture", u_colorspace_srgb);
    Check(path.generic_string(), "lin_rec709", u_colorspace_rec709);
    Check(path.generic_string(), "", u_colorspace_auto);
    Check(path.generic_string(), "srgb_texture", u_colorspace_data, false);
    Literal("gamma22"); Literal("lin_rec709"); Literal("raw"); Literal("");
    Literal("artist_custom"); Literal("artist_custom", "color3", 0.37f, true, false);
    Literal("gamma22", "color3", 0.37f, true);
    Literal("gamma22", "color4", 0.37f); Literal("gamma22", "color4", 0.71f);
    Literal("gamma22", "vector3");
    Literal("gamma22", "vector4", 0.29f); Literal("gamma22", "vector4", 0.81f);
    Literal("gamma22", "color3", 0.37f, false, true, true);
    Literal("gamma22", "color4", 0.37f, false, true, true);
    Literal("srgb_displayp3", "color3", 0.37f, true, false, false, true);
    bool rejected = false;
    try { Literal("missing_artist_profile"); }
    catch (const std::runtime_error &error) {
      rejected = std::string(error.what()).find("unknown color space") != std::string::npos;
    }
    if (!rejected) throw std::runtime_error("Unknown explicit literal colorspace was accepted");
    rejected = false;
    try { Literal("srgb_displayp3", "color3", 0.37f, false, false); }
    catch (const std::runtime_error &error) {
      rejected = std::string(error.what()).find("unknown color space srgb_displayp3") != std::string::npos;
    }
    if (!rejected) throw std::runtime_error("Missing explicit P3 transform was replaced by sRGB primaries");
    std::cout << "Five native image colorspace and seventeen OCIO literal/default/context/alpha/data contracts passed\n";
    return 0;
  }
  catch (const std::exception &error) { std::cerr << error.what() << '\n'; return 1; }
}
