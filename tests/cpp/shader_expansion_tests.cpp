/* SPDX-FileCopyrightText: 2026 Blender Foundation
 * SPDX-License-Identifier: Apache-2.0 */
#include "kernel/device/cpu/compat.h"
#include "kernel/device/cpu/globals.h"
#include "kernel/svm/math_util.h"
#include "scene/shader_nodes.h"
#include "outline.h"
#include "dome_texture.h"
#include "parallax_occlusion.h"

#include <cmath>
#include <iostream>
#include <stdexcept>
#include <unordered_map>

namespace {
using namespace ccl;
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}

/* Evaluate the generated arithmetic with the exact Cycles SVM math functions. Geometry is
 * fixed to a planar unit tangent frame and a 3:4 oblique viewing direction. This checks POM's
 * actual expanded graph, including cloned height dependencies and linear refinement. */
class PlanarEvaluation {
 public:
  float3 Input(ShaderInput *input)
  {
    if (input->link) return Output(input->link);
    return SocketType::is_float3(input->type()) ? input->parent->get_float3(input->socket_type) :
                                                make_float3(input->parent->get_float(input->socket_type));
  }

  float3 Output(ShaderOutput *output)
  {
    const auto found = cache_.find(output);
    if (found != cache_.end()) return found->second;
    const ShaderNode *node = output->parent;
    float3 result = zero_float3();
    const auto input = [&](const char *name) { return Input(output->parent->input(name)); };
    if (node->special_type == SHADER_SPECIAL_TYPE_AUTOCONVERT) {
      result = Input(output->parent->inputs[0]);
    }
    else if (node->type == ColorNode::get_node_type()) {
      result = static_cast<const ColorNode *>(node)->get_value();
    }
    else if (node->type == MathNode::get_node_type()) {
      result = make_float3(svm_math(static_cast<const MathNode *>(node)->get_math_type(),
                                  input("Value1").x, input("Value2").x, input("Value3").x));
    }
    else if (node->type == VectorMathNode::get_node_type()) {
      float value = 0;
      svm_vector_math(&value, &result, static_cast<const VectorMathNode *>(node)->get_math_type(),
                      input("Vector1"), input("Vector2"), input("Vector3"), input("Scale").x);
      if (output->name() == "Value") result = make_float3(value);
    }
    else if (node->type == CombineXYZNode::get_node_type()) {
      result = make_float3(input("X").x, input("Y").x, input("Z").x);
    }
    else if (node->type == SeparateXYZNode::get_node_type()) {
      const float3 v = input("Vector");
      result = make_float3(output->name() == "X" ? v.x : output->name() == "Y" ? v.y : v.z);
    }
    else if (node->type == GeometryNode::get_node_type()) {
      result = output->name() == "Incoming" ? make_float3(0.6f, 0, 0.8f) : make_float3(0, 0, 1);
    }
    else if (node->type == NormalMapNode::get_node_type()) {
      result = normalize(input("Color") * 2 - one_float3());
    }
    else if (node->type == TextureCoordinateNode::get_node_type() || node->type == UVMapNode::get_node_type()) {
      result = make_float3(0.7f, 0.6f, 0);
    }
    else {
      throw std::runtime_error("unexpected native node in expanded planar POM graph");
    }
    cache_[output] = result;
    return result;
  }
 private:
  std::unordered_map<ShaderOutput *, float3> cache_;
};

float Parallax(float height, float depth, int steps, bool gradient)
{
  ShaderGraph graph;
  auto *pom = graph.create_node<ParallaxOcclusionNode>();
  auto *sink = graph.create_node<VectorMathNode>();
  pom->set_height(height);
  pom->set_depth(depth);
  pom->set_steps(steps);
  if (gradient) {
    auto *uv = graph.create_node<UVMapNode>();
    auto *separate = graph.create_node<SeparateXYZNode>();
    graph.connect(uv->output("UV"), separate->input("Vector"));
    graph.connect(uv->output("UV"), pom->input("Vector"));
    graph.connect(separate->output("X"), pom->input("Height"));
  }
  graph.connect(pom->output("Vector"), sink->input("Vector1"));
  expand_parallax_occlusion(&graph);
  Require(pom->output("Vector")->links.empty(), "POM output was not expanded");
  PlanarEvaluation evaluation;
  const float3 result = evaluation.Input(sink->input("Vector1"));
  Require(std::abs(result.y - 0.6f) < 1e-6f, "POM shifts an orthogonal UV coordinate");
  return result.x;
}

void ParallaxDepthAndHeight()
{
  Require(std::abs(Parallax(1, 0.1f, 16, false) - 0.7f) < 1e-6f, "surface height shifts UV");
  Require(std::abs(Parallax(0, 0.1f, 16, false) - 0.625f) < 1e-6f, "bottom height misses full depth");
  Require(std::abs(Parallax(0.25f, 0.1f, 16, false) - 0.64375f) < 1e-6f, "height does not change parallax");
  Require(std::abs(Parallax(0, 0, 16, false) - 0.7f) < 1e-6f, "zero depth is not identity");
  for (const int steps : {1, 4, 16, 64}) {
    const float expected = 0.7f - 0.075f * (0.3f / 0.925f);
    Require(std::abs(Parallax(0, 0.1f, steps, true) - expected) < 2e-6f,
            "cloned UV-dependent height graph or linear refinement is incorrect");
  }
}

int OutlineRays(int samples, int stencils)
{
  ShaderGraph graph;
  auto *outline = graph.create_node<OutlineNode>();
  auto *sink = graph.create_node<MathNode>();
  outline->set_samples(samples);
  outline->set_stencils(stencils);
  outline->set_secondary(false);
  graph.connect(outline->output("Line"), sink->input("Value1"));
  Require(expand_outline(&graph, true), "SVM outline expansion failed");
  Require(outline->output("Line")->links.empty(), "outline output was not expanded");
  int rays = 0;
  for (const auto *node : graph.nodes) rays += node->type == RaycastNode::get_node_type();
  return rays;
}

void OutlineUsesNativeRays()
{
  Require(OutlineRays(1, 1) == 1, "one sample does not produce one stencil ray");
  Require(OutlineRays(3, 2) == 9, "outline samples/stencils do not change native ray count");
  ShaderGraph graph;
  auto *outline = graph.create_node<OutlineNode>();
  auto *sink = graph.create_node<MathNode>();
  graph.connect(outline->output("Contour"), sink->input("Value1"));
  Require(!expand_outline(&graph, false), "unsupported ray tracing silently produces a proxy");
  Require(sink->input("Value1")->link == outline->output("Contour"),
          "unsupported expansion mutated the authored graph");
}
void DomeMaterialUsesItsOwnRadiance()
{
  ShaderGraph authored;
  auto *dome_input = authored.create_node<DomeTextureNode>();
  auto *world = authored.create_node<BackgroundNode>();
  authored.connect(dome_input->output("Color"), world->input("Color"));
  authored.connect(world->output("Background"), authored.output()->input("Surface"));
  auto first = clone_shader_graph(authored);
  auto second = clone_shader_graph(authored);
  ShaderGraph dome;
  auto *native = dome.create_node<BackgroundNode>();
  native->set_color(make_float3(0.2f, 0.4f, 0.8f));
  native->set_strength(3);
  dome.connect(native->output("Background"), dome.output()->input("Surface"));
  expand_dome_texture(first.get(), dome);
  auto *first_world = first->output()->input("Surface")->link->parent;
  PlanarEvaluation evaluation;
  Require(len(evaluation.Input(first_world->input("Color")) - make_float3(0.6f, 1.2f, 2.4f)) < 1e-6f,
          "Dome Texture does not read the native dome color times intensity");
  Require(world->input("Color")->link == dome_input->output("Color"),
          "per-dome expansion mutates a shared authored material");
  Require(second->output()->input("Surface")->link->parent->input("Color")->link->parent->type ==
              DomeTextureNode::get_node_type(), "expanding one dome modifies another dome's graph");

  auto *environment = dome.create_node<EnvironmentTextureNode>();
  environment->set_filename(ustring("authored_environment.exr"));
  dome.connect(environment->output("Color"), native->input("Color"));
  expand_dome_texture(second.get(), dome);
  int environments = 0;
  for (const auto *node : second->nodes) {
    if (node->type == EnvironmentTextureNode::get_node_type()) {
      ++environments;
      Require(static_cast<const EnvironmentTextureNode *>(node)->get_filename() ==
                  ustring("authored_environment.exr"), "Dome Texture loses the actual texture file");
    }
  }
  Require(environments == 1, "Dome Texture does not clone its native environment lookup");
  Require(environment->output("Color")->links.size() == 1,
          "world expansion rewires the native dome source graph");
}
void PrincipledAndOpenPbrClosureBudgets()
{
  ShaderGraph principled;
  auto *glass = principled.create_node<PrincipledBsdfNode>();
  principled.connect(glass->output("BSDF"), principled.output()->input("Surface"));
  Require(principled.get_num_closures() == 12,
          "default Principled reads an unrelated OpenPBR haze field or changes its native budget");
  glass->set_transmission_roughness(0.6f);
  Require(principled.get_num_closures() == 14,
          "split Principled glass does not reserve its extra closure and Fresnel storage");
  glass->set_transmission_roughness(-1.0f);
  auto *roughness = principled.create_node<ValueNode>();
  principled.connect(roughness->output("Value"), glass->input("Transmission Roughness"));
  Require(principled.get_num_closures() == 14,
          "linked transmission roughness can exhaust the native closure budget");

  ShaderGraph openpbr;
  auto *haze = openpbr.create_node<OpenPBRBsdfNode>();
  openpbr.connect(haze->output("BSDF"), openpbr.output()->input("Surface"));
  Require(openpbr.get_num_closures() == 12, "inactive haze changes the OpenPBR closure budget");
  haze->set_specular_haze(0.5f);
  Require(openpbr.get_num_closures() == 18,
          "actual OpenPBR haze can exhaust its native closure and Fresnel storage");
}
} // namespace

int main()
{
  try {
    ParallaxDepthAndHeight();
    OutlineUsesNativeRays();
    DomeMaterialUsesItsOwnRadiance();
    PrincipledAndOpenPbrClosureBudgets();
    std::cout << "4 native shader expansion groups passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
