/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "scene/shader_graph.h"

CCL_NAMESPACE_BEGIN

/* Dome Texture input node of world materials: the color of the dome light the material is the
 * world of (its texture times its color and intensity). Not a kernel node: the delegate replaces
 * it with a copy of the dome light's shader nodes (expand_dome_texture). Black
 * in other materials. */
class DomeTextureNode : public ShaderNode {
 public:
  SHADER_NODE_CLASS(DomeTextureNode)
  void constant_fold(const ConstantFolder &folder) override;
};

/* Copy graph nodes and links before finalization, preserving authored defaults. */
unique_ptr<ShaderGraph> clone_shader_graph(const ShaderGraph &source);
bool has_dome_texture(const ShaderGraph &graph);
void expand_dome_texture(ShaderGraph *material, const ShaderGraph &dome);

/* Publish before renderer simplification; bound domes own separate compiled shaders.
 * Calls run under the delegate's SceneLock. Material changes refresh every bound dome. */
void publish_dome_material_graph(Shader *source, const ShaderGraph &graph, Scene *scene);
void bind_dome_material_graph(Shader *target, Shader *source, const ShaderGraph &dome, Scene *scene);
void forget_dome_material_graph(Shader *source, Scene *scene);
void unbind_dome_material_graph(Shader *target);
bool dome_material_has_texture(Shader *source);

CCL_NAMESPACE_END
