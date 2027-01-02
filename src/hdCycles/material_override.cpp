/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */

#include "material_override.h"

#include "scene/geometry.h"
#include "scene/object.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"

#include <unordered_map>
#include <unordered_set>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

/* Clone only retained branches. Native clone preserves image/OSL resources,
 * socket defaults and node-specific state; rebuilding links avoids retaining
 * any pointers into the original graph. */
ShaderNode *CloneNode(ShaderNode *original, ShaderGraph *graph,
                      std::unordered_map<ShaderNode *, ShaderNode *> &nodes)
{
  auto found = nodes.find(original);
  ShaderNode *copy;
  if (found != nodes.end()) {
    copy = found->second;
  }
  else {
    copy = original->clone(graph);
    nodes.emplace(original, copy);
    for (ShaderInput *input : original->inputs) {
      if (input->link) {
        ShaderNode *upstream = CloneNode(input->link->parent, graph, nodes);
        graph->connect(upstream->output(input->link->name()), copy->input(input->name()));
      }
    }
  }
  return copy;
}

bool HasSurface(Shader *shader)
{
  return shader && shader->graph && shader->graph->output()->input("Surface")->link;
}

void UpdateClay(Scene *scene, Shader *source, Shader *clay)
{
  auto graph = make_unique<ShaderGraph>();
  graph->world_space_displacement_bump = source->graph->world_space_displacement_bump;
  std::unordered_map<ShaderNode *, ShaderNode *> nodes;
  for (const char *socket : {"Volume", "Displacement"}) {
    ShaderInput *input = source->graph->output()->input(socket);
    if (input->link) {
      ShaderNode *upstream = CloneNode(input->link->parent, graph.get(), nodes);
      graph->connect(upstream->output(input->link->name()), graph->output()->input(socket));
    }
  }
  // AOV writers have side effects and no connection to the material terminals.
  // Retain them too, including the delegate's instanceId/elementId writers.
  for (ShaderNode *node : source->graph->nodes) {
    if (node->special_type == SHADER_SPECIAL_TYPE_OUTPUT_AOV) {
      CloneNode(node, graph.get(), nodes);
    }
  }
  auto *diffuse = graph->create_node<DiffuseBsdfNode>();
  diffuse->set_color(make_float3(0.8f, 0.8f, 0.8f));
  graph->connect(diffuse->output("BSDF"), graph->output()->input("Surface"));
  clay->set_pass_id(source->get_pass_id());
  clay->set_use_transparent_shadow(source->get_use_transparent_shadow());
  clay->set_use_bump_map_correction(source->get_use_bump_map_correction());
  clay->set_volume_sampling_method(source->get_volume_sampling_method());
  clay->set_volume_interpolation_method(source->get_volume_interpolation_method());
  clay->set_volume_step_rate(source->get_volume_step_rate());
  clay->set_displacement_method(source->get_displacement_method());
  clay->set_graph(std::move(graph));
  clay->tag_update(scene);
}

}  // namespace

struct MaterialOverrideState::State {
  Scene *scene = nullptr;
  std::unordered_map<Geometry *, std::vector<Shader *>> sources;
  struct Visibility { uint32_t mask; bool hide; };
  std::unordered_map<Object *, Visibility> visibility;
  struct Clay { Shader *shader; ShaderGraph *sourceGraph; };
  std::unordered_map<Shader *, Clay> clay;

  void SelectScene(Scene *next)
  {
    if (next != scene) {
      /* Scene owns its shader nodes, including generated clay materials. A
       * replacement session already destroyed the previous scene. */
      sources.clear();
      visibility.clear();
      clay.clear();
      scene = next;
    }
  }
};

MaterialOverrideState::MaterialOverrideState() : _state(new State) {}
MaterialOverrideState::~MaterialOverrideState() = default;
void MaterialOverrideState::Reset() { _state.reset(new State); }

void MaterialOverrideState::RestoreGeometryShaders(Scene *scene, Geometry *geometry)
{
  _state->SelectScene(scene);
  const auto found = _state->sources.find(geometry);
  if (found == _state->sources.end()) return;
  const std::unordered_set<Shader *> liveShaders(scene->shaders.begin(), scene->shaders.end());
  array<Node *> shaders(found->second.size());
  for (size_t i = 0; i < shaders.size(); ++i) {
    Shader *source = found->second[i];
    shaders[i] = liveShaders.count(source) ? source : scene->default_surface;
  }
  geometry->set_used_shaders(shaders);
}

void MaterialOverrideState::SetGeometryShaders(Scene *scene, Geometry *geometry,
                                               const array<Node *> &shaders)
{
  _state->SelectScene(scene);
  auto &sources = _state->sources[geometry];
  sources.clear();
  for (Node *shader : shaders) sources.push_back(static_cast<Shader *>(shader));
}

void MaterialOverrideState::SetObjectVisibility(Scene *scene, Object *object,
                                                uint32_t visibility, bool hideOnOverride)
{
  _state->SelectScene(scene);
  _state->visibility[object] = {visibility, hideOnOverride};
}

void MaterialOverrideState::Apply(Scene *scene, const std::string &setting,
                                  Shader *overrideShader)
{
  _state->SelectScene(scene);
  const bool clayMode = setting == "clay";
  const bool active = !setting.empty();
  const std::unordered_set<Geometry *> liveGeometry(scene->geometry.begin(), scene->geometry.end());
  const std::unordered_set<Object *> liveObjects(scene->objects.begin(), scene->objects.end());
  const std::unordered_set<Shader *> liveShaders(scene->shaders.begin(), scene->shaders.end());
  std::unordered_set<Geometry *> lightGeometry;
  for (const Object *object : scene->objects) {
    if (object->get_is_geometry_light()) lightGeometry.insert(object->get_geometry());
  }
  std::unordered_set<Shader *> refreshed;

  for (auto it = _state->sources.begin(); it != _state->sources.end();) {
    Geometry *geometry = it->first;
    if (!liveGeometry.count(geometry)) {
      it = _state->sources.erase(it);
      continue;
    }
    if (lightGeometry.count(geometry)) {
      ++it;
      continue;
    }
    array<Node *> shaders;
    shaders.resize(it->second.size());
    size_t shaderIndex = 0;
    for (Shader *original : it->second) {
      Shader *source = liveShaders.count(original) ? original : scene->default_surface;
      Shader *selected = source;
      // UsdLux lights, world materials, and pure volumes retain their shaders.
      if (active && !geometry->is_light() && HasSurface(source)) {
        if (clayMode) {
          auto entry = _state->clay.find(source);
          if (entry == _state->clay.end()) {
            Shader *clay = scene->create_node<Shader>();
            clay->name = ustring("cycles_material_override_clay");
            entry = _state->clay.emplace(source, State::Clay{clay, nullptr}).first;
          }
          State::Clay &clay = entry->second;
          if (refreshed.insert(source).second &&
              (clay.sourceGraph != source->graph.get() || source->is_modified())) {
            UpdateClay(scene, source, clay.shader);
            clay.sourceGraph = source->graph.get();
          }
          selected = clay.shader;
        }
        else if (overrideShader) {
          selected = overrideShader;
        }
      }
      shaders[shaderIndex++] = selected;
      selected->tag_used(scene);
    }
    const auto &current = geometry->get_used_shaders();
    bool changed = current.size() != shaders.size();
    for (size_t i = 0; !changed && i < shaders.size(); ++i) changed = current[i] != shaders[i];
    if (changed) {
      geometry->set_used_shaders(shaders);
      geometry->tag_update(scene, false);
    }
    ++it;
  }
  for (auto it = _state->visibility.begin(); it != _state->visibility.end();) {
    Object *object = it->first;
    if (!liveObjects.count(object)) {
      it = _state->visibility.erase(it);
      continue;
    }
    const uint32_t desired = active && it->second.hide ? 0 : it->second.mask;
    if (object->get_visibility() != desired) {
      object->set_visibility(desired);
      object->tag_update(scene);
    }
    ++it;
  }
  // Drop cached graphs when their source material is removed. Geometry above
  // has already been rebound, so no used_shaders slot can reference them.
  for (auto it = _state->clay.begin(); it != _state->clay.end();) {
    if (!liveShaders.count(it->first)) {
      scene->delete_node(it->second.shader);
      it = _state->clay.erase(it);
    }
    else ++it;
  }
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
