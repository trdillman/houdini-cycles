/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/cycles_rop_node.h"

#include "houdini/cycles_scene_viewer_display.h"
#include "houdini/cycles_scene_session_adapter.h"
#include "houdini/direct_scene_change_observer.h"
#include "houdini/direct_ipr_trace.h"
#include "houdini/houdini_scene_extractor.h"
#include "houdini/material_graph_contract.h"
#include "houdini/scene_viewer_hud.h"

#include <CH/CH_LocalVariable.h>
#include <CH/CH_Manager.h>
#include <OP/OP_Director.h>
#include <OP/OP_OperatorTable.h>
#include <PRM/PRM_ChoiceList.h>
#include <PRM/PRM_Conditional.h>
#include <PRM/PRM_Include.h>
#include <PRM/PRM_SpareData.h>
#include <ROP/ROP_Error.h>
#include <ROP/ROP_Templates.h>
#include <UT/UT_DSOVersion.h>
#include <UT/UT_Interrupt.h>
#include <UT/UT_String.h>
#include <UT/UT_UndoManager.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cctype>
#include <cmath>
#include <cstdlib>
#include <exception>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <thread>
#include <utility>

namespace ccl::houdini {
namespace {

#ifdef CYCLES_HOUDINI_TESTING
class ScopedTestInterrupt {
 public:
  explicit ScopedTestInterrupt(const int delay_milliseconds)
      : worker_([this, delay_milliseconds] {
          std::unique_lock<std::mutex> lock(mutex_);
          if (condition_.wait_for(lock,
                                  std::chrono::milliseconds(delay_milliseconds),
                                  [this] { return stopped_; }))
          {
            return;
          }
          fired_ = true;
        })
  {
  }

  ~ScopedTestInterrupt()
  {
    {
      std::lock_guard<std::mutex> lock(mutex_);
      stopped_ = true;
    }
    condition_.notify_one();
    worker_.join();
  }

  bool fired() const
  {
    return fired_;
  }

 private:
  std::thread worker_;
  mutable std::mutex mutex_;
  std::condition_variable condition_;
  bool stopped_ = false;
  std::atomic_bool fired_{false};
};

int test_interrupt_delay_milliseconds()
{
  const char *value = std::getenv("CYCLES_HOUDINI_TEST_CANCEL_AFTER_MS");
  if (!value || value[0] == '\0') {
    return 0;
  }
  char *end = nullptr;
  const long parsed = std::strtol(value, &end, 10);
  if (!end || end[0] != '\0' || parsed < 1 || parsed > 10000) {
    throw std::invalid_argument(
        "CYCLES_HOUDINI_TEST_CANCEL_AFTER_MS must be an integer from 1 to 10000");
  }
  return static_cast<int>(parsed);
}
#endif

PRM_Name source_object_name("source_obj", "Source OBJ");
PRM_Name source_objects_name("source_objs", "Source OBJs (ordered)");
PRM_Name camera_name("camera", "Camera");
PRM_Name use_depth_of_field_name("use_dof", "Depth of Field");
PRM_Name lights_name("lights", "Lights (ordered)");
PRM_Name light_name("light", "Legacy Light");
PRM_Name environment_name("environment", "Environment OBJ");
PRM_Name material_name("material", "Cycles Material");
PRM_Name output_name("output", "Output EXR");
PRM_Name exr_compression_name("exr_compression", "EXR Compression");
PRM_Name device_type_name("device_type", "GPU API");
PRM_Name device_id_name("device_id", "Exact Device ID");
PRM_Name active_device_type_name("active_device_type", "Renderer Active GPU API");
PRM_Name active_device_id_name("active_device_id", "Renderer Active Device ID");
PRM_Name active_device_description_name("active_device_description",
                                        "Renderer Active Device Description");
PRM_Name active_light_count_name("active_light_count", "Renderer Active Light Count");
PRM_Name resolution_name("resolution", "Resolution");
PRM_Name samples_name("samples", "Samples");
PRM_Name time_limit_name("time_limit", "Time Limit (seconds)");
PRM_Name use_adaptive_sampling_name("use_adaptive_sampling", "Adaptive Sampling");
PRM_Name adaptive_threshold_name("adaptive_threshold", "Noise Threshold");
PRM_Name adaptive_min_samples_name("adaptive_min_samples", "Minimum Samples");
PRM_Name max_bounces_name("max_bounces", "Total Bounces");
PRM_Name max_diffuse_bounces_name("max_diffuse_bounces", "Diffuse Bounces");
PRM_Name max_glossy_bounces_name("max_glossy_bounces", "Glossy Bounces");
PRM_Name max_transmission_bounces_name("max_transmission_bounces", "Transmission Bounces");
PRM_Name max_volume_bounces_name("max_volume_bounces", "Volume Bounces");
PRM_Name transparent_max_bounces_name("transparent_max_bounces", "Transparent Bounces");
PRM_Name volume_step_rate_name("volume_step_rate", "Volume Step Rate");
PRM_Name volume_max_steps_name("volume_max_steps", "Volume Max Steps");
PRM_Name use_denoise_name("use_denoise", "Denoise Beauty");
PRM_Name exposure_name("exposure", "Exposure (stops)");
PRM_Name transparent_background_name("transparent_background", "Transparent Background");
PRM_Name sample_clamp_direct_name("sample_clamp_direct", "Clamp Direct (0 = off)");
PRM_Name sample_clamp_indirect_name("sample_clamp_indirect", "Clamp Indirect (0 = off)");
PRM_Name pixel_filter_name("pixel_filter", "Pixel Filter");
PRM_Name pixel_filter_width_name("pixel_filter_width", "Pixel Filter Width (pixels)");
PRM_Name seed_name("seed", "Sampling Seed");
PRM_Name use_light_tree_name("use_light_tree", "Light Tree");
PRM_Name aovs_name("aovs", "AOVs");
PRM_Name aov_outputs_name("aov_outputs", "Per-AOV Output Settings");
PRM_Name mist_start_name("mist_start", "Mist Start (units)");
PRM_Name mist_depth_name("mist_depth", "Mist Depth (units)");
PRM_Name mist_falloff_name("mist_falloff", "Mist Falloff");
PRM_Name motion_blur_name("motion_blur", "Transform Motion Blur");
PRM_Name shutter_open_name("shutter_open", "Shutter Open (frames)");
PRM_Name shutter_close_name("shutter_close", "Shutter Close (frames)");
PRM_Name motion_samples_name("motion_samples", "Motion Samples");
PRM_Name ipr_start_name("ipr_start", "Start IPR");
PRM_Name ipr_pause_name("ipr_pause", "Pause IPR");
PRM_Name ipr_resume_name("ipr_resume", "Resume IPR");
PRM_Name ipr_cancel_name("ipr_cancel", "Cancel IPR");
PRM_Name ipr_restart_name("ipr_restart", "Restart IPR");
PRM_Name ipr_update_name("ipr_update", "Apply IPR Update");
PRM_Name ipr_refresh_name("ipr_refresh", "Refresh IPR Status");
PRM_Name ipr_update_kind_name("ipr_update_kind", "IPR Update Kind");
PRM_Name ipr_display_aov_name("ipr_display_aov", "IPR Display AOV");
PRM_Name ipr_region_enable_name("ipr_region_enable", "Enable IPR Region");
PRM_Name ipr_region_x_name("ipr_region_x", "IPR Region X");
PRM_Name ipr_region_y_name("ipr_region_y", "IPR Region Y");
PRM_Name ipr_region_width_name("ipr_region_width", "IPR Region Width");
PRM_Name ipr_region_height_name("ipr_region_height", "IPR Region Height");
PRM_Name ipr_state_name("ipr_state", "IPR State");
PRM_Name ipr_progress_fraction_name("ipr_progress_fraction", "IPR Progress");
PRM_Name ipr_session_id_name("ipr_session_id", "IPR Session ID");
PRM_Name ipr_update_count_name("ipr_update_count", "IPR Update Count");
PRM_Name ipr_restart_count_name("ipr_restart_count", "IPR Restart Count");
PRM_Name ipr_tile_updates_name("ipr_tile_updates", "IPR Tile Updates");
PRM_Name ipr_last_update_kind_name("ipr_last_update_kind", "IPR Last Update Kind");
PRM_Name ipr_status_name("ipr_status", "IPR Status");
PRM_Name ipr_error_name("ipr_error", "IPR Last Error");
PRM_Name ipr_color_state_name("ipr_color_state", "IPR Color State");
PRM_Name ipr_color_error_name("ipr_color_error", "IPR Color Error");
PRM_Name ipr_hud_name("ipr_hud", "Viewport HUD");

PRM_Default output_default(0, "$HIP/render/cycles.$F4.exr");
PRM_Default exr_compression_default(0, "zip");
PRM_Default device_id_default(0, "");
PRM_Default active_device_default(0, "");
PRM_Default resolution_defaults[] = {PRM_Default(1920), PRM_Default(1080)};
PRM_Default samples_default(64);
PRM_Default time_limit_default(0.0);
PRM_Default use_adaptive_sampling_default(0);
PRM_Default adaptive_threshold_default(0.01);
PRM_Default adaptive_min_samples_default(0);
PRM_Default max_bounces_default(8);
PRM_Default max_diffuse_bounces_default(4);
PRM_Default max_glossy_bounces_default(4);
PRM_Default max_transmission_bounces_default(8);
PRM_Default max_volume_bounces_default(2);
PRM_Default transparent_max_bounces_default(8);
PRM_Default volume_step_rate_default(1.0);
PRM_Default volume_max_steps_default(1024);
PRM_Default use_denoise_default(0);
PRM_Default exposure_default(0.0);
PRM_Default transparent_background_default(0);
PRM_Default sample_clamp_direct_default(0.0);
PRM_Default sample_clamp_indirect_default(10.0);
PRM_Default pixel_filter_default(0, "box");
PRM_Default pixel_filter_width_default(1.0);
PRM_Default seed_default(0);
PRM_Default use_light_tree_default(1);
PRM_Default aovs_default(0, "combined");
PRM_Default aov_outputs_default(0, "");
PRM_Default mist_start_default(0.0);
PRM_Default mist_depth_default(100.0);
PRM_Default mist_falloff_default(1.0);
PRM_Default motion_blur_default(0);
PRM_Default shutter_open_default(-0.25);
PRM_Default shutter_close_default(0.25);
PRM_Default motion_samples_default(3);
PRM_Default ipr_display_aov_default(0, "combined");
PRM_Default ipr_region_defaults[] = {PRM_Default(0), PRM_Default(0), PRM_Default(0),
                                     PRM_Default(0)};
PRM_Default ipr_readback_default(0, "");
PRM_Default ipr_progress_fraction_default(0.0);
PRM_Range shutter_open_range(PRM_RANGE_RESTRICTED, -1.0, PRM_RANGE_RESTRICTED, 0.0);
PRM_Range shutter_close_range(PRM_RANGE_RESTRICTED, 0.0, PRM_RANGE_RESTRICTED, 1.0);
PRM_Range motion_samples_range(PRM_RANGE_RESTRICTED, 3.0, PRM_RANGE_RESTRICTED, 9.0);
PRM_Conditional motion_blur_disabled("{ motion_blur == 0 }");
PRM_Range sample_clamp_range(PRM_RANGE_RESTRICTED, 0.0, PRM_RANGE_UI, 100.0);
/* Depth and falloff are restricted away from zero: Film zeroes mist_inv_depth at depth 0 and a
 * zero exponent makes the falloff constant, either of which flattens the pass. */
PRM_Range mist_start_range(PRM_RANGE_RESTRICTED, 0.0, PRM_RANGE_UI, 100.0);
PRM_Range mist_depth_range(PRM_RANGE_RESTRICTED, 0.001, PRM_RANGE_UI, 1000.0);
PRM_Range mist_falloff_range(PRM_RANGE_RESTRICTED, 0.01, PRM_RANGE_UI, 4.0);
PRM_Range volume_step_rate_range(PRM_RANGE_RESTRICTED, 0.01, PRM_RANGE_RESTRICTED, 100.0);
PRM_Range volume_max_steps_range(PRM_RANGE_RESTRICTED, 2.0, PRM_RANGE_RESTRICTED, 65536.0);
PRM_Range pixel_filter_width_range(PRM_RANGE_RESTRICTED, 0.01, PRM_RANGE_RESTRICTED, 10.0);
PRM_Range seed_range(PRM_RANGE_RESTRICTED, 0.0, PRM_RANGE_UI, 100.0);
PRM_Name pixel_filters[] = {PRM_Name("box", "Box"),
                            PRM_Name("gaussian", "Gaussian"),
                            PRM_Name("blackman_harris", "Blackman-Harris"),
                            PRM_Name()};
PRM_ChoiceList pixel_filter_menu(PRM_CHOICELIST_SINGLE, pixel_filters);

PRM_Name device_types[] = {PRM_Name("cuda", "CUDA"), PRM_Name("optix", "OptiX"), PRM_Name()};
PRM_ChoiceList device_type_menu(PRM_CHOICELIST_SINGLE, device_types);
PRM_Name exr_compressions[] = {PRM_Name("zip", "ZIP"),
                               PRM_Name("piz", "PIZ"),
                               PRM_Name("dwab", "DWAB"),
                               PRM_Name("none", "None"),
                               PRM_Name()};
PRM_ChoiceList exr_compression_menu(PRM_CHOICELIST_SINGLE, exr_compressions);

void build_device_id_menu(void *data,
                          PRM_Name *choice_names,
                          const int list_size,
                          const PRM_SpareData *,
                          const PRM_Parm *)
{
  if (!choice_names || list_size < 1) {
    return;
  }

  const CyclesRopNode *node = static_cast<const CyclesRopNode *>(data);
  const DirectDeviceType requested_type =
      !node || node->evalInt("device_type", 0, 0.0) == 0 ? DirectDeviceType::CUDA :
                                                          DirectDeviceType::OPTIX;
  int menu_index = 0;
  try {
    for (const AvailableDevice &device : enumerate_cycles_gpu_devices()) {
      if (device.type != requested_type || menu_index + 1 >= list_size) {
        continue;
      }
      const std::string label = std::string(direct_device_type_name(device.type)) + " | " +
                                device.description;
      choice_names[menu_index].setTokenAndLabel(device.id.c_str(), label.c_str());
      ++menu_index;
    }
  }
  catch (...) {
    /* Device discovery errors are reported by the normal Start/Render path. A menu callback must
     * never escape into Houdini's parameter UI. Leaving the menu empty lets the product shell
     * present an actionable no-device message. */
  }
  choice_names[menu_index].setTokenAndLabel(nullptr, nullptr);
}

PRM_ChoiceList device_id_menu(
    static_cast<PRM_ChoiceListType>(PRM_CHOICELIST_SINGLE | PRM_CHOICELIST_USE_TOKEN),
    build_device_id_menu);
/* Labels state what NativeCyclesSceneSessionAdapter::apply_ipr_scene_update returns for each
 * kind. Any kind other than Device restarts on its own when a render setting outside its live set
 * changes too; only Device waits for an explicit Restart. */
PRM_Name ipr_update_kinds[] = {
    PRM_Name("camera", "Camera (incremental)"),
    PRM_Name("object", "Object (rebuild, no restart)"),
    PRM_Name("light", "Light (rebuild, no restart)"),
    PRM_Name("material", "Material (rebuild, no restart)"),
    PRM_Name("geometry", "Geometry (rebuild, no restart)"),
    PRM_Name("passes",
             "Passes (incremental; AOVs, denoise, region, motion blur, light tree restart)"),
    PRM_Name("device", "Device (explicit restart required)"),
    PRM_Name()};
PRM_ChoiceList ipr_update_kind_menu(PRM_CHOICELIST_SINGLE, ipr_update_kinds);
PRM_Name renderer_tabs_name("renderer_tabs", "Internal Renderer Page");

PRM_Template *node_templates()
{
  static PRM_Template templates[] = {
      PRM_Template(PRM_INT, 7, &renderer_tabs_name, PRMzeroDefaults),
      PRM_Template(PRM_STRING,
                   PRM_TYPE_DYNAMIC_PATH,
                   1,
                   &source_object_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   nullptr,
                   &PRM_SpareData::objGeometryPath),
      PRM_Template(PRM_STRING, 1, &source_objects_name),
      PRM_Template(PRM_STRING,
                   PRM_TYPE_DYNAMIC_PATH,
                   1,
                   &camera_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   nullptr,
                   &PRM_SpareData::objCameraPath),
      PRM_Template(PRM_TOGGLE, 1, &use_depth_of_field_name, PRMzeroDefaults),
      PRM_Template(PRM_STRING, 1, &lights_name),
      PRM_Template(PRM_STRING,
                   PRM_TYPE_DYNAMIC_PATH,
                   1,
                   &light_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   nullptr,
                   &PRM_SpareData::objLightPath),
      PRM_Template(PRM_STRING,
                   PRM_TYPE_DYNAMIC_PATH,
                   1,
                   &environment_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   nullptr,
                   &PRM_SpareData::objLightPath),
      PRM_Template(PRM_STRING,
                   PRM_TYPE_DYNAMIC_PATH,
                   1,
                   &material_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   nullptr,
                   &PRM_SpareData::shopPath),
      PRM_Template(PRM_FILE,
                   1,
                   &output_name,
                   &output_default,
                   nullptr,
                   nullptr,
                   nullptr,
                   &PRM_SpareData::fileChooserModeWrite),
      PRM_Template(PRM_ORD,
                   1,
                   &exr_compression_name,
                   &exr_compression_default,
                   &exr_compression_menu),
       PRM_Template(PRM_INT, 2, &resolution_name, resolution_defaults),
       PRM_Template(PRM_INT, 1, &samples_name, &samples_default),
       PRM_Template(PRM_FLT, 1, &time_limit_name, &time_limit_default),
       PRM_Template(PRM_TOGGLE,
                    1,
                    &use_adaptive_sampling_name,
                    &use_adaptive_sampling_default),
       PRM_Template(PRM_FLT, 1, &adaptive_threshold_name, &adaptive_threshold_default),
       PRM_Template(PRM_INT, 1, &adaptive_min_samples_name, &adaptive_min_samples_default),
       PRM_Template(PRM_INT, 1, &max_bounces_name, &max_bounces_default),
      PRM_Template(PRM_INT, 1, &max_diffuse_bounces_name, &max_diffuse_bounces_default),
      PRM_Template(PRM_INT, 1, &max_glossy_bounces_name, &max_glossy_bounces_default),
      PRM_Template(PRM_INT, 1, &max_transmission_bounces_name, &max_transmission_bounces_default),
      PRM_Template(PRM_INT, 1, &max_volume_bounces_name, &max_volume_bounces_default),
      PRM_Template(PRM_INT, 1, &transparent_max_bounces_name, &transparent_max_bounces_default),
      PRM_Template(PRM_FLT,
                   1,
                   &volume_step_rate_name,
                   &volume_step_rate_default,
                   nullptr,
                   &volume_step_rate_range),
      PRM_Template(PRM_INT,
                   1,
                   &volume_max_steps_name,
                   &volume_max_steps_default,
                   nullptr,
                   &volume_max_steps_range),
      PRM_Template(PRM_TOGGLE, 1, &use_denoise_name, &use_denoise_default),
      PRM_Template(PRM_FLT, 1, &exposure_name, &exposure_default),
      PRM_Template(PRM_TOGGLE,
                   1,
                   &transparent_background_name,
                   &transparent_background_default),
      PRM_Template(PRM_FLT,
                   1,
                   &sample_clamp_direct_name,
                   &sample_clamp_direct_default,
                   nullptr,
                   &sample_clamp_range),
      PRM_Template(PRM_FLT,
                   1,
                   &sample_clamp_indirect_name,
                   &sample_clamp_indirect_default,
                   nullptr,
                   &sample_clamp_range),
      PRM_Template(PRM_ORD, 1, &pixel_filter_name, &pixel_filter_default, &pixel_filter_menu),
      PRM_Template(PRM_FLT,
                   1,
                   &pixel_filter_width_name,
                   &pixel_filter_width_default,
                   nullptr,
                   &pixel_filter_width_range),
      PRM_Template(PRM_INT, 1, &seed_name, &seed_default, nullptr, &seed_range),
      PRM_Template(PRM_TOGGLE, 1, &use_light_tree_name, &use_light_tree_default),
      theRopTemplates[ROP_TPRERENDER_TPLATE],
      theRopTemplates[ROP_PRERENDER_TPLATE],
      theRopTemplates[ROP_LPRERENDER_TPLATE],
      theRopTemplates[ROP_TPREFRAME_TPLATE],
      theRopTemplates[ROP_PREFRAME_TPLATE],
      theRopTemplates[ROP_LPREFRAME_TPLATE],
      theRopTemplates[ROP_TPOSTFRAME_TPLATE],
      theRopTemplates[ROP_POSTFRAME_TPLATE],
      theRopTemplates[ROP_LPOSTFRAME_TPLATE],
      theRopTemplates[ROP_TPOSTRENDER_TPLATE],
      theRopTemplates[ROP_POSTRENDER_TPLATE],
      theRopTemplates[ROP_LPOSTRENDER_TPLATE],
      PRM_Template(PRM_ORD, 1, &device_type_name, PRMzeroDefaults, &device_type_menu),
      PRM_Template(PRM_STRING, 1, &device_id_name, &device_id_default, &device_id_menu),
      PRM_Template(PRM_TOGGLE, 1, &motion_blur_name, &motion_blur_default),
      PRM_Template(PRM_FLT,
                   1,
                   &shutter_open_name,
                   &shutter_open_default,
                   nullptr,
                   &shutter_open_range,
                   nullptr,
                   nullptr,
                   1,
                   nullptr,
                   &motion_blur_disabled),
      PRM_Template(PRM_FLT,
                   1,
                   &shutter_close_name,
                   &shutter_close_default,
                   nullptr,
                   &shutter_close_range,
                   nullptr,
                   nullptr,
                   1,
                   nullptr,
                   &motion_blur_disabled),
      PRM_Template(PRM_INT,
                   1,
                   &motion_samples_name,
                   &motion_samples_default,
                   nullptr,
                   &motion_samples_range,
                   nullptr,
                   nullptr,
                   1,
                   nullptr,
                   &motion_blur_disabled),
      PRM_Template(PRM_STRING, 1, &aovs_name, &aovs_default),
      PRM_Template(PRM_STRING,
                   1,
                   &aov_outputs_name,
                   &aov_outputs_default,
                   nullptr,
                   nullptr,
                   nullptr,
                   &PRM_SpareData::stringEditor),
      PRM_Template(PRM_FLT, 1, &mist_start_name, &mist_start_default, nullptr, &mist_start_range),
      PRM_Template(PRM_FLT, 1, &mist_depth_name, &mist_depth_default, nullptr, &mist_depth_range),
      PRM_Template(
          PRM_FLT, 1, &mist_falloff_name, &mist_falloff_default, nullptr, &mist_falloff_range),
      PRM_Template(PRM_STRING, 1, &ipr_display_aov_name, &ipr_display_aov_default),
      PRM_Template(PRM_TOGGLE, 1, &ipr_region_enable_name, PRMzeroDefaults),
      PRM_Template(PRM_INT, 1, &ipr_region_x_name, &ipr_region_defaults[0]),
      PRM_Template(PRM_INT, 1, &ipr_region_y_name, &ipr_region_defaults[1]),
      PRM_Template(PRM_INT, 1, &ipr_region_width_name, &ipr_region_defaults[2]),
      PRM_Template(PRM_INT, 1, &ipr_region_height_name, &ipr_region_defaults[3]),
      PRM_Template(PRM_CALLBACK,
                   1,
                   &ipr_start_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   CyclesRopNode::ipr_action_callback),
      PRM_Template(PRM_CALLBACK,
                   1,
                   &ipr_refresh_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   CyclesRopNode::ipr_action_callback),
      PRM_Template(PRM_CALLBACK,
                   1,
                   &ipr_pause_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   CyclesRopNode::ipr_action_callback),
      PRM_Template(PRM_CALLBACK,
                   1,
                   &ipr_resume_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   CyclesRopNode::ipr_action_callback),
      PRM_Template(PRM_CALLBACK,
                   1,
                   &ipr_cancel_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   CyclesRopNode::ipr_action_callback),
      PRM_Template(PRM_CALLBACK,
                   1,
                   &ipr_restart_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   CyclesRopNode::ipr_action_callback),
      PRM_Template(PRM_CALLBACK,
                   1,
                   &ipr_update_name,
                   nullptr,
                   nullptr,
                   nullptr,
                   CyclesRopNode::ipr_action_callback),
      PRM_Template(PRM_ORD, 1, &ipr_update_kind_name, PRMzeroDefaults, &ipr_update_kind_menu),
      /* A viewing preference, not a readback: it belongs beside the IPR controls the artist
       * drives, which is why it sits here rather than among the status strings below. */
      PRM_Template(PRM_TOGGLE, 1, &ipr_hud_name, PRMoneDefaults),
      PRM_Template(PRM_STRING, 1, &active_device_type_name, &active_device_default),
      PRM_Template(PRM_STRING, 1, &active_device_id_name, &active_device_default),
      PRM_Template(PRM_STRING, 1, &active_device_description_name, &active_device_default),
      PRM_Template(PRM_INT, 1, &active_light_count_name, PRMzeroDefaults),
      PRM_Template(PRM_STRING, 1, &ipr_state_name, &ipr_readback_default),
      PRM_Template(PRM_FLT,
                   1,
                   &ipr_progress_fraction_name,
                   &ipr_progress_fraction_default),
      PRM_Template(PRM_STRING, 1, &ipr_session_id_name, &ipr_readback_default),
      PRM_Template(PRM_INT, 1, &ipr_update_count_name, PRMzeroDefaults),
      PRM_Template(PRM_INT, 1, &ipr_restart_count_name, PRMzeroDefaults),
      PRM_Template(PRM_INT, 1, &ipr_tile_updates_name, PRMzeroDefaults),
      PRM_Template(PRM_STRING, 1, &ipr_last_update_kind_name, &ipr_readback_default),
      PRM_Template(PRM_STRING, 1, &ipr_status_name, &ipr_readback_default),
      PRM_Template(PRM_STRING, 1, &ipr_error_name, &ipr_readback_default),
      PRM_Template(PRM_STRING, 1, &ipr_color_state_name, &ipr_readback_default),
      PRM_Template(PRM_STRING, 1, &ipr_color_error_name, &ipr_readback_default),
      PRM_Template(),
  };
  /* Setup and Target are the artist-facing owners of scene, device, quality, AOV, and IPR
   * controls. Keep every native ROP token for saved-scene compatibility and internal callbacks,
   * but hide those parameters so the ROP presents only Houdini's standard final-render execution
   * controls. Renderer status remains visible on the linked Setup surface. */
  static const bool internal_controls_hidden = []() {
    for (PRM_Template *parameter = templates; parameter->getType() != PRM_LIST_TERMINATOR;
         ++parameter)
    {
      parameter->setInvisible(true);
    }
    return true;
  }();
  (void)internal_controls_hidden;
  return templates;
}

std::string string_parameter(CyclesRopNode &node, const char *name, const fpreal time)
{
  UT_String value;
  node.evalString(value, name, 0, time);
  return value.toStdString();
}

std::string canonical_aov_token(std::string value)
{
  std::transform(value.begin(), value.end(), value.begin(), [](const unsigned char character) {
    return static_cast<char>(std::tolower(character));
  });
  return value;
}

/* The per-AOV output contract is one record per line, five pipe-separated fields:
 *
 *   <aov>|<bit_depth>|<compression>|<separate_file>|<output_path>
 *
 * Lines are the record separator rather than whitespace because an output path routinely
 * contains spaces on Windows. Blank lines are ignored so the parm can be laid out readably.
 * Empty bit depth or compression fields mean "inherit the render-wide setting"; the snapshot
 * validates the tokens themselves, so this function only has to refuse a record it cannot
 * unambiguously read. */
std::vector<AovOutputSnapshot> parse_aov_outputs(const std::string &value)
{
  std::vector<AovOutputSnapshot> outputs;
  std::istringstream lines(value);
  for (std::string line; std::getline(lines, line);) {
    /* Tolerate CRLF and stray indentation: a parm edited by hand and one written by the HDA both
     * have to land in the same place. */
    const size_t first = line.find_first_not_of(" \t\r");
    if (first == std::string::npos) {
      continue;
    }
    line = line.substr(first, line.find_last_not_of(" \t\r") - first + 1);

    std::vector<std::string> fields;
    size_t start = 0;
    while (true) {
      const size_t separator = line.find('|', start);
      if (separator == std::string::npos) {
        fields.push_back(line.substr(start));
        break;
      }
      fields.push_back(line.substr(start, separator - start));
      start = separator + 1;
    }
    if (fields.size() != 5) {
      throw std::invalid_argument(
          "Direct Cycles per-AOV output record needs five '|' separated fields "
          "(aov|bit_depth|compression|separate_file|output_path), got: " +
          line);
    }

    AovOutputSnapshot output;
    output.aov = canonical_aov_token(std::move(fields[0]));
    output.bit_depth = canonical_aov_token(std::move(fields[1]));
    output.compression = canonical_aov_token(std::move(fields[2]));
    const std::string &separate_file = fields[3];
    if (separate_file != "0" && separate_file != "1" && !separate_file.empty()) {
      throw std::invalid_argument(
          "Direct Cycles per-AOV separate layer flag must be 0 or 1, got: " + separate_file);
    }
    output.separate_file = separate_file == "1";
    output.output_path = fields[4];
    outputs.push_back(std::move(output));
  }
  return outputs;
}

HoudiniSceneExtractionRequest extraction_request(CyclesRopNode &node, const fpreal time)
{
  HoudiniSceneExtractionRequest request;
  request.source_object_path = string_parameter(node, "source_obj", time);
  std::istringstream source_objects(string_parameter(node, "source_objs", time));
  for (std::string source_path; source_objects >> source_path;) {
    request.source_object_paths.push_back(source_path);
  }
  request.camera_path = string_parameter(node, "camera", time);
  request.use_depth_of_field = node.evalInt("use_dof", 0, time) != 0;
  std::istringstream lights(string_parameter(node, "lights", time));
  for (std::string light_path; lights >> light_path;) {
    request.light_paths.push_back(light_path);
  }
  request.light_path = string_parameter(node, "light", time);
  request.environment_path = string_parameter(node, "environment", time);
  request.material_path = string_parameter(node, "material", time);
  request.output_path = string_parameter(node, "output", time);
  request.exr_compression = string_parameter(node, "exr_compression", time);
  request.width = node.evalInt("resolution", 0, time);
  request.height = node.evalInt("resolution", 1, time);
  request.samples = node.evalInt("samples", 0, time);
  request.time_limit = node.evalFloat("time_limit", 0, time);
  request.use_adaptive_sampling = node.evalInt("use_adaptive_sampling", 0, time) != 0;
  request.adaptive_threshold = node.evalFloat("adaptive_threshold", 0, time);
  request.adaptive_min_samples = node.evalInt("adaptive_min_samples", 0, time);
  request.max_bounces = node.evalInt("max_bounces", 0, time);
  request.max_diffuse_bounces = node.evalInt("max_diffuse_bounces", 0, time);
  request.max_glossy_bounces = node.evalInt("max_glossy_bounces", 0, time);
  request.max_transmission_bounces = node.evalInt("max_transmission_bounces", 0, time);
  request.max_volume_bounces = node.evalInt("max_volume_bounces", 0, time);
  request.transparent_max_bounces = node.evalInt("transparent_max_bounces", 0, time);
  request.volume_step_rate = static_cast<float>(node.evalFloat("volume_step_rate", 0, time));
  request.volume_max_steps = node.evalInt("volume_max_steps", 0, time);
  request.use_denoise = node.evalInt("use_denoise", 0, time) != 0;
  request.exposure = std::exp2(static_cast<float>(node.evalFloat("exposure", 0, time)));
  request.transparent_background = node.evalInt("transparent_background", 0, time) != 0;
  request.sample_clamp_direct = static_cast<float>(node.evalFloat("sample_clamp_direct", 0, time));
  request.sample_clamp_indirect = static_cast<float>(
      node.evalFloat("sample_clamp_indirect", 0, time));
  request.pixel_filter = string_parameter(node, "pixel_filter", time);
  request.pixel_filter_width = static_cast<float>(node.evalFloat("pixel_filter_width", 0, time));
  request.seed = node.evalInt("seed", 0, time);
  request.use_light_tree = node.evalInt("use_light_tree", 0, time) != 0;
  request.motion_blur = node.evalInt("motion_blur", 0, time) != 0;
  request.shutter_open = node.evalFloat("shutter_open", 0, time);
  request.shutter_close = node.evalFloat("shutter_close", 0, time);
  request.motion_samples = node.evalInt("motion_samples", 0, time);
  request.mist_start = static_cast<float>(node.evalFloat("mist_start", 0, time));
  request.mist_depth = static_cast<float>(node.evalFloat("mist_depth", 0, time));
  request.mist_falloff = static_cast<float>(node.evalFloat("mist_falloff", 0, time));
  std::istringstream aov_stream(string_parameter(node, "aovs", time));
  request.aovs.clear();
  for (std::string aov; aov_stream >> aov;) {
    request.aovs.push_back(canonical_aov_token(std::move(aov)));
  }
  request.aov_outputs = parse_aov_outputs(string_parameter(node, "aov_outputs", time));
  return request;
}

HoudiniSceneSnapshot extract_ipr_snapshot(CyclesRopNode &node,
                                          const fpreal time,
                                          const bool allow_missing_sources = false)
{
  /* This function runs only from a PRM callback on Houdini's main thread. The resulting value
   * snapshot is passed to the controller; Cycles render threads never evaluate a parm or OP. */
  HoudiniSceneExtractionRequest request = extraction_request(node, time);
  request.allow_missing_source_objects = allow_missing_sources;
  request.respect_display_visibility = true;
  HoudiniSceneSnapshot snapshot = extract_houdini_scene(request, static_cast<double>(time), nullptr);
  node.setInt("active_light_count", 0, time, static_cast<exint>(snapshot.lights.size()));
  snapshot.render.display_aov = canonical_aov_token(
      string_parameter(node, "ipr_display_aov", time));
  snapshot.render.region.enabled = node.evalInt("ipr_region_enable", 0, time) != 0;
  snapshot.render.region.x = node.evalInt("ipr_region_x", 0, time);
  snapshot.render.region.y = node.evalInt("ipr_region_y", 0, time);
  snapshot.render.region.width = node.evalInt("ipr_region_width", 0, time);
  snapshot.render.region.height = node.evalInt("ipr_region_height", 0, time);
  return snapshot;
}

std::vector<DirectSceneWatch> scene_watches(CyclesRopNode &node,
                                            const fpreal time,
                                            const HoudiniSceneSnapshot &snapshot)
{
  const HoudiniSceneExtractionRequest request = extraction_request(node, time);
  std::vector<DirectSceneWatch> watches;
  const auto add_watch = [&watches](const std::string &path, const DirectSceneDirtyKind kind) {
    if (!path.empty()) {
      watches.push_back({path, kind});
    }
  };
  const auto geometry_kind = static_cast<DirectSceneDirtyKind>(
      static_cast<uint32_t>(DirectSceneDirtyKind::Object) |
      static_cast<uint32_t>(DirectSceneDirtyKind::Geometry));
  watches.push_back({node.getFullPath().toStdString(),
                     DirectSceneDirtyKind::Topology,
                     {"source_obj", "source_objs", "camera", "material", "light", "lights", "environment"}});
  add_watch(request.source_object_path, geometry_kind);
  for (const std::string &path : request.source_object_paths) {
    add_watch(path, geometry_kind);
  }
  add_watch(request.camera_path, DirectSceneDirtyKind::Camera);
  add_watch(request.material_path, DirectSceneDirtyKind::Material);
  for (const MaterialSnapshot &material : snapshot.materials) {
    add_watch(material.source_path, DirectSceneDirtyKind::Material);
  }
  /* A material rendering grey is still watched, so turning it into a Cycles material updates
   * the viewport without a restart. */
  for (const std::string &path : snapshot.default_material_sources) {
    add_watch(path, DirectSceneDirtyKind::Material);
  }
  add_watch(request.light_path, DirectSceneDirtyKind::Light);
  for (const std::string &path : request.light_paths) {
    add_watch(path, DirectSceneDirtyKind::Light);
  }
  add_watch(request.environment_path, DirectSceneDirtyKind::Light);
  return watches;
}

DirectDeviceSelection requested_ipr_device(CyclesRopNode &node, const fpreal time)
{
  const DirectDeviceType type = node.evalInt("device_type", 0, time) == 0 ?
                                      DirectDeviceType::CUDA :
                                      DirectDeviceType::OPTIX;
  return {type, string_parameter(node, "device_id", time)};
}

IprUpdateKind selected_ipr_update_kind(CyclesRopNode &node, const fpreal time)
{
  switch (node.evalInt("ipr_update_kind", 0, time)) {
    case 0:
      return IprUpdateKind::Camera;
    case 1:
      return IprUpdateKind::Object;
    case 2:
      return IprUpdateKind::Light;
    case 3:
      return IprUpdateKind::Material;
    case 4:
      return IprUpdateKind::Geometry;
    case 5:
      return IprUpdateKind::Passes;
    case 6:
      return IprUpdateKind::Device;
    default:
      throw std::logic_error("Direct Cycles IPR update kind is invalid");
  }
}

const char *ipr_state_text(const BridgeState state)
{
  switch (state) {
    case BridgeState::Empty:
      return "empty";
    case BridgeState::Ready:
      return "ready";
    case BridgeState::Rendering:
      return "final_rendering";
    case BridgeState::IprRendering:
      return "rendering";
    case BridgeState::IprPaused:
      return "paused";
    case BridgeState::Failed:
      return "failed";
  }
  return "unknown";
}

}  // namespace

OP_Node *CyclesRopNode::constructor(OP_Network *network, const char *name, OP_Operator *entry)
{
  return new CyclesRopNode(network, name, entry);
}

OP_TemplatePair *CyclesRopNode::template_pair()
{
  static OP_TemplatePair *pair = nullptr;
  if (!pair) {
    pair = new OP_TemplatePair(ROP_Node::getROPbaseTemplate(),
                               new OP_TemplatePair(node_templates()));
  }
  return pair;
}

OP_VariablePair *CyclesRopNode::variable_pair()
{
  static OP_VariablePair *pair = nullptr;
  if (!pair) {
    pair = new OP_VariablePair(ROP_Node::myVariableList);
  }
  return pair;
}

CyclesRopNode::CyclesRopNode(OP_Network *network, const char *name, OP_Operator *entry)
    : ROP_Node(network, name, entry)
{
  flags().setTimeInterest(true);
  ipr_controller_ = std::make_shared<CyclesIprController>([] {
    return std::make_unique<HoudiniRenderBridge>(make_cycles_scene_session_adapter());
  });
}

bool CyclesRopNode::handleTimeChange(const fpreal /*time*/)
{
  if (scene_observer_) {
    scene_observer_->notify_time_changed();
  }
  return false;
}

CyclesRopNode::~CyclesRopNode()
{
  emit_direct_ipr_trace({0, 0, "rop_destruction", "begin"});
  /* Nothing else will ever correct this ROP's line on the overlay. */
  global_scene_viewer_hud_store().clear_render();
  try {
    stop_scene_observer();
    if (ipr_controller_) {
      ipr_controller_->shutdown();
    }
    if (bridge_) {
      bridge_->cancel();
      bridge_->wait();
    }
  }
  catch (...) {
    /* Destructors must not turn adapter shutdown errors into process termination. The normal
     * render and endRender paths report those errors through the ROP error manager. */
  }
}

int CyclesRopNode::ipr_action_callback(void *data,
                                        int,
                                        const fpreal time,
                                        const PRM_Template *template_parameter)
{
  UT_AutoDisableUndos disable_undos;
  CyclesRopNode *node = static_cast<CyclesRopNode *>(data);
  const std::string action = template_parameter ? template_parameter->getToken() : "";
  const bool starts_session = action == "ipr_start" || action == "ipr_restart";
  /* Refresh only re-reads status, so it clears nothing. The failed IPR action's
   * badge must survive the Setup's status poll, which presses ipr_refresh, and a
   * final-render error raised by renderFrame is not refresh's to erase either. */
  if (action != "ipr_refresh") {
    node->clearErrors();
    node->ipr_action_error_.clear();
    /* The badge this tracker remembers has just been wiped off the node, but the error
     * behind it can still be live -- pause and resume both succeed against a session whose
     * renderer already failed. Forget it so the next publish re-badges it. */
    node->status_error_badges_.forget();
    node->color_error_badges_.forget();
    node->material_warning_badges_.forget();
  }
  if (starts_session) {
    node->clear_active_device_status(time);
  }
  try {
    node->handle_ipr_action(action.c_str(), time);
  }
  catch (const std::exception &error) {
    node->ipr_action_error_ = error.what();
    if (starts_session && node->ipr_controller_) {
      try {
        node->ipr_controller_->cancel();
      }
      catch (...) {
        /* Preserve the original actionable Start/Restart error. */
      }
    }
    node->addError(ROP_RENDER_ERROR, error.what());
    node->publish_ipr_status(time);
    if (starts_session) {
      node->clear_active_device_status(time);
    }
    node->setString(error.what(), CH_STRING_LITERAL, "ipr_error", 0, time);
  }
  return 1;
}

void CyclesRopNode::handle_ipr_action(const char *action, const fpreal time)
{
  if (!ipr_controller_) {
    throw std::logic_error("Direct Cycles IPR controller is unavailable");
  }
  const std::string token = action ? action : "";
  emit_direct_ipr_trace({0, 0, "ipr_action", token.c_str()});
  if (token == "ipr_start") {
    stop_scene_observer();
    const HoudiniSceneSnapshot snapshot = extract_ipr_snapshot(*this, time);
    const DirectDeviceSelection requested = requested_ipr_device(*this, time);
    const auto sink =
        std::make_shared<HoudiniSceneViewerTileSink>(getFullPath().toStdString());
    const std::weak_ptr<CyclesIprController> controller = ipr_controller_;
    sink->set_camera_update_callback(
        [controller](const CameraSnapshot &camera, const int width, const int height) {
          if (const std::shared_ptr<CyclesIprController> active = controller.lock()) {
            active->enqueue_camera_update(camera, width, height);
          }
        });
    sink->set_camera_error_callback([controller](const std::string &error) {
      if (const std::shared_ptr<CyclesIprController> active = controller.lock()) {
        active->report_camera_error(error);
      }
    });
    ipr_controller_->start(snapshot,
                           requested,
                           enumerate_cycles_gpu_devices(),
                           sink,
                           [sink] { return sink->tile_update_count(); });
    default_material_sources_ = snapshot.default_material_sources;
    volume_field_notices_ = snapshot.volume_field_notices;
    start_scene_observer(time, snapshot);
  }
  else if (token == "ipr_pause") {
    ipr_controller_->pause();
  }
  else if (token == "ipr_resume") {
    ipr_controller_->resume();
  }
  else if (token == "ipr_cancel") {
    stop_scene_observer();
    ipr_controller_->cancel();
  }
  else if (token == "ipr_restart") {
    stop_scene_observer();
    const HoudiniSceneSnapshot snapshot = extract_ipr_snapshot(*this, time);
    const DirectDeviceSelection requested = requested_ipr_device(*this, time);
    const auto sink =
        std::make_shared<HoudiniSceneViewerTileSink>(getFullPath().toStdString());
    const std::weak_ptr<CyclesIprController> controller = ipr_controller_;
    sink->set_camera_update_callback(
        [controller](const CameraSnapshot &camera, const int width, const int height) {
          if (const std::shared_ptr<CyclesIprController> active = controller.lock()) {
            active->enqueue_camera_update(camera, width, height);
          }
        });
    sink->set_camera_error_callback([controller](const std::string &error) {
      if (const std::shared_ptr<CyclesIprController> active = controller.lock()) {
        active->report_camera_error(error);
      }
    });
    ipr_controller_->restart(snapshot,
                             requested,
                             enumerate_cycles_gpu_devices(),
                             sink,
                             [sink] { return sink->tile_update_count(); });
    default_material_sources_ = snapshot.default_material_sources;
    volume_field_notices_ = snapshot.volume_field_notices;
    start_scene_observer(time, snapshot);
  }
  else if (token == "ipr_update") {
    const HoudiniSceneSnapshot snapshot = extract_ipr_snapshot(*this, time);
    const IprUpdateKind kind = selected_ipr_update_kind(*this, time);
    ipr_controller_->update(snapshot, kind);
    default_material_sources_ = snapshot.default_material_sources;
    volume_field_notices_ = snapshot.volume_field_notices;
    last_ipr_scene_time_ = time;
    last_ipr_attempted_time_ = time;
  }
  else if (token == "ipr_refresh") {
    /* Houdini's playback callback does not fire for every programmatic frame change, and
     * headless sessions may not drain posted scene events. The regular status poll is a
     * main-thread boundary where a missed timeline change can be applied safely. */
    const fpreal current_time = OPgetDirector()->getTime();
    if (scene_observer_ && current_time != last_ipr_attempted_time_) {
      DirectSceneChangeBatch change;
      change.kinds = DirectSceneDirtyKind::Geometry;
      change.changed_paths.push_back("<timeline>");
      handle_automatic_scene_change(change);
    }
  }
  else {
    throw std::logic_error("Direct Cycles IPR action is invalid");
  }
  publish_ipr_status(time);
}

void CyclesRopNode::start_scene_observer(const fpreal time,
                                         const HoudiniSceneSnapshot &snapshot)
{
  last_ipr_scene_time_ = time;
  last_ipr_attempted_time_ = time;
  scene_observer_ = std::make_unique<DirectSceneChangeObserver>(
      scene_watches(*this, time, snapshot), [this](const DirectSceneChangeBatch &batch) {
        handle_automatic_scene_change(batch);
      });
}

void CyclesRopNode::stop_scene_observer()
{
  scene_observer_.reset();
}

void CyclesRopNode::handle_automatic_scene_change(const DirectSceneChangeBatch &batch)
{
  UT_AutoDisableUndos disable_undos;
  const fpreal time = OPgetDirector()->getTime();
  if (batch.changed_paths.size() == 1 && batch.changed_paths.front() == "<timeline>" &&
      time == last_ipr_scene_time_)
  {
    return;
  }
  last_ipr_attempted_time_ = time;
  try {
    const uint32_t kinds = static_cast<uint32_t>(batch.kinds);
    IprUpdateKind kind = IprUpdateKind::Camera;
    if (kinds & static_cast<uint32_t>(DirectSceneDirtyKind::Material)) {
      kind = IprUpdateKind::Material;
    }
    else if (kinds & static_cast<uint32_t>(DirectSceneDirtyKind::Light)) {
      kind = IprUpdateKind::Light;
    }
    else if (kinds & (static_cast<uint32_t>(DirectSceneDirtyKind::Object) |
                      static_cast<uint32_t>(DirectSceneDirtyKind::Geometry) |
                      static_cast<uint32_t>(DirectSceneDirtyKind::Topology)))
    {
      kind = IprUpdateKind::Geometry;
    }
    const HoudiniSceneSnapshot snapshot = extract_ipr_snapshot(*this, time, true);
    ipr_controller_->update(snapshot, kind);
    default_material_sources_ = snapshot.default_material_sources;
    volume_field_notices_ = snapshot.volume_field_notices;
    last_ipr_scene_time_ = time;
    if (scene_observer_) {
      scene_observer_->update_watches(scene_watches(*this, time, snapshot));
    }
    ipr_action_error_.clear();
    const std::string epoch = std::to_string(batch.epoch);
    emit_direct_ipr_trace({0, 0, "automatic_scene_update", epoch.c_str()});
  }
  catch (const std::exception &error) {
    ipr_action_error_ = error.what();
    addError(ROP_RENDER_ERROR, error.what());
    setString(error.what(), CH_STRING_LITERAL, "ipr_error", 0, time);
  }
  publish_ipr_status(time);
}

void CyclesRopNode::publish_ipr_status(const fpreal time)
{
  UT_AutoDisableUndos disable_undos;
  const IprControllerStatus status = ipr_controller_ ? ipr_controller_->status() :
                                                       IprControllerStatus{};
  setString(ipr_state_text(status.bridge.state), CH_STRING_LITERAL, "ipr_state", 0, time);
  setFloat("ipr_progress_fraction", 0, time, status.bridge.progress);
  const std::string session_id = std::to_string(status.bridge.session_identity);
  setString(session_id.c_str(), CH_STRING_LITERAL, "ipr_session_id", 0, time);
  setInt("ipr_update_count", 0, time, static_cast<exint>(status.update_count));
  setInt("ipr_restart_count", 0, time, static_cast<exint>(status.restart_count));
  setInt("ipr_tile_updates", 0, time, static_cast<exint>(status.tile_update_count));
  setString(status.last_update_kind.c_str(),
            CH_STRING_LITERAL,
            "ipr_last_update_kind",
            0,
            time);
  const bool session_active = status.bridge.state == BridgeState::IprRendering ||
                              status.bridge.state == BridgeState::IprPaused;
  /* A material swapped for the default grey is not an error -- the render is what the artist
   * asked for, minus that shader -- so the viewport status names it and the node carries a
   * warning. The status line lists a few; the badge lists them all. */
  std::string status_message = status.bridge.message;
  if (session_active && (!default_material_sources_.empty() || !volume_field_notices_.empty())) {
    if (!status_message.empty()) {
      status_message += " | ";
    }
    status_message += scene_material_notice(default_material_sources_, volume_field_notices_, 3);
  }
  const std::string material_warning =
      session_active ?
          scene_material_notice(default_material_sources_,
                                volume_field_notices_,
                                std::max(default_material_sources_.size(),
                                         volume_field_notices_.size())) :
          std::string();
  /* The node keeps every warning it was given, so once the list changes -- the artist fixed a
   * material, or the session stopped -- the old list would stay on the node beside the new one.
   * Wipe the node and forget every tracker so this publish re-posts only what is still live. */
  if (!material_warning_badges_.badged_error().empty() &&
      material_warning != material_warning_badges_.badged_error())
  {
    clearErrors();
    status_error_badges_.forget();
    color_error_badges_.forget();
    material_warning_badges_.forget();
    if (!ipr_action_error_.empty()) {
      addError(ROP_RENDER_ERROR, ipr_action_error_.c_str());
    }
    if (!final_render_error_.empty()) {
      addError(ROP_RENDER_ERROR, final_render_error_.c_str());
    }
    if (!final_material_warning_badges_.badged_error().empty()) {
      addWarning(ROP_MESSAGE, final_material_warning_badges_.badged_error().c_str());
    }
  }
  if (material_warning_badges_.observe(material_warning, std::string())) {
    addWarning(ROP_MESSAGE, material_warning.c_str());
  }
  setString(status_message.c_str(), CH_STRING_LITERAL, "ipr_status", 0, time);
  const std::string &effective_error =
      status.last_error.empty() ? ipr_action_error_ : status.last_error;
  setString(effective_error.c_str(), CH_STRING_LITERAL, "ipr_error", 0, time);
  /* A failure raised on the render worker reaches the ROP only through status.last_error,
   * so the node stayed unbadged while ipr_error told the truth. The tracker owns the badge
   * rules; addError is all that needs an HDK. */
  if (status_error_badges_.observe(status.last_error, ipr_action_error_)) {
    addError(ROP_RENDER_ERROR, status.last_error.c_str());
  }
  /* The display hook decides whether the viewer's OCIO transform could be built at all, and
   * until now said so only on the overlay and the trace channel. The overlay is a viewing
   * preference an artist can switch off and it is gone with the viewport; the trace channel
   * is off by default. These two readbacks put the same verdict on the status surface, so a
   * dropped transform is distinguishable from a working one without either. */
  const SceneViewerHudStatus hud_status = global_scene_viewer_hud_store().snapshot();
  setString(hud_status.color_status.c_str(), CH_STRING_LITERAL, "ipr_color_state", 0, time);
  setString(hud_status.color_error.c_str(), CH_STRING_LITERAL, "ipr_color_error", 0, time);
  /* A refused display transform is not a render failure -- the EXR the ROP writes never goes
   * through this path -- so it earns a warning badge rather than an error one. */
  if (color_error_badges_.observe(hud_status.color_error, std::string())) {
    addWarning(ROP_MESSAGE, hud_status.color_error.c_str());
  }
  /* Same status, second destination. A parameter on the Setup's status tab cannot be read
   * while the artist is watching the viewport, which is where every one of these values
   * describes something they are looking at. */
  std::string hud_device;
  if (status.bridge.state == BridgeState::IprRendering ||
      status.bridge.state == BridgeState::IprPaused)
  {
    hud_device = direct_device_type_name(status.bridge.device.type);
    if (!status.bridge.device.description.empty()) {
      hud_device += "  " + status.bridge.device.description;
    }
  }
  global_scene_viewer_hud_store().publish_render(evalInt("ipr_hud", 0, time) != 0,
                                                 ipr_state_text(status.bridge.state),
                                                 hud_device,
                                                 status.bridge.progress,
                                                 status.update_count,
                                                 status.tile_update_count,
                                                 status_message,
                                                 effective_error);
  if (status.bridge.state == BridgeState::IprRendering ||
      status.bridge.state == BridgeState::IprPaused)
  {
    setString(direct_device_type_name(status.bridge.device.type),
              CH_STRING_LITERAL,
              "active_device_type",
              0,
              time);
    setString(status.bridge.device.id.c_str(), CH_STRING_LITERAL, "active_device_id", 0, time);
    setString(status.bridge.device.description.c_str(),
              CH_STRING_LITERAL,
              "active_device_description",
              0,
              time);
  }
  else {
    clear_active_device_status(time);
  }
}

void CyclesRopNode::clear_active_device_status(const fpreal time)
{
  UT_AutoDisableUndos disable_undos;
  setString("", CH_STRING_LITERAL, "active_device_type", 0, time);
  setString("", CH_STRING_LITERAL, "active_device_id", 0, time);
  setString("", CH_STRING_LITERAL, "active_device_description", 0, time);
}

int CyclesRopNode::startRender(int, const fpreal start_time, const fpreal end_time)
{
  end_time_ = end_time;
  bridge_.reset();
  final_material_warning_badges_.forget();
  final_render_error_.clear();
  if (error() < UT_ERROR_ABORT) {
    executePreRenderScript(start_time);
  }
  return error() < UT_ERROR_ABORT;
}

ROP_RENDER_CODE CyclesRopNode::renderFrame(const fpreal time, UT_Interrupt *interrupt)
{
  UT_AutoInterrupt progress("Cycles direct GPU final render", interrupt);
  setString("", CH_STRING_LITERAL, "active_device_type", 0, time);
  setString("", CH_STRING_LITERAL, "active_device_id", 0, time);
  setString("", CH_STRING_LITERAL, "active_device_description", 0, time);
  setInt("active_light_count", 0, time, 0);
  if (progress.wasInterrupted(0)) {
    return ROP_ABORT_RENDER;
  }

  executePreFrameScript(time);
  try {
    const HoudiniSceneExtractionRequest request = extraction_request(*this, time);
    const HoudiniSceneSnapshot snapshot = extract_houdini_scene(
        request, static_cast<double>(time), interrupt);
    setInt("active_light_count", 0, time, static_cast<exint>(snapshot.lights.size()));
    /* Once per distinct list per render, not once per frame of a sequence. */
    const std::string material_warning = scene_material_notice(
        snapshot.default_material_sources,
        snapshot.volume_field_notices,
        std::max(snapshot.default_material_sources.size(), snapshot.volume_field_notices.size()));
    if (final_material_warning_badges_.observe(material_warning, std::string())) {
      addWarning(ROP_MESSAGE, material_warning.c_str());
    }
    if (progress.wasInterrupted(50)) {
      return ROP_ABORT_RENDER;
    }

    std::unique_ptr<CyclesSceneSessionAdapter> adapter = make_cycles_scene_session_adapter();
    NativeCyclesSceneSessionAdapter *native_adapter =
        dynamic_cast<NativeCyclesSceneSessionAdapter *>(adapter.get());
    bridge_ = std::make_unique<HoudiniRenderBridge>(std::move(adapter));
    const DirectDeviceType type = evalInt("device_type", 0, time) == 0 ? DirectDeviceType::CUDA :
                                                                         DirectDeviceType::OPTIX;
    const DirectDeviceSelection requested_device{type, string_parameter(*this, "device_id", time)};
    bridge_->create(snapshot, requested_device, enumerate_cycles_gpu_devices());
    const AvailableDevice active_device = bridge_->active_device();
    setString(direct_device_type_name(active_device.type),
              CH_STRING_LITERAL,
              "active_device_type",
              0,
              time);
    setString(active_device.id.c_str(), CH_STRING_LITERAL, "active_device_id", 0, time);
    setString(active_device.description.c_str(),
              CH_STRING_LITERAL,
              "active_device_description",
              0,
              time);
    const std::string device_report = std::string("Direct Cycles device: requested_type=") +
                                      direct_device_type_name(type) + " requested_id='" +
                                      requested_device.id + "' active_type=" +
                                      direct_device_type_name(active_device.type) +
                                      " active_id='" + active_device.id +
                                      "' active_description='" + active_device.description + "'";
    addMessage(ROP_MESSAGE, device_report.c_str());
    if (progress.wasInterrupted(65)) {
      bridge_->cancel();
      bridge_->wait();
      return ROP_ABORT_RENDER;
    }

    bridge_->render();
#ifdef CYCLES_HOUDINI_TESTING
    std::unique_ptr<ScopedTestInterrupt> test_interrupt;
    if (const int delay = test_interrupt_delay_milliseconds()) {
      test_interrupt = std::make_unique<ScopedTestInterrupt>(delay);
    }
#endif
    bool cancelled = false;
    if (native_adapter) {
      /* Poll the Session thread, not progress: adaptive sampling can finish a frame below its
       * sample count (a black frame converges early), leaving progress under 1 forever. */
      while (native_adapter->is_rendering() && !native_adapter->has_error()) {
        const float fraction = std::clamp(native_adapter->progress_fraction(), 0.0f, 1.0f);
        bool test_cancel_requested = false;
#ifdef CYCLES_HOUDINI_TESTING
        test_cancel_requested = test_interrupt && test_interrupt->fired();
#endif
        if (progress.wasInterrupted(65 + static_cast<int>(fraction * 35.0f)) ||
            test_cancel_requested)
        {
          bridge_->cancel();
          cancelled = true;
          break;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
      }
    }
    bridge_->wait();
    if (cancelled || progress.wasInterrupted(100)) {
      final_render_error_ = "Direct Cycles render cancelled by ROP interrupt";
      addError(ROP_RENDER_ERROR, final_render_error_.c_str());
      return ROP_ABORT_RENDER;
    }
  }
  catch (const std::exception &exception) {
    try {
      if (bridge_) {
        bridge_->cancel();
        bridge_->wait();
      }
    }
    catch (...) {
      /* Preserve the original actionable render error. */
    }
    final_render_error_ = exception.what();
    addError(ROP_RENDER_ERROR, exception.what());
    return ROP_ABORT_RENDER;
  }

  if (error() < UT_ERROR_ABORT) {
    executePostFrameScript(time);
  }
  return error() < UT_ERROR_ABORT ? ROP_CONTINUE_RENDER : ROP_ABORT_RENDER;
}

ROP_RENDER_CODE CyclesRopNode::endRender()
{
  try {
    if (bridge_) {
      bridge_->wait();
      bridge_.reset();
    }
  }
  catch (const std::exception &exception) {
    final_render_error_ = exception.what();
    addError(ROP_RENDER_ERROR, exception.what());
    return ROP_ABORT_RENDER;
  }
  if (error() < UT_ERROR_ABORT) {
    executePostRenderScript(end_time_);
  }
  return error() < UT_ERROR_ABORT ? ROP_CONTINUE_RENDER : ROP_ABORT_RENDER;
}

}  // namespace ccl::houdini

extern "C" void newDriverOperator(OP_OperatorTable *table)
{
  table->addOperator(new OP_Operator("cycles::rop::2.0",
                                     "Cycles Final Render",
                                     ccl::houdini::CyclesRopNode::constructor,
                                     ccl::houdini::CyclesRopNode::template_pair(),
                                     0,
                                     0,
                                     ccl::houdini::CyclesRopNode::variable_pair(),
                                     OP_FLAG_GENERATOR));
}
