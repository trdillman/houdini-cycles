/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/cycles_ipr_controller.h"
#include "houdini/render_bridge.h"

#include <ROP/ROP_Node.h>

#include <memory>
#include <string>
#include <vector>

class OP_OperatorTable;
class OP_TemplatePair;
class OP_VariablePair;

namespace ccl::houdini {

class DirectSceneChangeObserver;
struct DirectSceneChangeBatch;

class CyclesRopNode final : public ROP_Node {
 public:
  static OP_Node *constructor(OP_Network *network, const char *name, OP_Operator *entry);
  static OP_TemplatePair *template_pair();
  static OP_VariablePair *variable_pair();
  static int ipr_action_callback(void *data,
                                 int index,
                                 fpreal time,
                                 const PRM_Template *template_parameter);

 protected:
  CyclesRopNode(OP_Network *network, const char *name, OP_Operator *entry);
  ~CyclesRopNode() override;

  int startRender(int frame_count, fpreal start_time, fpreal end_time) override;
  ROP_RENDER_CODE renderFrame(fpreal time, UT_Interrupt *interrupt) override;
  ROP_RENDER_CODE endRender() override;
  bool handleTimeChange(fpreal time) override;

 private:
  void handle_ipr_action(const char *action, fpreal time);
  void start_scene_observer(fpreal time, const HoudiniSceneSnapshot &snapshot);
  void stop_scene_observer();
  void handle_automatic_scene_change(const DirectSceneChangeBatch &batch);
  void publish_ipr_status(fpreal time);
  void clear_active_device_status(fpreal time);

  std::unique_ptr<HoudiniRenderBridge> bridge_;
  std::shared_ptr<CyclesIprController> ipr_controller_;
  std::unique_ptr<DirectSceneChangeObserver> scene_observer_;
  std::string ipr_action_error_;
  /* Remembers the worker-side error already badged on the node. publish_ipr_status runs on
   * every ipr_refresh from the Render Setup's status poll, so without this the same failure
   * would stack a fresh badge on the node at every poll. */
  IprErrorBadgeTracker status_error_badges_;
  /* The same rules for the display hook's colour verdict, which the Setup polls just as
   * often. Separate from the render tracker because the two errors are independent: a
   * session can render correctly through a transform the viewer refused to build. */
  IprErrorBadgeTracker color_error_badges_;
  /* The non-Cycles materials the live session renders with the default grey, from the last
   * snapshot the controller accepted. The worker never sees them; they only feed the status
   * line and a warning badge, with the same once-per-change rules as the trackers above. */
  std::vector<std::string> default_material_sources_;
  std::vector<std::string> volume_field_notices_;
  IprErrorBadgeTracker material_warning_badges_;
  /* The final render's own copy, reset per render, so a sequence badges its list once. */
  IprErrorBadgeTracker final_material_warning_badges_;
  /* The last final render's error. A live material-list change wipes the node's badges, and a
   * final-render failure is not IPR's to erase, so that wipe re-posts it. */
  std::string final_render_error_;
  fpreal end_time_ = 0.0;
  fpreal last_ipr_scene_time_ = 0.0;
  fpreal last_ipr_attempted_time_ = 0.0;
};

}  // namespace ccl::houdini

extern "C" void newDriverOperator(OP_OperatorTable *table);
