/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "light_materialx.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include <pxr/imaging/hd/materialConnectionSchema.h>
#include <pxr/imaging/hd/materialNodeParameterSchema.h>
#include <pxr/imaging/hd/materialNodeSchema.h>
#include <pxr/imaging/hd/retainedDataSource.h>
#include <algorithm>
#include <iostream>
#include <stdexcept>

PXR_NAMESPACE_USING_DIRECTIVE
using namespace ccl;
namespace {
void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}
HdContainerDataSourceHandle Connection(const char *node, const char *output = "out")
{
  return HdMaterialConnectionSchema::Builder()
      .SetUpstreamNodePath(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(node)))
      .SetUpstreamNodeOutputName(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(output))).Build();
}
HdContainerDataSourceHandle SourceNode(const char *id,
    const std::vector<std::pair<TfToken, VtValue>> &parameters = {},
    const std::vector<std::pair<TfToken, const char *>> &connections = {})
{
  std::vector<TfToken> names;
  std::vector<HdDataSourceBaseHandle> values;
  for (const auto &[name, value] : parameters) {
    names.push_back(name);
    values.push_back(HdMaterialNodeParameterSchema::Builder()
        .SetValue(HdRetainedSampledDataSource::New(value)).Build());
  }
  auto parameterData = HdRetainedContainerDataSource::New(names.size(), names.data(), values.data());
  names.clear(); values.clear();
  for (const auto &[name, source] : connections) {
    names.push_back(name);
    const auto connection = Connection(source);
    const HdDataSourceBaseHandle handles[] = {connection};
    values.push_back(HdRetainedSmallVectorDataSource::New(1, handles));
  }
  return HdMaterialNodeSchema::Builder()
      .SetNodeIdentifier(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(id)))
      .SetParameters(parameterData)
      .SetInputConnections(HdRetainedContainerDataSource::New(names.size(), names.data(), values.data())).Build();
}
HdMaterialNetworkSchema Network(const std::vector<std::pair<const char *, HdContainerDataSourceHandle>> &nodes)
{
  std::vector<TfToken> names;
  std::vector<HdDataSourceBaseHandle> values;
  for (const auto &[name, node] : nodes) { names.emplace_back(name); values.push_back(node); }
  return HdMaterialNetworkSchema(HdMaterialNetworkSchema::Builder()
      .SetNodes(HdRetainedContainerDataSource::New(names.size(), names.data(), values.data()))
      .SetTerminals(HdRetainedContainerDataSource::New(TfToken("surface"), Connection("surface"))).Build());
}
HdContainerDataSourceHandle Surface(const char *source)
{
  return SourceNode("ND_standard_surface_surfaceshader", {{TfToken("base"), VtValue(1.0f)},
      {TfToken("specular"), VtValue(0.0f)}}, {{TfToken("base_color"), source}});
}
const HdCycles::MaterialXNodeEvidence *Find(const HdCycles::MaterialXTranslationEvidence &trace, const char *path)
{
  const auto found = std::find_if(trace.nodes.begin(), trace.nodes.end(),
      [&](const auto &node) { return node.node == path; });
  return found == trace.nodes.end() ? nullptr : &*found;
}
bool Edge(const HdCycles::MaterialXTranslationEvidence &trace, const char *from, const char *to, const char *input)
{
  return std::any_of(trace.edges.begin(), trace.edges.end(), [&](const auto &edge) {
    return edge.from == from && edge.to == to && edge.input == input && edge.output == "out";
  });
}
struct NativeFoldAccess : ShaderGraph {
  static void Fold(ShaderGraph *graph)
  {
    const auto fold = &NativeFoldAccess::constant_fold;
    (graph->*fold)(nullptr);
  }
};
float BaseColor(ShaderGraph *graph)
{
  for (auto *node : graph->nodes) if (node->type == PrincipledBsdfNode::get_node_type())
    return static_cast<PrincipledBsdfNode *>(node)->get_base_color().x;
  throw std::runtime_error("Translated native surface missing");
}
}

int main()
{
  try {
    const auto build = [](const char *id, const char *literal = nullptr, bool token = true,
                          bool connected = false, HdCycles::MaterialXTranslationEvidence *trace = nullptr) {
      std::vector<std::pair<TfToken, VtValue>> parameters;
      if (literal) parameters.emplace_back(TfToken("in"), token ? VtValue(TfToken(literal)) : VtValue(std::string(literal)));
      auto nodes = std::vector<std::pair<const char *, HdContainerDataSourceHandle>>{
          {"surface", Surface("converted")},
          {"converted", SourceNode("ND_convert_float_color3", {}, {{TfToken("in"), "extract"}})},
          {"extract", SourceNode(id, connected ? std::vector<std::pair<TfToken, VtValue>>{} : parameters,
              connected ? std::vector<std::pair<TfToken, const char *>>{{TfToken("in"), "aggregate"}} :
                          std::vector<std::pair<TfToken, const char *>>{})}};
      if (connected) nodes.emplace_back("aggregate", SourceNode("ND_trace_struct_passthrough", parameters));
      return HdCycles::BuildMaterialXShaderGraph(SdfPath("/World/Material"), Network(nodes), nullptr, trace);
    };
    const auto evaluate = [&](const char *id, const char *literal = nullptr, bool token = true, bool connected = false) {
      auto graph = build(id, literal, token, connected);
      Require(bool(graph), "Structured source did not produce a native graph");
      NativeFoldAccess::Fold(graph.get());
      return BaseColor(graph.get());
    };
    const auto nearly_equal = [](float actual, float expected) { return std::abs(actual - expected) < 1e-6f; };
    Require(nearly_equal(evaluate("ND_extract_s_texcoord", "{0.01;0.5}"), 0.01f),
            "Official typed token struct literal was replaced or misread");
    Require(nearly_equal(evaluate("ND_extract_s_texcoord", "{2.5e-1;0.5}", false), 0.25f),
            "Typed string/exponent struct leaf was not parsed by MaterialX");
    Require(nearly_equal(evaluate("ND_extract_s_texcoord"), 0.1f), "Original NodeDef struct default was lost");
    Require(nearly_equal(evaluate("ND_extract_first_s_texcoordGroup", "{{0.1;0.2};{0.3;0.4};{0.5;0.6}}"), 0.1f),
            "Original nested member expression did not select st_0.ss");
    Require(nearly_equal(evaluate("ND_extract_first_s_texcoordGroup", "{{0.7;0.2};{0.3;0.4};{0.5;0.6}}"), 0.7f),
            "Selected original struct operand does not affect the folded native closure");
    Require(nearly_equal(evaluate("ND_extract_first_s_texcoordGroup", "{{0.1;0.9};{0.8;0.7};{0.6;0.5}}"), 0.1f),
            "Unselected struct members incorrectly change selected scalar");
    Require(nearly_equal(evaluate("ND_trace_struct_last_tt", "{{0.1;0.2};{0.3;0.4};{0.5;0.8}}"), 0.8f),
            "Member resolution is hardcoded to the official first member");
    Require(nearly_equal(evaluate("ND_trace_struct_defaults"), 0.1f), "Declared nested member defaults were not honored");
    HdCycles::MaterialXTranslationEvidence trace;
    auto connected = build("ND_extract_first_s_texcoordGroup", "{{0.4;0.2};{0.3;0.4};{0.5;0.6}}", true, true, &trace);
    NativeFoldAccess::Fold(connected.get());
    Require(nearly_equal(BaseColor(connected.get()), 0.4f) &&
            Edge(trace, "/World/Material/aggregate", "/World/Material/extract", "in"),
            "Connected structured value lost typed members or dependency evidence");
    const auto rejected = [&](const char *id, const char *literal, const char *expected) {
      try { build(id, literal); }
      catch (const std::runtime_error &error) {
        if ((!expected && std::string(error.what()).find("MaterialX ") == 0) ||
            (expected && std::string(error.what()).find(expected) != std::string::npos)) return;
        throw;
      }
      throw std::runtime_error("Invalid structured source silently accepted");
    };
    rejected("ND_extract_s_texcoord", "{0.1}", nullptr);
    rejected("ND_extract_s_texcoord", "{0.1;not_a_number}", nullptr);
    rejected("ND_extract_first_s_texcoordGroup", "{{0.1;0.2};{0.3;0.4};{0.5;0.6}", nullptr);
    rejected("ND_trace_struct_missing", nullptr, "missing structured member");
    rejected("ND_trace_struct_arithmetic", nullptr, "unsupported inline structured member expression");
    std::cout << "MaterialX official nested struct literals, member expressions, typed connections and native operand ablations passed\n";
    return 0;
  }
  catch (const std::exception &error) { std::cerr << error.what() << '\n'; return 1; }
}
