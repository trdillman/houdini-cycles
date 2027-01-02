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
#include <algorithm>
#include <cmath>
#include <iostream>
#include <stdexcept>
#include <set>

PXR_NAMESPACE_USING_DIRECTIVE
using namespace ccl;
namespace {
using Params = std::vector<std::pair<TfToken, VtValue>>;
HdContainerDataSourceHandle Parameters(const Params &params)
{
  std::vector<TfToken> names;
  std::vector<HdDataSourceBaseHandle> values;
  for (const auto &[name, value] : params) {
    names.push_back(name);
    values.push_back(HdMaterialNodeParameterSchema::Builder().SetValue(HdRetainedSampledDataSource::New(value)).Build());
  }
  return HdRetainedContainerDataSource::New(names.size(), names.data(), values.data());
}
HdContainerDataSourceHandle Connection(const char *name)
{
  return HdMaterialConnectionSchema::Builder()
      .SetUpstreamNodePath(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(name)))
      .SetUpstreamNodeOutputName(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken("out"))).Build();
}
HdMaterialNetworkSchema Network(const char *asset, const Params &params, const char *parameter,
                                const VtValue &operand, bool connected, bool displacement = false,
                                const char *sourceId = nullptr)
{
  auto typeInfo = HdRetainedContainerDataSource::New(TfToken("sourceAsset"),
      HdRetainedTypedSampledDataSource<SdfAssetPath>::New(SdfAssetPath(asset)));
  HdContainerDataSourceHandle links;
  if (connected) {
    const HdDataSourceBaseHandle link[] = {Connection("operand")};
    links = HdRetainedContainerDataSource::New(TfToken(parameter), HdRetainedSmallVectorDataSource::New(1, link));
  }
  const auto root = HdMaterialNodeSchema::Builder().SetParameters(Parameters(params))
      .SetNodeTypeInfo(typeInfo).SetInputConnections(links).Build();
  const char *id = sourceId ? sourceId : operand.IsHolding<GfVec3f>() ? "ND_constant_color3" : "ND_constant_float";
  const auto source = HdMaterialNodeSchema::Builder()
      .SetNodeIdentifier(HdRetainedTypedSampledDataSource<TfToken>::New(TfToken(id)))
      .SetParameters(Parameters(sourceId && std::string(sourceId) == "ND_position_vector3" ? Params{} :
          Params{{TfToken("value"), operand}})).Build();
  return HdMaterialNetworkSchema(HdMaterialNetworkSchema::Builder()
      .SetNodes(HdRetainedContainerDataSource::New(TfToken("root"), root, TfToken("operand"), source))
      .SetTerminals(HdRetainedContainerDataSource::New(TfToken(displacement ? "displacement" : "surface"), Connection("root"))).Build());
}
struct NativeFold : ShaderGraph {
  static void Apply(ShaderGraph *graph) { const auto fold = &NativeFold::constant_fold; (graph->*fold)(nullptr); }
};
PrincipledBsdfNode *Closure(ShaderGraph *graph)
{
  for (auto *node : graph->nodes) if (node->type == PrincipledBsdfNode::get_node_type()) return static_cast<PrincipledBsdfNode *>(node);
  throw std::runtime_error("Actual native Principled closure missing");
}
bool Reaches(ShaderInput *input, const NodeType *type, const char *output)
{
  std::set<ShaderNode *> seen;
  const auto visit = [&](const auto &self, ShaderInput *in) -> bool {
    if (!in->link) return false;
    auto *node = in->link->parent;
    if (node->type == type && in->link->name() == output) return true;
    if (!seen.insert(node).second) return false;
    for (auto *upstream : node->inputs) if (self(self, upstream)) return true;
    return false;
  };
  return visit(visit, input);
}
void Reject(const char *asset, const char *parameter, const VtValue &operand,
            const char *sourceId, const char *diagnostic)
{
  try {
    HdCycles::BuildHoudiniShaderGraph(SdfPath("/material"),
        Network(asset, {}, parameter, operand, true, false, sourceId), nullptr);
  }
  catch (const std::runtime_error &error) {
    if (std::string(error.what()).find(diagnostic) != std::string::npos) return;
    throw;
  }
  throw std::runtime_error(std::string("Invalid connection was accepted: ") + parameter);
}
void Compare(const char *asset, const char *parameter, const VtValue &value, Params params)
{
  params.emplace_back(TfToken(parameter), value);
  auto authored = HdCycles::BuildHoudiniShaderGraph(SdfPath("/material"), Network(asset, params, parameter, value, false), nullptr);
  params.back().second = value.IsHolding<GfVec3f>() ? VtValue(GfVec3f(0.937f)) : VtValue(0.937f);
  auto connected = HdCycles::BuildHoudiniShaderGraph(SdfPath("/material"), Network(asset, params, parameter, value, true), nullptr);
  NativeFold::Apply(authored.get()); NativeFold::Apply(connected.get());
  auto *a = Closure(authored.get()), *b = Closure(connected.get());
  for (const auto *input : a->inputs) {
    const auto *other = b->input(input->name().c_str());
    if (input->link || other->link) {
      if (input->name() == "Normal" || input->name() == "Coat Normal" || input->name() == "Tangent") continue;
      throw std::runtime_error(std::string(parameter) + " left unevaluated native input " + input->name().string());
    }
    float difference = 0.0f;
    if (input->type() == SocketType::FLOAT) difference = std::abs(a->get_float(input->socket_type) - b->get_float(other->socket_type));
    else if (input->type() == SocketType::COLOR || input->type() == SocketType::VECTOR || input->type() == SocketType::NORMAL)
      difference = len(a->get_float3(input->socket_type) - b->get_float3(other->socket_type));
    if (difference > 2e-4f) throw std::runtime_error(std::string(parameter) + " changed mapped native " + input->name().string() + " by " + std::to_string(difference));
  }
  if (!connected->output()->input("Surface")->link) throw std::runtime_error("Connected expression lost native terminal reachability");
}
}
int main()
{
  try {
    const char *principled = "opdef:/Vop/principledshader::2.0?SurfaceVexCode";
    const char *classic = "opdef:/Vop/classicshader?SurfaceVexCode";
    Params p = {{TfToken("basecolor_usePointColor"), VtValue(0)}, {TfToken("opacpointalpha"), VtValue(0)}};
    for (const char *name : {"albedomult", "rough", "metallic", "sss", "transparency", "reflect", "reflecttint", "anisodir", "coat", "coatrough", "dispersion", "sssdist", "sssphase", "sheen", "sheentint", "emitint", "opac"})
      Compare(principled, name, VtValue(0.27f), p);
    Compare(principled, "ior", VtValue(1.7f), p);
    Compare(principled, "aniso", VtValue(-0.37f), p);
    for (const char *name : {"basecolor", "ssscolor", "emitcolor", "opaccolor"})
      Compare(principled, name, VtValue(GfVec3f(0.13f, 0.41f, 0.72f)), p);
    Params c = {{TfToken("diff_colorUsePointColor"), VtValue(0)}, {TfToken("usePointAlpha"), VtValue(0)},
        {TfToken("sss_enable"), VtValue(1)}, {TfToken("refr_enable"), VtValue(1)}, {TfToken("emit_enable"), VtValue(1)}};
    for (const char *name : {"diff_int", "diff_min", "diff_rough", "refr_int", "refr_min", "refr_rough", "sss_int", "sss_dist", "sss_phase", "sss_albedoint", "spec_int", "spec_min", "spec_rough", "spec_anisodir", "spec_metallic", "emit_int", "opac_int"})
      Compare(classic, name, VtValue(0.27f), c);
    Compare(classic, "ior_in", VtValue(1.7f), c); Compare(classic, "ior_out", VtValue(1.2f), c);
    Compare(classic, "spec_aniso", VtValue(-0.37f), c);
    for (const char *name : {"diff_color", "refr_colorBaseColor", "sss_color", "sss_diffColor", "spec_color", "emission_color", "opacity_color"})
      Compare(classic, name, VtValue(GfVec3f(0.13f, 0.41f, 0.72f)), c);
    Params d = {{TfToken("dispInput_enable"), VtValue(1)}};
    auto displacement = HdCycles::BuildHoudiniShaderGraph(SdfPath("/material"), Network(
        "opdef:/Vop/principledshader::2.0?DisplacementVexCode", d, "disp", VtValue(0.27f), true, true), nullptr);
    NativeFold::Apply(displacement.get());
    bool observed = false;
    for (auto *node : displacement->nodes) if (node->type == DisplacementNode::get_node_type() &&
        std::abs(static_cast<DisplacementNode *>(node)->get_height() - 0.27f) < 1e-6f) observed = true;
    if (!observed || !displacement->output()->input("Displacement")->link) throw std::runtime_error("Connected displacement did not reach native displacement height/terminal");
    auto vectorDisplacement = HdCycles::BuildHoudiniShaderGraph(SdfPath("/material"), Network(
        "opdef:/Vop/principledshader::2.0?DisplacementVexCode", d, "vdisp",
        VtValue(GfVec3f(0.1f, 0.2f, 0.3f)), true, true), nullptr);
    NativeFold::Apply(vectorDisplacement.get());
    observed = false;
    for (auto *node : vectorDisplacement->nodes) if (node->type == VectorDisplacementNode::get_node_type()) {
      const float3 v = static_cast<VectorDisplacementNode *>(node)->get_vector();
      observed |= len(v - make_float3(-0.1f, 0.3f, 0.2f)) < 1e-6f;
    }
    if (!observed || !vectorDisplacement->output()->input("Displacement")->link)
      throw std::runtime_error("Connected vector displacement lost tangent-space component conversion");
    auto varying = HdCycles::BuildHoudiniShaderGraph(SdfPath("/material"), Network(
        principled, p, "basecolor", VtValue(GfVec3f(0.0f)), true, false, "ND_position_vector3"), nullptr);
    // MaterialX position defaults to object space, supplied by the actual
    // texture-coordinate Object output rather than world Geometry.Position.
    if (!Reaches(Closure(varying.get())->input("Base Color"), TextureCoordinateNode::get_node_type(), "Object"))
      throw std::runtime_error("Varying connected source no longer reaches the native closure");
    auto low = HdCycles::BuildHoudiniShaderGraph(SdfPath("/material"), Network(
        principled, p, "rough", VtValue(0.15f), true), nullptr);
    auto high = HdCycles::BuildHoudiniShaderGraph(SdfPath("/material"), Network(
        principled, p, "rough", VtValue(0.65f), true), nullptr);
    NativeFold::Apply(low.get()); NativeFold::Apply(high.get());
    if (std::abs(Closure(low.get())->get_roughness() - 0.15f) > 1e-6f ||
        std::abs(Closure(high.get())->get_roughness() - 0.65f) > 1e-6f)
      throw std::runtime_error("Upstream operand ablation did not change the actual native roughness");
    for (const char *asset : {principled, classic}) {
      auto normal = HdCycles::BuildHoudiniShaderGraph(SdfPath("/material"), Network(
          asset, p, "baseN", VtValue(GfVec3f(0.3f, 0.0f, 1.0f)), true), nullptr);
      NativeFold::Apply(normal.get());
      auto *closure = Closure(normal.get());
      if (closure->input("Normal")->link ||
          len(closure->get_normal() - normalize(make_float3(0.3f, 0.0f, 1.0f))) > 1e-6f)
        throw std::runtime_error("Connected shading normal was not normalized and retained");
    }
    Params texture = p;
    texture.emplace_back(TfToken("basecolor_useTexture"), VtValue(1));
    texture.emplace_back(TfToken("basecolor_texture"), VtValue(std::string("native-contract.exr")));
    auto uv = HdCycles::BuildHoudiniShaderGraph(SdfPath("/material"), Network(
        principled, texture, "uv", VtValue(GfVec3f(0.2f, 0.7f, 0.0f)), true), nullptr);
    NativeFold::Apply(uv.get());
    observed = false;
    for (auto *node : uv->nodes) if (node->type == ImageTextureNode::get_node_type()) {
      auto *image = static_cast<ImageTextureNode *>(node);
      observed |= !image->input("Vector")->link &&
          len(image->get_vector() - make_float3(0.2f, 0.7f, 0.0f)) < 1e-6f;
    }
    if (!observed) throw std::runtime_error("Connected UV did not feed the actual texture lookup");
    Reject(principled, "basecolor_usePointColor", VtValue(1.0f), nullptr, "unsupported");
    Reject(principled, "rough", VtValue(std::string("invalid")), "ND_constant_string", "string output");
    std::cout << "50 connected VEX mappings, scalar/vector displacement, varying reachability, operand ablation and rejection contracts passed\n";
    return 0;
  }
  catch (const std::exception &error) { std::cerr << error.what() << '\n'; return 1; }
}
