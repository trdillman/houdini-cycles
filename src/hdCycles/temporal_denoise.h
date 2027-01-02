/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include "scene/film.h"
#include "scene/integrator.h"
#include "scene/pass.h"
#include "scene/scene.h"
#include "session/session.h"

#include <cmath>
#include <climits>
#include <string>

HDCYCLES_NAMESPACE_OPEN_SCOPE

// Called with the scene mutex held. Keep this hidden pass alive before geometry
// synchronization so Cycles requests actual previous/next transform samples.
inline void SyncTemporalDenoisePass(CCL_NS::Scene *scene)
{
  constexpr const char *name = "__hdcycles_temporal_motion";
  const bool enabled = scene->integrator->denoise_temporal;
  CCL_NS::Pass *owned = nullptr;
  for (CCL_NS::Pass *pass : scene->passes) {
    if (pass->get_name() == CCL_NS::ustring(name)) owned = pass;
  }
  if (enabled && !owned) {
    owned = scene->create_node<CCL_NS::Pass>();
    owned->set_name(CCL_NS::ustring(name));
    owned->set_type(CCL_NS::PASS_MOTION);
    owned->set_mode(CCL_NS::PassMode::NOISY);
    scene->film->tag_modified();
  }
  else if (!enabled && owned) {
    scene->delete_node(owned);
    scene->film->tag_modified();
  }
}

inline bool PrepareTemporalDenoise(CCL_NS::Session *session,
                                   double frame,
                                   int historyId,
                                   std::string &error)
{
  auto *integrator = session->scene->integrator;
  if (!integrator->denoise_temporal) return true;
  const auto &device = session->params.denoise_device;
#if CCL_SESSION_CHECKPOINT_VERSION < 2
  if (session->checkpoint_restore_cb || session->checkpoint_written_cb) {
    error = "Temporal denoiser history is not represented by the current checkpoint schema";
  }
  else
#endif
  if (!session->params.background || session->params.pixel_size != 1 ||
      session->params.use_auto_tile) {
    error = "Temporal denoising requires a full-resolution, single-tile final render";
  }
  else if (!integrator->get_use_denoise() ||
           integrator->get_denoiser_type() != CCL_NS::DENOISER_OPTIX ||
           device.type != CCL_NS::DEVICE_OPTIX ||
           !(device.denoisers & CCL_NS::DENOISER_OPTIX)) {
    error = "Temporal denoising requires the active OptiX denoiser; no spatial fallback is allowed";
  }
  else if (integrator->get_motion_blur()) {
    error = "Temporal denoising requires motion vectors with motion blur disabled";
  }
  else if (!std::isfinite(frame) || frame <= double(INT_MIN) || frame > double(INT_MAX) ||
           std::floor(frame) != frame || historyId < 0) {
    error = "Temporal denoising requires an integer frame and a non-negative history ID";
  }
  if (!error.empty()) return false;
  integrator->denoise_frame = int(frame);
  integrator->denoise_history_id = historyId;
  SyncTemporalDenoisePass(session->scene.get());
  return true;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
