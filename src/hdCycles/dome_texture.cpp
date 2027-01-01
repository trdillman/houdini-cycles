/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 *
 * SPDX-License-Identifier: Apache-2.0
 *
 * Modified for Houdini Cycles: isolated dome bindings and material edit refresh. */

#include "dome_texture.h"

#include "scene/constant_fold.h"
#include "scene/shader.h"
#include "scene/shader_nodes.h"
#include <mutex>
#include <unordered_map>

CCL_NAMESPACE_BEGIN

NODE_DEFINE(DomeTextureNode)
{
  NodeType *type = NodeType::add("dome_texture", create, NodeType::SHADER);

  SOCKET_OUT_COLOR(color, "Color");

  return type;
}

DomeTextureNode::DomeTextureNode() : ShaderNode(get_node_type()) {}

void DomeTextureNode::constant_fold(const ConstantFolder &folder)
{
  folder.make_zero(); /* Not the world of a dome light. */
}

/* Never compiled: replaced in world materials, folded to black in others. */
void DomeTextureNode::compile(SVMCompiler & /*compiler*/) {}

void DomeTextureNode::compile(OSLCompiler & /*compiler*/) {}

namespace {
using NodeMap = std::unordered_map<const ShaderNode *, ShaderNode *>;
void CopyLinks(ShaderGraph *target, const NodeMap &nodes)
{
  for (const auto &entry : nodes) {
    for (const ShaderInput *input : entry.first->inputs) {
      if (input->link) {
        target->connect(nodes.at(input->link->parent)->output(input->link->name()),
                        entry.second->input(input->name()));
      }
    }
  }
}
struct SourceGraph { unique_ptr<ShaderGraph> graph; };
struct Binding { Shader *source; Scene *scene; unique_ptr<ShaderGraph> dome; };
std::mutex graph_mutex;
std::unordered_map<Shader *, SourceGraph> source_graphs;
std::unordered_map<Shader *, Binding> bindings;
void Refresh(Shader *target, const Binding &binding)
{
  const auto source = source_graphs.find(binding.source);
  auto graph = source == source_graphs.end() ? make_unique<ShaderGraph>() :
                                             clone_shader_graph(*source->second.graph);
  if (binding.source) {
    for (const auto &socket : binding.source->type->inputs) {
      target->copy_value(socket, *binding.source, socket);
    }
  }
  expand_dome_texture(graph.get(), *binding.dome);
  target->set_graph(std::move(graph));
  target->tag_update(binding.scene);
}
} // namespace

unique_ptr<ShaderGraph> clone_shader_graph(const ShaderGraph &source)
{
  auto target = make_unique<ShaderGraph>();
  NodeMap nodes;
  const ShaderNode *output = const_cast<ShaderGraph &>(source).output();
  for (const ShaderNode *node : source.nodes) {
    if (node == output) {
      nodes[node] = target->output();
      for (const auto &socket : node->type->inputs) {
        target->output()->copy_value(socket, *node, socket);
      }
    }
    else nodes[node] = node->clone(target.get());
  }
  CopyLinks(target.get(), nodes);
  return target;
}

bool has_dome_texture(const ShaderGraph &graph)
{
  for (const ShaderNode *node : graph.nodes) {
    if (node->type == DomeTextureNode::get_node_type()) return true;
  }
  return false;
}

void expand_dome_texture(ShaderGraph *material, const ShaderGraph &dome)
{
  vector<ShaderNode *> placeholders;
  for (ShaderNode *node : material->nodes) {
    if (node->type == DomeTextureNode::get_node_type()) placeholders.push_back(node);
  }
  if (placeholders.empty()) return;
  const auto surface = const_cast<ShaderGraph &>(dome).output()->input("Surface");
  const auto background = surface->link ? surface->link->parent : nullptr;
  ShaderInput *color = background && background->type == BackgroundNode::get_node_type() ?
                           background->input("Color") : nullptr;
  if (!color) return; /* Unbound node folds to black, as in other materials. */
  ShaderOutput *replacement = nullptr;
  if (color->link) {
    NodeMap nodes;
    const auto copy = [&](const auto &self, ShaderNode *node) -> void {
      if (nodes.count(node)) return;
      nodes[node] = node->clone(material);
      for (ShaderInput *input : node->inputs) {
        if (input->link) self(self, input->link->parent);
      }
    };
    copy(copy, color->link->parent);
    CopyLinks(material, nodes);
    replacement = nodes.at(color->link->parent)->output(color->link->name());
  }
  else {
    auto constant = material->create_node<ColorNode>();
    constant->set_value(background->get_float3(color->socket_type));
    replacement = constant->output("Color");
  }
  /* Include a linked/non-unit Background strength in the dome's actual radiance. */
  const auto strength = background->input("Strength");
  if (strength && (strength->link || background->get_float(strength->socket_type) != 1.0f)) {
    auto multiply = material->create_node<VectorMathNode>();
    multiply->set_math_type(NODE_VECTOR_MATH_SCALE);
    material->connect(replacement, multiply->input("Vector1"));
    if (strength->link) {
      /* Default dome graphs use scalar strength, with linked falloff only on other lights. */
      NodeMap nodes;
      const auto copy = [&](const auto &self, ShaderNode *node) -> void {
        if (nodes.count(node)) return;
        nodes[node] = node->clone(material);
        for (ShaderInput *input : node->inputs) if (input->link) self(self, input->link->parent);
      };
      copy(copy, strength->link->parent);
      CopyLinks(material, nodes);
      material->connect(nodes.at(strength->link->parent)->output(strength->link->name()),
                        multiply->input("Scale"));
    }
    else multiply->set_scale(background->get_float(strength->socket_type));
    replacement = multiply->output("Vector");
  }
  for (ShaderNode *node : placeholders) material->relink(node->output("Color"), replacement);
}

void publish_dome_material_graph(Shader *source, const ShaderGraph &graph, Scene *scene)
{
  const std::lock_guard<std::mutex> guard(graph_mutex);
  source_graphs[source].graph = clone_shader_graph(graph);
  for (const auto &entry : bindings) {
    if (entry.second.source == source && entry.second.scene == scene) Refresh(entry.first, entry.second);
  }
}
void bind_dome_material_graph(Shader *target, Shader *source, const ShaderGraph &dome, Scene *scene)
{
  const std::lock_guard<std::mutex> guard(graph_mutex);
  bindings[target] = {source, scene, clone_shader_graph(dome)};
  Refresh(target, bindings.at(target));
}
void forget_dome_material_graph(Shader *source, Scene *scene)
{
  const std::lock_guard<std::mutex> guard(graph_mutex);
  source_graphs.erase(source);
  for (auto &entry : bindings) {
    if (entry.second.source == source && entry.second.scene == scene) {
      entry.second.source = nullptr;
      Refresh(entry.first, entry.second);
    }
  }
}
void unbind_dome_material_graph(Shader *target)
{
  const std::lock_guard<std::mutex> guard(graph_mutex);
  bindings.erase(target);
}
bool dome_material_has_texture(Shader *source)
{
  const std::lock_guard<std::mutex> guard(graph_mutex);
  const auto found = source_graphs.find(source);
  return found != source_graphs.end() && has_dome_texture(*found->second.graph);
}

CCL_NAMESPACE_END
