/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/direct_scene_change_observer.h"

#include <OP/OP_Director.h>
#include <OP/OP_Node.h>
#include <PRM/PRM_Parm.h>
#include <PRM/PRM_ParmList.h>
#include <UT/UT_HoudiniExecutionContext.h>
#include <UT/UT_Playback.h>
#include <UT/UT_String.h>

#include <algorithm>
#include <stdexcept>
#include <utility>

namespace ccl::houdini {
namespace {

DirectSceneDirtyKind combine(const DirectSceneDirtyKind left, const DirectSceneDirtyKind right)
{
  return static_cast<DirectSceneDirtyKind>(static_cast<uint32_t>(left) |
                                           static_cast<uint32_t>(right));
}

bool is_actionable_event(const OP_EventType reason)
{
  return reason == OP_CHILD_CREATED || reason == OP_CHILD_SWITCHED ||
         reason == OP_FLAG_CHANGED || reason == OP_INPUT_REWIRED ||
         reason == OP_INPUT_CHANGED || reason == OP_PARM_CHANGED ||
         reason == OP_OUTPUT_CHANGED || reason == OP_OUTPUT_CHANGED_FOR_COOK_TYPE ||
         reason == OP_NODE_PREDELETE || reason == OP_NODE_DELETED ||
         reason == OP_CHILD_DELETED;
}

std::vector<DirectSceneWatch> normalized_watches(std::vector<DirectSceneWatch> watches)
{
  std::vector<DirectSceneWatch> result;
  for (DirectSceneWatch &watch : watches) {
    if (watch.root_path.empty() || watch.kind == DirectSceneDirtyKind::None) {
      continue;
    }
    const auto existing = std::find_if(result.begin(), result.end(), [&watch](const auto &candidate) {
      return candidate.root_path == watch.root_path &&
             candidate.parameter_names == watch.parameter_names;
    });
    if (existing == result.end()) {
      result.push_back(std::move(watch));
    }
    else {
      existing->kind = combine(existing->kind, watch.kind);
    }
  }
  return result;
}

}  // namespace

struct DirectSceneChangeObserver::State {
  DrainCallback drain;
  DirectSceneChangeBatch pending;
  uint64_t next_epoch = 1;
  bool draining = false;
  bool drain_scheduled = false;
  bool awaiting_delete_completion = false;
  bool active = true;
};

DirectSceneChangeObserver::DirectSceneChangeObserver(std::vector<DirectSceneWatch> watches,
                                                     DrainCallback drain)
    : watches_(normalized_watches(std::move(watches))), state_(std::make_shared<State>())
{
  state_->drain = std::move(drain);
  if (watches_.empty() || !state_->drain) {
    throw std::invalid_argument("Direct Cycles scene observer requires watched paths and a drain");
  }
  if (!UT_HoudiniExecutionContext::hasInstance()) {
    throw std::runtime_error("Direct Cycles scene observer requires Houdini's event loop");
  }
  OP_Director *director = OPgetDirector();
  if (!director) {
    throw std::runtime_error("Direct Cycles could not access Houdini's OP director");
  }
  director->addGlobalOpChangedCallback(&DirectSceneChangeObserver::global_op_changed, this);
  registered_ = true;
  playback_ = UT_Playback::getPlayback();
  if (playback_) {
    playback_->addPlayCallback(&DirectSceneChangeObserver::playback_changed, this);
  }
}

void DirectSceneChangeObserver::update_watches(std::vector<DirectSceneWatch> watches)
{
  watches_ = normalized_watches(std::move(watches));
  if (watches_.empty()) {
    throw std::invalid_argument("Direct Cycles scene observer requires watched paths");
  }
}

DirectSceneChangeObserver::~DirectSceneChangeObserver()
{
  if (playback_) {
    playback_->removePlayCallback(&DirectSceneChangeObserver::playback_changed, this);
    playback_ = nullptr;
  }
  if (registered_) {
    if (OP_Director *director = OPgetDirector()) {
      director->removeGlobalOpChangedCallback(&DirectSceneChangeObserver::global_op_changed, this);
    }
  }
  state_->active = false;
  state_->drain = {};
  state_->pending = {};
}

void DirectSceneChangeObserver::playback_changed(void *callback_data,
                                                int /*mode*/,
                                                const fpreal old_frame,
                                                const fpreal new_frame)
{
  auto *observer = static_cast<DirectSceneChangeObserver *>(callback_data);
  if (!observer || !observer->state_->active || old_frame == new_frame) {
    return;
  }
  observer->notify_time_changed();
}

void DirectSceneChangeObserver::notify_time_changed()
{
  mark("<timeline>", DirectSceneDirtyKind::Geometry);
  schedule_drain();
}

void DirectSceneChangeObserver::global_op_changed(OP_Node *node,
                                                  const OP_EventType reason,
                                                  void *data,
                                                  void *callback_data)
{
  if (DirectSceneChangeObserver *observer =
          static_cast<DirectSceneChangeObserver *>(callback_data))
  {
    observer->observe(node, reason, data);
  }
}

void DirectSceneChangeObserver::observe(OP_Node *node,
                                        const OP_EventType reason,
                                        void *data)
{
  if (!is_actionable_event(reason)) {
    return;
  }
  if (state_->draining &&
      (reason == OP_OUTPUT_CHANGED || reason == OP_OUTPUT_CHANGED_FOR_COOK_TYPE))
  {
    return;
  }
  if (reason == OP_CHILD_DELETED || reason == OP_NODE_DELETED) {
    if (state_->awaiting_delete_completion) {
      state_->awaiting_delete_completion = false;
      schedule_drain();
    }
    return;
  }
  if (!node) {
    return;
  }
  OP_Node *changed_node =
      reason == OP_CHILD_CREATED ? static_cast<OP_Node *>(data) : node;
  if (!changed_node) {
    return;
  }
  const std::string path = changed_node->getFullPath().toStdString();
  const DirectSceneDirtyKind kind = watched_kind(*changed_node, path, reason, data);
  if (kind == DirectSceneDirtyKind::None) {
    return;
  }
  mark(path, reason == OP_NODE_PREDELETE ? combine(kind, DirectSceneDirtyKind::Topology) : kind);
  if (reason == OP_NODE_PREDELETE) {
    state_->awaiting_delete_completion = true;
    return;
  }
  schedule_drain();
}

void DirectSceneChangeObserver::mark(const std::string &path, const DirectSceneDirtyKind kind)
{
  state_->pending.kinds = combine(state_->pending.kinds, kind);
  if (std::find(state_->pending.changed_paths.begin(), state_->pending.changed_paths.end(), path) ==
      state_->pending.changed_paths.end())
  {
    state_->pending.changed_paths.push_back(path);
  }
}

void DirectSceneChangeObserver::schedule_drain()
{
  if (!state_->active || state_->drain_scheduled ||
      state_->pending.kinds == DirectSceneDirtyKind::None)
  {
    return;
  }
  state_->drain_scheduled = true;
  const std::weak_ptr<State> weak_state = state_;
  UT_HoudiniExecutionContext::instance()->post([weak_state]() {
    if (const std::shared_ptr<State> state = weak_state.lock()) {
      drain_pending(state);
    }
  });
}

void DirectSceneChangeObserver::drain_pending(const std::shared_ptr<State> &state)
{
  state->drain_scheduled = false;
  if (!state->active || state->draining ||
      state->pending.kinds == DirectSceneDirtyKind::None)
  {
    return;
  }
  state->draining = true;
  try {
    while (state->active && state->pending.kinds != DirectSceneDirtyKind::None) {
      DirectSceneChangeBatch batch = std::move(state->pending);
      state->pending = {};
      batch.epoch = state->next_epoch++;
      state->drain(batch);
    }
  }
  catch (...) {
    state->draining = false;
    throw;
  }
  state->draining = false;
}

DirectSceneDirtyKind DirectSceneChangeObserver::watched_kind(OP_Node &node,
                                                             const std::string &path,
                                                             const OP_EventType reason,
                                                             void *data) const
{
  DirectSceneDirtyKind result = DirectSceneDirtyKind::None;
  for (const DirectSceneWatch &watch : watches_) {
    const bool exact_path = path == watch.root_path;
    const bool descendant_path =
        path.size() > watch.root_path.size() &&
        path.compare(0, watch.root_path.size(), watch.root_path) == 0 &&
        path[watch.root_path.size()] == '/';
    if (!exact_path && !descendant_path) {
      continue;
    }
    if (!watch.parameter_names.empty()) {
      if (!exact_path || reason != OP_PARM_CHANGED) {
        continue;
      }
      const int parm_index = static_cast<int>(reinterpret_cast<intptr_t>(data));
      const PRM_Parm *parm = parm_index >= 0 && node.getParmList() ?
                                 node.getParmList()->getParmPtr(parm_index) :
                                 nullptr;
      if (!parm) {
        continue;
      }
      UT_String token;
      parm->getToken(token);
      const std::string parameter_name = token.toStdString();
      if (std::find(watch.parameter_names.begin(),
                    watch.parameter_names.end(),
                    parameter_name) == watch.parameter_names.end())
      {
        continue;
      }
    }
    result = combine(result, watch.kind);
  }
  return result;
}

}  // namespace ccl::houdini
