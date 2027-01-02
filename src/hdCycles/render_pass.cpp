/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "cycles_bridge/interactive_policy.h"
#include <pxr/base/tf/getenv.h>
#include "render_pass.h"
#include "scene_sync_recovery.h"
#include "camera.h"
#include "mesh.h"
#include "material.h"
#include "curves.h"
#include "pointcloud.h"
#include "render_buffer.h"
#include "render_delegate.h"
#include "session.h"
#include "temporal_denoise.h"
#include "viewport_overlay.h"
#include "gsplat_peeling_policy.h"

#include "scene/camera.h"
#include "scene/bake.h"
#include "scene/integrator.h"
#include "scene/scene.h"

#include "session/session.h"

#include <pxr/imaging/hd/renderPassState.h>
#include <pxr/base/tf/stringUtils.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <string>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

void LogActiveDeviceLeaves(const DeviceInfo &info)
{
  if (info.type == DEVICE_MULTI) {
    for (const DeviceInfo &child : info.multi_devices) LogActiveDeviceLeaves(child);
    return;
  }
  std::fprintf(stderr, "HDCYCLES_ACTIVE_RENDER_DEVICE type=%s id=%s num=%d\n",
               Device::string_from_type(info.type).c_str(), info.id.c_str(), info.num);
}

void RenderPassDiag(const char *event, const char *details = nullptr)
{
  const char *diagFile = std::getenv("HDCYCLES_IPR_DISPLAY_DIAG_FILE");
  if (std::getenv("HDCYCLES_IPR_DISPLAY_DIAG") == nullptr && !diagFile) {
    return;
  }

  std::fprintf(stderr,
               "HDCYCLES_IPR_DISPLAY_DIAG event=%s%s%s\n",
               event,
               details ? " " : "",
               details ? details : "");
  std::fflush(stderr);

  if (diagFile) {
    if (FILE *file = std::fopen(diagFile, "a")) {
      std::fprintf(file,
                   "HDCYCLES_IPR_DISPLAY_DIAG event=%s%s%s\n",
                   event,
                   details ? " " : "",
                   details ? details : "");
      std::fclose(file);
    }
  }
}

void RenderPassDiagAovBinding(const size_t index, const HdRenderPassAovBinding &aovBinding)
{
  const char *diagFile = std::getenv("HDCYCLES_IPR_DISPLAY_DIAG_FILE");
  if (std::getenv("HDCYCLES_IPR_DISPLAY_DIAG") == nullptr && !diagFile) {
    return;
  }

  char details[1024];
  const int format = aovBinding.renderBuffer ? int(aovBinding.renderBuffer->GetFormat()) :
                                               int(HdFormatInvalid);
  std::snprintf(details,
                sizeof(details),
                "index=%zu name=%s buffer=%p format=%d settings=%zu",
                index,
                aovBinding.aovName.GetText(),
                static_cast<void *>(aovBinding.renderBuffer),
                format,
                aovBinding.aovSettings.size());
  RenderPassDiag("render_pass_aov_binding", details);

  for (const auto &setting : aovBinding.aovSettings) {
    const std::string value = TfStringify(setting.second);
    std::snprintf(details,
                  sizeof(details),
                  "index=%zu name=%s key=%s value=%s",
                  index,
                  aovBinding.aovName.GetText(),
                  setting.first.GetText(),
                  value.c_str());
    RenderPassDiag("render_pass_aov_setting", details);
  }
}

}  // namespace

HdCyclesRenderPass::HdCyclesRenderPass(HdRenderIndex *index,
                                       const HdRprimCollection &collection,
                                       HdCyclesSession *renderParam)
    : HdRenderPass(index, collection), _renderParam(renderParam)
{
  const auto *const renderDelegate = static_cast<const HdCyclesDelegate *>(
      GetRenderIndex()->GetRenderDelegate());
  _renderParam->ConfigureRenderDrivers(renderDelegate->GetHgi(),
                                       renderDelegate->IsDisplaySupported());
}

HdCyclesRenderPass::~HdCyclesRenderPass()
{
  const SessionLifecycleLock lifecycleLock(_renderParam);
  lifecycleLock.session->cancel(true);
}

bool HdCyclesRenderPass::IsConverged() const
{
  const SessionLifecycleLock lifecycleLock(_renderParam);
  if (lifecycleLock.session->progress.get_error()) {
    if (!_reportedRenderError) {
      std::fprintf(stderr, "HDCYCLES_RENDER_ERROR status=1 message=%s\n",
                   lifecycleLock.session->progress.get_error_message().c_str());
      std::fflush(stderr);
      TF_RUNTIME_ERROR("Cycles render failed: %s",
                       lifecycleLock.session->progress.get_error_message().c_str());
      _reportedRenderError = true;
    }
    // A terminal renderer error cannot produce converged AOV buffers. End the
    // Hydra task so the host can report the error instead of polling forever.
    return true;
  }
  _reportedRenderError = false;
  if (_renderParam->IsRenderingDeepProducts() || _navigationResolution.IsReduced()) return false;
  for (const HdRenderPassAovBinding &aovBinding : _renderParam->GetAovBindings()) {
    if (aovBinding.renderBuffer && !aovBinding.renderBuffer->IsConverged()) {
      return false;
    }
  }

  return true;
}

void HdCyclesRenderPass::ResetConverged()
{
  for (const HdRenderPassAovBinding &aovBinding : _renderParam->GetAovBindings()) {
    if (auto *const renderBuffer = static_cast<HdCyclesRenderBuffer *>(aovBinding.renderBuffer)) {
      renderBuffer->SetConverged(false);
    }
  }
}

void HdCyclesRenderPass::_Execute(const HdRenderPassStateSharedPtr &renderPassState,
                                  const TfTokenVector &renderTags)
{
  const SessionLifecycleLock lifecycleLock(_renderParam);
  Session *const session = lifecycleLock.session;
  const std::string sceneSyncError = _renderParam->sceneSyncErrors.FirstError();
  if (!sceneSyncError.empty()) {
    hdcycles::RefreshSceneSyncFailure(_renderParam->sceneSyncErrors, session->progress,
                                    session->device->have_error());
    return;
  }
  // A corrected graph can restart a deep batch too. Its initial wait precedes
  // Session::reset, so retire only our own resolved error here; preserve device,
  // checkpoint, output and cancellation failures.
  if (session->progress.get_error() &&
      _renderParam->sceneSyncErrors.Resolved(session->progress.get_error_message())) {
    session->wait();
    if (!hdcycles::ClearResolvedSceneSyncFailure(_renderParam->sceneSyncErrors, session->progress,
                                               session->device->have_error())) return;
  }
  // Device/provider failures stay fatal. A corrected algorithm selection owns
  // only its exact Progress error and matching automatic cancellation.
  if (session->progress.get_error()) {
    session->wait();
    session->recover_denoiser_selection_error();
  }
  const auto *const delegate = static_cast<const HdCyclesDelegate *>(GetRenderIndex()->GetRenderDelegate());
  const auto products = _renderParam->GetDeepProducts();
  const auto diagnoseDeepBatch = [&](const char *event) {
    const char *diagnostic = std::getenv("HDCYCLES_DEEP_DIAGNOSTICS");
    if (diagnostic && diagnostic[0] != '\0' && diagnostic[0] != '0') {
      std::fprintf(stderr, "HDCYCLES_DEEP_BATCH event=%s session=%p completed=%llu scene=%llu settings=%u\n",
          event, static_cast<void *>(_renderParam),
          static_cast<unsigned long long>(_renderParam->GetDeepBatchExecutionCount()),
          static_cast<unsigned long long>(_renderParam->GetSceneContentVersion()),
          delegate->GetRenderSettingsVersion());
      std::fflush(stderr);
    }
  };
  std::vector<HdRenderPassStateSharedPtr> states;
  std::vector<DeepRenderProduct> executionProducts;
  std::string batchIdentity;
  if (session->params.background) {
    /* Resolve inherited camera and film values before consulting the completion
     * cache. Active-pass framing changes do not increment settingsVersion. */
    for (const auto &product : products) {
      std::string error;
      auto state = MakeDeepProductPassState(product, GetRenderIndex(), renderPassState, error);
      if (!state) { session->progress.set_error(error); return; }
      auto execution = DeepProductForExecution(product, state->GetCamera()->GetId(), state->GetFraming());
      batchIdentity += DeepProductCheckpointKey(execution);
      executionProducts.push_back(std::move(execution));
      states.push_back(std::move(state));
    }
  }
  if (session->params.background && !products.empty() &&
      _renderParam->DeepProductsNeedRender(_renderParam->GetSceneContentVersion(),
                                          delegate->GetRenderSettingsVersion(), batchIdentity)) {
    diagnoseDeepBatch("execute");
    struct BatchGuard {
      HdCyclesSession *param;
      Session *session;
      bool autoTile;
      int pixelSize;
      BatchGuard(HdCyclesSession *p, Session *s)
          : param(p), session(s), autoTile(s->params.use_auto_tile), pixelSize(s->params.pixel_size)
      { param->SetRenderingDeepProducts(true); }
      ~BatchGuard()
      {
        session->params.use_auto_tile = autoTile;
        session->params.pixel_size = pixelSize;
        param->SetRenderingDeepProducts(false);
      }
    } guard(_renderParam, session);
    /* Native callbacks use the output/deep/AOV locks, never the lifecycle lock.
     * No scene mutex is held while waiting for completion. */
    session->wait();
    if (session->progress.get_cancel() || session->progress.get_error()) return;
    for (size_t i = 0; i < executionProducts.size(); ++i) {
      if (!_renderParam->ActivateDeepOutputLocked(executionProducts[i].output)) return;
      if (!_ExecuteSingle(states[i], renderTags, session, &executionProducts[i])) {
        if (!session->progress.get_error()) session->progress.set_error("Could not start a deep product render");
        return;
      }
      session->wait();
      if (session->progress.get_cancel() || session->progress.get_error()) return;
    }
    if (!_renderParam->ActivateDeepOutputLocked({})) return;
    // The final native pass must discard the deep film even when its Hydra
    // bindings, camera and raster happen to match the last capture.
    _resetPending = false;
    _renderParam->MarkDeepProductsRendered(_renderParam->GetSceneContentVersion(),
                                          delegate->GetRenderSettingsVersion(), batchIdentity);
    diagnoseDeepBatch("completed");
  }
  else if (session->params.background && !products.empty()) diagnoseDeepBatch("cached");
  _ExecuteSingle(renderPassState, renderTags, session, nullptr);
}

bool HdCyclesRenderPass::_ExecuteSingle(const HdRenderPassStateSharedPtr &renderPassState,
    const TfTokenVector & /*renderTags*/, Session *const session, const DeepRenderProduct *product)
{
  Scene *const scene = session->scene.get();
  auto *const renderDelegate = static_cast<HdCyclesDelegate *>(
      GetRenderIndex()->GetRenderDelegate());

  if (session->progress.get_cancel()) {
    return false;  // Something went wrong and cannot continue without recreating the session
  }

  const std::string sceneSyncError = _renderParam->sceneSyncErrors.FirstError();
  if (!sceneSyncError.empty()) {
    hdcycles::RefreshSceneSyncFailure(_renderParam->sceneSyncErrors, session->progress,
                                    session->device->have_error());
    return false;
  }

  const auto checkpointString = [renderDelegate](const char *name) {
    const VtValue value = renderDelegate->GetRenderSetting(TfToken(name));
    if (value.IsHolding<TfToken>()) {
      return value.UncheckedGet<TfToken>().GetString();
    }
    return VtValue::Cast<std::string>(value).GetWithDefault(std::string());
  };
  std::string checkpointFile = checkpointString("cycles:checkpoint_file");
  std::string checkpointIdentity = checkpointString("cycles:checkpoint_identity");
  std::string productCheckpointIdentity;
  if (product && !checkpointFile.empty()) {
    const std::string key = DeepProductCheckpointKey(*product);
    checkpointFile += ".deep-" + key;
    productCheckpointIdentity = "deep-product:" + key;
  }
  if (!_renderParam->PrepareCheckpoint(
          checkpointFile, checkpointIdentity,
          VtValue::Cast<bool>(renderDelegate->GetRenderSetting(TfToken("cycles:checkpoint_resume")))
              .GetWithDefault(false),
          VtValue::Cast<double>(renderDelegate->GetRenderSetting(TfToken("cycles:checkpoint_interval")))
              .GetWithDefault(60.0),
          VtValue::Cast<int>(renderDelegate->GetRenderSetting(TfToken("cycles:checkpoint_max_mb")))
              .GetWithDefault(8192), productCheckpointIdentity)) {
    return false;
  }

  // A diagnostic viewport can isolate one real Hydra binding without
  // changing the host's render pass state or allocating mock buffers.
  const auto &bindings = renderPassState->GetAovBindings();
  HdRenderPassAovBindingVector isolated;
  const bool isolateDepth = renderDelegate->IsDisplaySupported() &&
                            std::getenv("HDCYCLES_IPR_DISPLAY_DIAG_FILE") &&
                            TfGetenv("HDCYCLES_IPR_DIAG_AOV") == "depth";
  if (isolateDepth) {
    for (const auto &binding : bindings) {
      if (binding.aovName == HdAovTokens->depth) isolated.push_back(binding);
    }
  }
  const auto &aovBindings = isolateDepth ? isolated : bindings;
  const bool aovBindingsChanged =
      _renderParam->GetAovBindings() != aovBindings;
  bool displayAovChanged = false;
  if (aovBindingsChanged) {
    for (size_t index = 0; index < aovBindings.size(); ++index) {
      RenderPassDiagAovBinding(index, aovBindings[index]);
    }
  }
  if (renderDelegate->IsDisplaySupported()) {
    HdRenderPassAovBinding displayAovBinding;
    uint64_t selectedResourceRequestSerial = 0;
    const std::string requestedDisplayAov =
        VtValue::Cast<std::string>(
            renderDelegate->GetRenderSetting(HdCyclesRenderSettingsTokens->displayAov))
            .GetWithDefault(std::string("color"));
    HdRenderPassAovBinding requestedDisplayAovBinding;
    for (const HdRenderPassAovBinding &aovBinding : aovBindings) {
      auto *const renderBuffer = static_cast<HdCyclesRenderBuffer *>(aovBinding.renderBuffer);
      if (!renderBuffer) {
        continue;
      }
      const HdFormat format = renderBuffer->GetFormat();
      const HdFormat componentFormat = HdGetComponentFormat(format);
      const bool displayableFormat = componentFormat == HdFormatFloat16 ||
                                     componentFormat == HdFormatFloat32;
      if (!displayableFormat) {
        continue;
      }
      if (aovBinding.aovName.GetString() == requestedDisplayAov) {
        requestedDisplayAovBinding = aovBinding;
      }
      if (!displayAovBinding.renderBuffer && aovBinding.aovName == HdAovTokens->color) {
        displayAovBinding = aovBinding;
      }
      const uint64_t requestSerial = renderBuffer->GetResourceRequestSerial();
      if (requestSerial > selectedResourceRequestSerial) {
        displayAovBinding = aovBinding;
        selectedResourceRequestSerial = requestSerial;
      }
    }
    if (requestedDisplayAovBinding.renderBuffer) {
      displayAovBinding = requestedDisplayAovBinding;
    }
    {
      const thread_scoped_lock lock = _renderParam->LockDisplayAovBinding();
      displayAovChanged = _renderParam->GetDisplayAovBindingLocked().renderBuffer !=
                          displayAovBinding.renderBuffer;
    }
    if (displayAovChanged) {
      _displayAovResetPending = true;
      houdini_cycles::bridge::clear_inspection_resource(
          displayAovBinding, HdAovTokens->color, [](auto *buffer) {
        // Cycles writes only beauty directly into the display-driver Hgi
        // texture. Clear the newly selected inspection buffer's placeholder
        // resource once, then retain the display driver's published texture
        // across subsequent Hydra executes.
        static_cast<HdCyclesRenderBuffer *>(buffer)->SetResource(VtValue());
      });
      char details[256];
      std::snprintf(details,
                    sizeof(details),
                    "name=%s buffer=%p request_serial=%llu",
                    displayAovBinding.aovName.GetText(),
                    static_cast<void *>(displayAovBinding.renderBuffer),
                    static_cast<unsigned long long>(selectedResourceRequestSerial));
      RenderPassDiag("render_pass_display_aov_selected", details);
    }
    _renderParam->SetDisplayAovBinding(displayAovBinding);
  }

  if (scene->mutex.try_lock()) {
    // Camera synchronization may have preceded the temporal setting change.
    // Establish vector demand before applying the authoritative pass camera;
    // validate its resulting motion mode below, rather than stale scene state.
    SyncTemporalDenoisePass(scene);
    RenderPassDiag("render_pass_scene_lock_acquired");
    const unsigned int settingsVersion = renderDelegate->GetRenderSettingsVersion();
    const uint64_t sceneContentVersion = _renderParam->GetSceneContentVersion();

    // Update requested AOV bindings
    const BakeSettings bake = _renderParam->GetBakeSettings();
    if (aovBindingsChanged || _renderParam->denoiseAovsChanged.exchange(false) ||
        !_renderParam->GetAovBindingsError().empty() ||
        (settingsVersion != _lastSettingsVersion &&
         (!bake.object.empty() || scene->bake_manager->get_baking())) ||
        // Need to resync passes when denoising is enabled or disabled to update the pass mode
        (settingsVersion != _lastSettingsVersion && scene->integrator->use_denoise_is_modified()))
    {
      _renderParam->SyncAovBindings(aovBindings);

    }

    // A rejected expression must fail before reset() can clear the session error.
    if (!_renderParam->GetAovBindingsError().empty()) {
      session->progress.set_error(_renderParam->GetAovBindingsError());
      scene->mutex.unlock();
      return false;
    }
    if (!bake.object.empty() || scene->bake_manager->get_baking()) {
      SetBakeTarget(scene, bake);
      if (!bake.object.empty() && !scene->bake_manager->get_baking()) {
        _renderParam->session->progress.set_error("Cycles bake target is missing or invalid");
        scene->mutex.unlock();
        return false;
      }
    }

    // Update camera dimensions to the viewport size
#if PXR_VERSION >= 2102
    CameraUtilFraming framing = renderPassState->GetFraming();
    if (!framing.IsValid()) {
      const GfVec4f vp = renderPassState->GetViewport();
      const GfVec2i film = renderDelegate->GetRenderSetting(TfToken("resolution"))
                               .GetWithDefault(GfVec2i(0));
      const GfVec4f full(0, 0, 1, 1);
      const GfVec4f window = renderDelegate->GetRenderSetting(TfToken("dataWindowNDC"))
                                 .GetWithDefault(full);
      // husk supplies a lower-left viewport and separate full resolution.
      // CameraUtilFraming instead measures its data window from the top.
      if (window != full && film[0] > 0 && film[1] > 0) {
        framing = CameraUtilFraming(GfRange2f(GfVec2f(0), GfVec2f(film)),
                                    GfRect2i(GfVec2i(int(vp[0]), film[1] - int(vp[1] + vp[3])),
                                             int(vp[2]), int(vp[3])));
      }
      else {
        framing = CameraUtilFraming(GfRect2i(GfVec2i(0), int(vp[2]), int(vp[3])));
      }
    }

    houdini_cycles::bridge::set_projection_extent(*scene->camera, framing);
#else
    const GfVec4f vp = renderPassState->GetViewport();
    scene->camera->set_full_width(int(vp[2]));
    scene->camera->set_full_height(int(vp[3]));
#endif

    const auto *const camera = static_cast<const HdCyclesCamera *>(renderPassState->GetCamera());
    if (camera) {
      if (product) camera->ApplyCameraSettings(_renderParam, scene->camera,
          renderPassState->GetOverrideWindowPolicy(), product->pixelAspectRatio);
      else camera->ApplyCameraSettings(_renderParam, scene->camera);
    }
    else {
      HdCyclesCamera::ApplyCameraSettings(_renderParam,
                                          renderPassState->GetWorldToViewMatrix(),
                                          renderPassState->GetProjectionMatrix(),
                                          renderPassState->GetClipPlanes(),
                                          scene->camera);
    }

    const bool disableMotionBlur =
        (product && product->disableMotionBlur) ||
        renderDelegate->GetRenderSetting(TfToken("cycles:disable_motion_blur")).GetWithDefault(false);
    if (product && product->disableDepthOfField) scene->camera->set_aperturesize(0.0f);
    if (disableMotionBlur) {
      scene->camera->set_shuttertime(0.0f);
      scene->integrator->set_motion_blur(false);
    }

    // Settings and product overrides are now synchronized. Reject an unsupported
    // active traversal before reset() can clear the error or start() can render
    // a stochastic substitute for the requested sorted depth peeling.
    const bool peeling = renderDelegate->GetRenderSetting(
        TfToken("cycles:integrator:use_gsplat_peeling")).GetWithDefault(false);
    bool cpuEmbree = false;
#ifdef WITH_EMBREE
    cpuEmbree = scene->params.bvh_layout == BVH_LAYOUT_AUTO ||
                scene->params.bvh_layout == BVH_LAYOUT_EMBREE;
#endif
    std::string peelingError;
    bool softwareBvh2 = false;
#if defined(CCL_GSPLAT_PEEL_BVH2_VERSION) && CCL_GSPLAT_PEEL_BVH2_VERSION >= 1
    softwareBvh2 = true;
#endif
    if (peeling && !hdcycles::ValidateGsplatPeelingDevice(
                       session->device->info, cpuEmbree, peelingError, softwareBvh2)) {
      session->progress.set_error(peelingError);
      scene->mutex.unlock();
      return false;
    }

    std::string temporalError;
    if (!PrepareTemporalDenoise(session,
          VtValue::Cast<double>(renderDelegate->GetRenderSetting(TfToken("cycles:scene_frame")))
              .GetWithDefault(1.0),
          VtValue::Cast<int>(renderDelegate->GetRenderSetting(TfToken("cycles:denoising_history_id")))
              .GetWithDefault(0), temporalError)) {
      session->progress.set_error(temporalError);
      TF_RUNTIME_ERROR("%s", temporalError.c_str());
      scene->mutex.unlock();
      return false;
    }

    const std::string overlayAov = VtValue::Cast<std::string>(renderDelegate->GetRenderSetting(
        HdCyclesRenderSettingsTokens->displayAov)).GetWithDefault(std::string("color"));
    CaptureViewportWireframe(*GetRenderIndex(), renderPassState->GetWorldToViewMatrix(),
        renderPassState->GetProjectionMatrix(), sceneContentVersion,
        _renderParam->GetStageMetersPerUnit(), !session->params.background &&
        (overlayAov == "color" || overlayAov == "beauty") && renderDelegate->GetRenderSetting(
            TfToken("cycles:viewport:wireframe_overlay")).GetWithDefault(false),
        *_renderParam->GetViewportWireframeStore());

    // Hydra can sync mesh Rprims before camera Sprims, and unused cameras
    // may also sync. The pass's camera is the authoritative shutter.
    const double shutterOpen = camera && !disableMotionBlur ? camera->GetShutterOpen() : 0.0;
    const double shutterClose = camera && !disableMotionBlur ? camera->GetShutterClose() : 0.0;
    const bool shutterChanged = _renderParam->SetShutterInterval(shutterOpen, shutterClose);
    const uint64_t meshMotionVersion = _renderParam->GetMeshMotionVersion();
    // Meshes belong to the shared session: another pass may have changed their
    // base time since this pass last executed (beauty -> motion AOV -> beauty).
    const bool midpointChanged = _renderParam->SetMeshMidpointMode(
        scene->need_motion() == Scene::MOTION_BLUR);
    if (camera && std::getenv("HDCYCLES_IPR_DISPLAY_DIAG_FILE")) {
      char info[320];
      std::snprintf(info, sizeof(info), "pass=%p id=%s aperture=%g open=%g close=%g changed=%d",
                    static_cast<void *>(this), camera->GetId().GetText(),
                    scene->camera->get_aperturesize(), shutterOpen, shutterClose, int(shutterChanged));
      RenderPassDiag("active_lens", info);
    }
    if (shutterChanged || meshMotionVersion != _lastMeshMotionVersion ||
        midpointChanged) {
      HdRenderIndex *const index = GetRenderIndex();
      for (const SdfPath &id : index->GetRprimIds()) {
        if (const auto *mesh = dynamic_cast<const HdCyclesMesh *>(index->GetRprim(id))) {
          if (auto *delegate = index->GetSceneDelegateForRprim(id)) {
            mesh->RefreshMotionForShutter(delegate, shutterOpen, shutterClose, scene);
          }
        }
        else if (shutterChanged || midpointChanged) {
          auto *delegate = index->GetSceneDelegateForRprim(id);
          if (!delegate) continue;
          if (auto *curves = dynamic_cast<const HdCyclesCurves *>(index->GetRprim(id))) {
            curves->RefreshMotionForShutter(delegate, shutterOpen, shutterClose, scene);
            RenderPassDiag("curve_shutter_refresh", id.GetText());
          }
          else if (auto *points = dynamic_cast<const HdCyclesPoints *>(index->GetRprim(id))) {
            points->RefreshMotionForShutter(delegate, shutterOpen, shutterClose, scene);
            RenderPassDiag("point_shutter_refresh", id.GetText());
          }
        }
      }
      _lastMeshMotionVersion = meshMotionVersion;
    }

    BufferParams buffer_params;
#if PXR_VERSION >= 2102
    // Hydra's data window is a crop within the film, not overscan within
    // the allocation. Cycles measures film offsets from the lower left.
    buffer_params.full_x = framing.dataWindow.GetMinX() - int(framing.displayWindow.GetMin()[0]);
    buffer_params.full_y = int(framing.displayWindow.GetMax()[1]) - framing.dataWindow.GetMaxY() - 1;
    buffer_params.full_width = static_cast<int>(framing.displayWindow.GetSize()[0]);
    buffer_params.full_height = static_cast<int>(framing.displayWindow.GetSize()[1]);

    buffer_params.window_x = 0;
    buffer_params.window_y = 0;
    buffer_params.window_width = framing.dataWindow.GetWidth();
    buffer_params.window_height = framing.dataWindow.GetHeight();

    buffer_params.width = buffer_params.window_width;
    buffer_params.height = buffer_params.window_height;
#else
    buffer_params.width = static_cast<int>(vp[2]);
    buffer_params.height = static_cast<int>(vp[3]);
    buffer_params.full_width = buffer_params.width;
    buffer_params.full_height = buffer_params.height;
    buffer_params.window_width = buffer_params.width;
    buffer_params.window_height = buffer_params.height;
#endif

    bool navigationResolutionChanged = false;
    if (!session->params.background) {
      NavigationView view;
      std::copy_n(renderPassState->GetWorldToViewMatrix().GetArray(), 16, view.world_to_view.begin());
      std::copy_n(renderPassState->GetProjectionMatrix().GetArray(), 16, view.projection.begin());
      view.width = buffer_params.width;
      view.height = buffer_params.height;
      const auto now = std::chrono::duration_cast<std::chrono::milliseconds>(
          std::chrono::steady_clock::now().time_since_epoch()).count();
      const int base = renderDelegate->GetRenderSetting(TfToken("cycles:viewport:pixel_size")).GetWithDefault(1);
      int navigation = renderDelegate->GetRenderSetting(TfToken("cycles:viewport:navigation_pixel_size")).GetWithDefault(4);
      const std::string display = VtValue::Cast<std::string>(renderDelegate->GetRenderSetting(
          HdCyclesRenderSettingsTokens->displayAov)).GetWithDefault(std::string("color"));
      if (display != "color" && display != "beauty") navigation = 1;
      const int pixelSize = _navigationResolution.Update(view, now, base, navigation);
      navigationResolutionChanged = session->params.pixel_size != pixelSize;
      session->params.pixel_size = pixelSize;
    }

    const DeepOutput deep = _renderParam->GetDeepOutput();
    if (deep.slots > 0) {
      const bool cameraMatches = deep.cameraPath.empty() ||
                                 (camera && camera->GetId().GetString() == deep.cameraPath);
      const bool sizeMatches = (deep.resolution[0] <= 0 && deep.resolution[1] <= 0) ||
                               (deep.resolution[0] == buffer_params.full_width &&
                                deep.resolution[1] == buffer_params.full_height);
      const float width = float(buffer_params.full_width);
      const float height = float(buffer_params.full_height);
      const bool cropMatches = width > 0 && height > 0 &&
          std::abs(float(buffer_params.full_x) - deep.dataWindow[0] * width) <= 1.0f &&
          std::abs(float(buffer_params.full_y) - deep.dataWindow[1] * height) <= 1.0f &&
          std::abs(float(buffer_params.full_x + buffer_params.window_width) -
                   deep.dataWindow[2] * width) <= 1.0f &&
          std::abs(float(buffer_params.full_y + buffer_params.window_height) -
                   deep.dataWindow[3] * height) <= 1.0f;
      if (!cameraMatches || !sizeMatches || !cropMatches) {
        scene->mutex.unlock();
        session->progress.set_error("Cycles deep product camera, resolution, and crop must match the active render pass");
        return false;
      }
    }

    const bool bufferParamsChanged =
        !_hasBufferParams || buffer_params.modified(_lastBufferParams);
    const VtValue overrideSetting = renderDelegate->GetRenderSetting(
        TfToken("cycles:material_override"));
    std::string materialOverride;
    if (overrideSetting.IsHolding<std::string>()) {
      materialOverride = overrideSetting.UncheckedGet<std::string>();
    }
    else if (overrideSetting.IsHolding<TfToken>()) {
      materialOverride = overrideSetting.UncheckedGet<TfToken>().GetString();
    }
    else if (overrideSetting.IsHolding<SdfPath>()) {
      materialOverride = overrideSetting.UncheckedGet<SdfPath>().GetString();
    }
    Shader *overrideShader = nullptr;
    if (!materialOverride.empty() && materialOverride != "clay") {
      const SdfPath materialPath(materialOverride);
      if (materialPath.IsAbsolutePath() && materialPath.IsPrimPath()) {
        if (const auto *material = dynamic_cast<const HdCyclesMaterial *>(
                GetRenderIndex()->GetSprim(HdPrimTypeTokens->material, materialPath))) {
          overrideShader = material->GetCyclesShader();
        }
      }
      if (!overrideShader) {
        TF_WARN("HDCYCLES_MATERIAL_OVERRIDE_REJECTED material=%s: expected clay or an existing material prim",
                materialOverride.c_str());
      }
    }
    _renderParam->materialOverride.Apply(scene, materialOverride, overrideShader);
    const bool sceneNeedsReset = scene->need_reset();
    const bool resetInputsChanged = product || navigationResolutionChanged || aovBindingsChanged || _displayAovResetPending ||
                                    bufferParamsChanged ||
                                    settingsVersion != _lastSettingsVersion ||
                                    sceneContentVersion != _lastSceneContentVersion;
    bool displayPrewarmRequired = false;
    char resetDetails[256];
    std::snprintf(resetDetails,
                  sizeof(resetDetails),
                  "scene_reset=%d reset_pending=%d aov_changed=%d buffer_changed=%d "
                  "has_buffer=%d width=%d height=%d "
                  "window_width=%d window_height=%d full_width=%d full_height=%d",
                  int(sceneNeedsReset),
                  int(_resetPending),
                  int(aovBindingsChanged),
                  int(bufferParamsChanged),
                  int(_hasBufferParams),
                  buffer_params.width,
                  buffer_params.height,
                  buffer_params.window_width,
                  buffer_params.window_height,
                  buffer_params.full_width,
                  buffer_params.full_height);

    // Reset session if the session, scene, camera, AOV bindings or viewport layout changed
    if ((sceneNeedsReset && !_resetPending) || resetInputsChanged)
    {
      displayPrewarmRequired = true;
      RenderPassDiag("render_pass_reset_enqueued", resetDetails);
      _resetPending = true;
      _lastSettingsVersion = settingsVersion;
      _lastSceneContentVersion = sceneContentVersion;
      _lastBufferParams = buffer_params;
      _hasBufferParams = true;

      // Reset convergence state of all render buffers
      ResetConverged();

      _renderParam->SetDeepRasterWindow({buffer_params.full_x + buffer_params.window_x,
                                        buffer_params.full_y + buffer_params.window_y,
                                        buffer_params.window_width, buffer_params.window_height,
                                        buffer_params.full_width, buffer_params.full_height,
                                        framing.pixelAspectRatio});
      session->reset(session->params, buffer_params);
      _displayAovResetPending = false;
    }
    else if (!sceneNeedsReset) {
      _resetPending = false;
    }

    scene->mutex.unlock();

    // Display updates run on Cycles' render thread, which has no Houdini GL
    // context. Prime the shared context and PBO on Hydra's draw thread before
    // the first render update tries to write into them.
    if (displayPrewarmRequired && renderDelegate->IsDisplaySupported()) {
      RenderPassDiag("render_pass_display_prewarm");
      session->draw();
    }

    // Start Cycles render thread if not already running
    // Attest the resolved device only after scene settings/replacement and
    // validation, at dispatch. Constructor diagnostics can describe unused
    // provisional sessions and cannot establish which backend rendered.
    std::fprintf(stderr, "HDCYCLES_ACTIVE_RENDER backend=%s shading=%s\n",
                 Device::string_from_type(session->device->info.type).c_str(),
                 scene->params.shadingsystem == SHADINGSYSTEM_OSL ? "OSL" : "SVM");
    LogActiveDeviceLeaves(session->device->info);
    std::fprintf(stderr, "HDCYCLES_ACTIVE_RENDER_DEVICES_END\n");
    std::fflush(stderr);
    session->start();
  }
  else {
    RenderPassDiag("render_pass_scene_lock_unavailable");
    return false;
  }

  session->draw();
  return true;
}

void HdCyclesRenderPass::_MarkCollectionDirty() {}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
