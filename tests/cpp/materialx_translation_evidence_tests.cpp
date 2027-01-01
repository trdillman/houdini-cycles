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
    const auto constants = [](float value) {
      return Network({{"surface", Surface("multiply")},
          {"multiply", SourceNode("ND_multiply_color3", {}, {{TfToken("in1"), "a/value"}, {TfToken("in2"), "b/value"}})},
          {"a/value", SourceNode("ND_constant_color3", {{TfToken("value"), VtValue(GfVec3f(value))}})},
          {"b/value", SourceNode("ND_constant_color3", {{TfToken("value"), VtValue(GfVec3f(0.5f))}})},
          {"disconnected", SourceNode("ND_missing_unreachable")}});
    };
    HdCycles::MaterialXTranslationEvidence trace;
    auto graph = HdCycles::BuildMaterialXShaderGraph(SdfPath("/World/Material"), constants(0.2f), nullptr, &trace);
    Require(bool(graph), "Native graph not built");
    const auto *a = Find(trace, "/World/Material/a/value");
    const auto *b = Find(trace, "/World/Material/b/value");
    Require(a && b && a->identifier == "ND_constant_color3" && b->identifier == "ND_constant_color3",
            "Duplicate-leaf source identity was lost");
    Require(!Find(trace, "/World/Material/disconnected"), "Unvisited authored node was attested");
    Require(a->representation == "constant" && !a->native_reachable,
            "Folded constant incorrectly claimed native node execution");
    Require(Edge(trace, "/World/Material/a/value", "/World/Material/multiply", "in1") &&
            Edge(trace, "/World/Material/b/value", "/World/Material/multiply", "in2") &&
            Edge(trace, "/World/Material/multiply", "/World/Material/surface", "base_color"),
            "Actually consumed source connections were not attested");
    Require(trace.terminals.size() == 1 && trace.terminals[0].node == "/World/Material/surface",
            "Actual terminal connection was not attested");
    auto changed = HdCycles::BuildMaterialXShaderGraph(SdfPath("/World/Material"), constants(0.8f), nullptr);
    // Execute the production constant-fold pass on this arithmetic-only graph.
    // These node folders do not require a Scene or a render device.
    NativeFoldAccess::Fold(graph.get());
    NativeFoldAccess::Fold(changed.get());
    Require(BaseColor(changed.get()) > BaseColor(graph.get()) + 0.1f,
            "Folded source operand does not change actual native closure parameters");
    auto repeated = Network({{"surface", Surface("multiply")},
        {"multiply", SourceNode("ND_multiply_color3", {}, {{TfToken("in1"), "shared"}, {TfToken("in2"), "shared"}})},
        {"shared", SourceNode("ND_constant_color3", {{TfToken("value"), VtValue(GfVec3f(0.4f))}})}});
    HdCycles::BuildMaterialXShaderGraph(SdfPath("/World/Material"), repeated, nullptr, &trace);
    Require(Edge(trace, "/World/Material/shared", "/World/Material/multiply", "in1") &&
            Edge(trace, "/World/Material/shared", "/World/Material/multiply", "in2"),
            "Cached evaluation lost one consumed input edge");
    auto native = Network({{"surface", Surface("converted")},
        {"converted", SourceNode("ND_convert_vector3_color3", {}, {{TfToken("in"), "position"}})},
        {"position", SourceNode("ND_position_vector3")}});
    HdCycles::BuildMaterialXShaderGraph(SdfPath("/World/Material"), native, nullptr, &trace);
    const auto *position = Find(trace, "/World/Material/position");
    Require(position && position->representation == "native" && position->native_reachable &&
            position->native_type != "none", "Generated native output is not reachable from terminal links");
    if (!NodeType::find(ustring("mx_noise"))) {
      bool rejected = false;
      try {
        HdCycles::BuildMaterialXShaderGraph(SdfPath("/World/Material"), Network({
            {"surface", Surface("noise")}, {"noise", SourceNode("ND_noise3d_color3")}}), nullptr);
      }
      catch (const std::runtime_error &error) {
        rejected = std::string(error.what()).find("required native Cycles shader node is unavailable: mx_noise") != std::string::npos;
      }
      Require(rejected, "Missing native implementation must reject clearly instead of crashing or substituting");
    }
    auto custom = Network({{"surface", Surface("custom")},
        {"custom", SourceNode("ND_hdcycles_trace_test_color3", {}, {{TfToken("in"), "operand"}})},
        {"operand", SourceNode("ND_constant_color3", {{TfToken("value"), VtValue(GfVec3f(0.6f))}})}});
    auto expanded = HdCycles::BuildMaterialXShaderGraph(SdfPath("/World/Material"), custom, nullptr, &trace);
    Require(Find(trace, "/World/Material/custom") &&
            Find(trace, "/World/Material/custom")->identifier == "ND_hdcycles_trace_test_color3" &&
            Edge(trace, "/World/Material/operand", "/World/Material/custom", "in") &&
            Edge(trace, "/World/Material/custom", "/World/Material/surface", "base_color"),
            "Expanded library interface lost authored source visits or consumed edges");
    Require(!Find(trace, "/World/Material/times_half"), "Library expansion was falsely marked authored USD");
    NativeFoldAccess::Fold(expanded.get());
    Require(std::abs(BaseColor(expanded.get()) - 0.3f) < 1e-5f,
            "Actual expanded native graph does not retain source operand after production folding");
    std::cout << "MaterialX evaluation identity, consumed edges, terminal reachability and native value ablation passed\n";
    return 0;
  }
  catch (const std::exception &error) { std::cerr << error.what() << '\n'; return 1; }
}
