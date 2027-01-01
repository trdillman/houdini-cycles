/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "light_materialx.h"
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
#include <fstream>
#include <iostream>
#include <stdexcept>

PXR_NAMESPACE_USING_DIRECTIVE
using namespace ccl;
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
    std::cout << "Actual Hydra metadata -> MaterialX compiler -> native ImageTexture colorspace: five contracts passed\n";
    return 0;
  }
  catch (const std::exception &error) { std::cerr << error.what() << '\n'; return 1; }
}
