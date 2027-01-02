/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "config.h"
#include "util/array.h"

#include <cstdint>
#include <memory>
#include <string>

namespace CCL_NS { struct Node; }

HDCYCLES_NAMESPACE_OPEN_SCOPE

/* All methods require the session lifecycle lock and scene mutex. Source
 * bindings are captured at Hydra sync, before an override can replace them. */
class MaterialOverrideState {
 public:
  MaterialOverrideState();
  ~MaterialOverrideState();
  void Reset();
  void RestoreGeometryShaders(CCL_NS::Scene *scene, CCL_NS::Geometry *geometry);
  void SetGeometryShaders(CCL_NS::Scene *scene, CCL_NS::Geometry *geometry,
                          const CCL_NS::array<CCL_NS::Node *> &shaders);
  void SetObjectVisibility(CCL_NS::Scene *scene, CCL_NS::Object *object,
                           uint32_t visibility, bool hideOnOverride);
  void Apply(CCL_NS::Scene *scene, const std::string &setting,
             CCL_NS::Shader *overrideShader);

 private:
  struct State;
  std::unique_ptr<State> _state;
};

HDCYCLES_NAMESPACE_CLOSE_SCOPE
