#include "checkpoint_film_layout.h"
/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "session.h"
#include "instancer.h"
#include "material.h"
#include "output_driver.h"
#include "aov_denoise.h"
#include "aov_pass_cache.h"
#include "deep_output.h"
#include "temporal_denoise.h"
#include "cycles_houdini/render_checkpoint.h"
#ifdef WITH_HYDRA_DISPLAY_DRIVER
#  include "display_driver.h"
#endif
#include "scene/object.h"
#include "scene/film.h"
#include "scene/integrator.h"
#include "scene/shader.h"
// Have to include shader.h before background.h so that 'set_shader' uses the correct 'set'
// overload taking a 'Node *', rather than the one taking a 'bool'
#include "scene/background.h"
#include "scene/light.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "session/session.h"
#include "session/checkpoint.h"
#include "kernel/types.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cmath>
#include <iomanip>
#include <limits>
#include <locale>
#include <sstream>
#include <string>
#include <tuple>
#include <utility>

extern "C" const char HoudiniCyclesBuildIdentity[];

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

// Allocation identity, rather than a pointer which an allocator can reuse.
std::atomic<uint64_t> nextOwnedSessionGeneration{1};

const TfToken kEmissionAov("emission");
const TfToken kPositionAov("position");
const TfToken kVolumeAov("volume");
const TfToken kAoAov("ao");
const TfToken kDiffuseAov("diffuse");
const TfToken kGlossyAov("glossy");
const TfToken kTransmissionAov("transmission");
const TfToken kDiffuseColorAov("diffuse_color");
const TfToken kGlossyColorAov("glossy_color");
const TfToken kTransmissionColorAov("transmission_color");
const TfToken kDiffuseDirectAov("diffuse_direct");
const TfToken kDiffuseIndirectAov("diffuse_indirect");
const TfToken kGlossyDirectAov("glossy_direct");
const TfToken kGlossyIndirectAov("glossy_indirect");
const TfToken kTransmissionDirectAov("transmission_direct");
const TfToken kTransmissionIndirectAov("transmission_indirect");
const TfToken kRoughnessAov("roughness");
const TfToken kSampleCountAov("sample_count");
const TfToken kMotionAov("motion");
const TfToken kVolumeDirectAov("volume_direct");
const TfToken kVolumeIndirectAov("volume_indirect");
const TfToken kUvAov("uv");
const TfToken kBackgroundAov("background");
const TfToken kMistAov("mist");
const TfToken kAlphaAov("alpha");
const TfToken kCryptomatteObjectAov("cryptomatte_object");
const TfToken kCryptomatteObject01Aov("cryptomatte_object01");
const TfToken kCryptomatteMaterialAov("cryptomatte_material");
const TfToken kCryptomatteMaterial01Aov("cryptomatte_material01");
const TfToken kCryptomatteAssetAov("cryptomatte_asset");
const TfToken kCryptomatteAsset01Aov("cryptomatte_asset01");

const std::unordered_map<TfToken, PassType, TfToken::HashFunctor> kAovToPass = {
    {HdAovTokens->color, PASS_COMBINED},
    {HdAovTokens->depth, PASS_DEPTH},
    {HdAovTokens->normal, PASS_NORMAL},
    {kEmissionAov, PASS_EMISSION},
    {kPositionAov, PASS_POSITION},
    {kVolumeAov, PASS_VOLUME},
    {kAoAov, PASS_AO},
    {kDiffuseAov, PASS_DIFFUSE},
    {kGlossyAov, PASS_GLOSSY},
    {kTransmissionAov, PASS_TRANSMISSION},
    {kDiffuseColorAov, PASS_DIFFUSE_COLOR},
    {kGlossyColorAov, PASS_GLOSSY_COLOR},
    {kTransmissionColorAov, PASS_TRANSMISSION_COLOR},
    {kDiffuseDirectAov, PASS_DIFFUSE_DIRECT},
    {kDiffuseIndirectAov, PASS_DIFFUSE_INDIRECT},
    {kGlossyDirectAov, PASS_GLOSSY_DIRECT},
    {kGlossyIndirectAov, PASS_GLOSSY_INDIRECT},
    {kTransmissionDirectAov, PASS_TRANSMISSION_DIRECT},
    {kTransmissionIndirectAov, PASS_TRANSMISSION_INDIRECT},
    {kRoughnessAov, PASS_ROUGHNESS},
    {kSampleCountAov, PASS_SAMPLE_COUNT},
    {kMotionAov, PASS_MOTION},
    {kVolumeDirectAov, PASS_VOLUME_DIRECT},
    {kVolumeIndirectAov, PASS_VOLUME_INDIRECT},
    {kUvAov, PASS_UV},
    {kBackgroundAov, PASS_BACKGROUND},
    {kMistAov, PASS_MIST},
    {kAlphaAov, PASS_COMBINED},
    {kCryptomatteObjectAov, PASS_CRYPTOMATTE},
    {kCryptomatteObject01Aov, PASS_CRYPTOMATTE},
    {kCryptomatteMaterialAov, PASS_CRYPTOMATTE},
    {kCryptomatteMaterial01Aov, PASS_CRYPTOMATTE},
    {kCryptomatteAssetAov, PASS_CRYPTOMATTE},
    {kCryptomatteAsset01Aov, PASS_CRYPTOMATTE},
    {HdAovTokens->primId, PASS_OBJECT_ID},
    {HdAovTokens->instanceId, PASS_AOV_VALUE},
    {HdAovTokens->elementId, PASS_AOV_VALUE},
};

bool ParseKarmaLpe(const std::string &rawExpr, CyclesPassMapping &out)
{
  const LpeReading reading = lpe_read(rawExpr);
  out = CyclesPassMapping{};
  out.isLpe = true;
  out.type = reading.type;
  out.mode = PassMode::NOISY;
  out.lpe = reading.lpe;
  out.unoccluded = reading.unoccluded;
  out.lpeHoldout = reading.holdout;
  out.lpeNegated = reading.negated;
  return true;
}

bool DeviceContainsGpu(const DeviceInfo &info)
{
  if (info.type != DEVICE_CPU && info.type != DEVICE_MULTI && info.type != DEVICE_NONE) {
    return true;
  }
  for (const DeviceInfo &sub : info.multi_devices) {
    if (DeviceContainsGpu(sub)) {
      return true;
    }
  }
  return false;
}

bool ParseEnvBool(const char *name, bool &outValue)
{
  const char *raw = std::getenv(name);
  if (raw == nullptr || raw[0] == '\0') {
    return false;
  }
  std::string lower(raw);
  std::transform(lower.begin(), lower.end(), lower.begin(), [](unsigned char ch) {
    return static_cast<char>(std::tolower(ch));
  });
  if (lower == "1" || lower == "true" || lower == "yes" || lower == "on") {
    outValue = true;
    return true;
  }
  if (lower == "0" || lower == "false" || lower == "no" || lower == "off") {
    outValue = false;
    return true;
  }
  return false;
}

}  // namespace

bool ResolveCyclesPassMapping(const TfToken &aovName, CyclesPassMapping &out)
{
  const std::string &nameStr = aovName.GetString();
  if (nameStr.rfind("lpe:", 0) == 0) {
    return ParseKarmaLpe(nameStr.substr(4), out);
  }
  constexpr size_t lightgroupPrefixSize = sizeof("lightgroup:") - 1;
  if (nameStr.size() >= lightgroupPrefixSize &&
      std::equal(nameStr.begin(), nameStr.begin() + lightgroupPrefixSize, "lightgroup:",
                 [](unsigned char actual, char expected) { return std::tolower(actual) == expected; })) {
    out = CyclesPassMapping{};
    out.type = PASS_COMBINED;
    out.mode = PassMode::NOISY;
    out.isLightgroup = true;
    // Labels are case-sensitive, and may contain spaces or punctuation.
    out.lightgroup = nameStr.substr(lightgroupPrefixSize);
    return true;
  }

  const auto it = kAovToPass.find(aovName);
  if (it == kAovToPass.end()) {
    return false;
  }

  out = CyclesPassMapping{};
  out.type = it->second;
  out.mode = (out.type == PASS_SAMPLE_COUNT || out.type == PASS_CRYPTOMATTE) ?
                 PassMode::NOISY :
                 PassMode::DENOISED;
  out.includeAlbedo = (out.type == PASS_DIFFUSE || out.type == PASS_GLOSSY ||
                       out.type == PASS_TRANSMISSION);
  return true;
}

bool ResolveAovBindingPassMapping(const HdRenderPassAovBinding &aovBinding,
                                  CyclesPassMapping &out)
{
  const auto extractString = [](const VtValue &value, std::string &text) {
    if (value.IsHolding<std::string>()) {
      text = value.UncheckedGet<std::string>();
      return true;
    }
    if (value.IsHolding<TfToken>()) {
      text = value.UncheckedGet<TfToken>().GetString();
      return true;
    }
    return false;
  };
  std::string sourceName, sourceType;
  const auto source = aovBinding.aovSettings.find(TfToken("sourceName"));
  const auto type = aovBinding.aovSettings.find(TfToken("sourceType"));
  if (type != aovBinding.aovSettings.end()) {
    extractString(type->second, sourceType);
  }
  // Authored sources take precedence, including a RenderVar named "color" or "alpha".
  if (source != aovBinding.aovSettings.end() && extractString(source->second, sourceName)) {
    if (sourceType == "lpe") {
      return ParseKarmaLpe(sourceName.rfind("lpe:", 0) == 0 ? sourceName.substr(4) : sourceName, out);
    }
    return ResolveCyclesPassMapping(TfToken(sourceName), out);
  }
  if (sourceType == "lpe") {
    return ParseKarmaLpe("", out);  // Validation reports the missing expression.
  }
  return ResolveCyclesPassMapping(aovBinding.aovName, out);
}

bool HdCyclesSession::SetDenoiseAovs(std::vector<std::string> names)
{
  const thread_scoped_lock lock(_aovSourcesMutex);
  if (_denoiseAovs == names) return false;
  _denoiseAovs = std::move(names);
  denoiseAovsChanged = true;
  return true;
}

std::vector<std::string> HdCyclesSession::GetDenoiseAovs() const
{
  const thread_scoped_lock lock(_aovSourcesMutex);
  return _denoiseAovs;
}

std::string HdCyclesSession::GetAovPassName(const std::string &name) const
{
  const thread_scoped_lock lock(_aovSourcesMutex);
  const auto it = _aovPassNames.find(name);
  return it == _aovPassNames.end() ? name : it->second;
}

SceneLock::SceneLock(const HdRenderParam *renderParam)
    : scene(nullptr),
      renderSession(static_cast<const HdCyclesSession *>(renderParam)),
      sessionLock(renderSession->_sessionMutex),
      sceneLock((scene = renderSession->session->scene.get())->mutex)
{
}

SceneLock::~SceneLock() = default;

SessionLifecycleLock::SessionLifecycleLock(const HdRenderParam *renderParam)
    : session(nullptr),
      renderSession(static_cast<const HdCyclesSession *>(renderParam)),
      sessionLock(renderSession->_sessionMutex)
{
  session = renderSession->session;
}

SessionLifecycleLock::~SessionLifecycleLock() = default;

HdCyclesSession::HdCyclesSession(Session *session_, const bool keep_nodes)
    : session(session_),
      keep_nodes(keep_nodes),
      _ownCyclesSession(false),
      _allowSceneDeviceReplacement(false),
      _sampleTarget(session_->params.samples)
{
}

static SceneParams MakeHdCyclesSceneParams(const SessionParams &params)
{
  SceneParams sceneParams;
#ifdef WITH_OSL
  bool explicitOsl = false;
  const bool hasExplicitEnv = ParseEnvBool("CYCLES_USE_OSL", explicitOsl);
  const bool wantOsl = hasExplicitEnv ? explicitOsl : (params.device.type == DEVICE_CPU);
  if (wantOsl) {
    const bool isGpu = DeviceContainsGpu(params.device);
    bool allowOptixOsl = false;
    ParseEnvBool("CYCLES_OPTIX_OSL", allowOptixOsl);
    const bool deviceSupportsOsl =
        (params.device.type == DEVICE_CPU) || (params.device.has_osl && allowOptixOsl);
    if (deviceSupportsOsl) {
      sceneParams.shadingsystem = SHADINGSYSTEM_OSL;
      if (isGpu) {
        const std::string deviceName = Device::string_from_type(params.device.type);
        std::fprintf(
            stderr,
            "HDCYCLES_OSL_DIAG event=gpu_osl_enabled device=%s "
            "raytrace_nodes_supported=false fallback_hint=CYCLES_DEVICE=CPU\n",
            deviceName.c_str());
        std::fflush(stderr);
        TF_WARN("Experimental OptiX/GPU OSL enabled on %s via CYCLES_OPTIX_OSL=1. "
                "Shader ray-tracing nodes such as Ambient Occlusion (@ao) and Bevel (@bevel) "
                "cannot trace rays on OptiX OSL; use CYCLES_DEVICE=CPU if required.",
                deviceName.c_str());
      }
    }
    else if (isGpu && params.device.has_osl && !allowOptixOsl) {
      const std::string deviceName = Device::string_from_type(params.device.type);
      std::fprintf(stderr,
                   "HDCYCLES_OSL_DIAG event=gpu_osl_deferred device=%s fallback=SVM "
                   "opt_in=CYCLES_OPTIX_OSL=1 hint=CYCLES_DEVICE=CPU\n",
                   deviceName.c_str());
      std::fflush(stderr);
      TF_WARN("OSL on %s is gated behind CYCLES_OPTIX_OSL=1 due to OptiX 9.0 + OSL 1.14.7 "
              "JIT stall. Using SHADINGSYSTEM_SVM on GPU; set CYCLES_DEVICE=CPU for OSL "
              "or CYCLES_OPTIX_OSL=1 for experimental GPU OSL.",
              deviceName.c_str());
    }
    else {
      const std::string deviceName = Device::string_from_type(params.device.type);
      std::fprintf(stderr,
                   "HDCYCLES_OSL_DIAG event=gpu_osl_unsupported device=%s fallback=SVM\n",
                   deviceName.c_str());
      std::fflush(stderr);
      TF_WARN("CYCLES_USE_OSL was requested on %s, which reports has_osl=false. "
              "Falling back to SHADINGSYSTEM_SVM on this device (use CYCLES_DEVICE=CPU "
              "for OSL shading).",
              deviceName.c_str());
    }
  }
#endif
  return sceneParams;
}

HdCyclesSession::HdCyclesSession(const SessionParams &params,
                                 const bool allowSceneDeviceReplacement)
    : session(new Session(params, MakeHdCyclesSceneParams(params))),
      keep_nodes(false),
      _ownCyclesSession(true),
      _allowSceneDeviceReplacement(allowSceneDeviceReplacement),
      _sampleTarget(params.samples)
{
  _sessionGeneration.store(nextOwnedSessionGeneration.fetch_add(1));
  Scene *const scene = session->scene.get();

  // Create background with ambient light
  {
    unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();

    BackgroundNode *bgNode = graph->create_node<BackgroundNode>();
    bgNode->set_color(one_float3());

    graph->connect(bgNode->output("Background"), graph->output()->input("Surface"));

    scene->default_background->set_graph(std::move(graph));
    scene->default_background->tag_update(scene);
  }

  // Wire up object color in default surface material
  {
    unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();

    ObjectInfoNode *objectNode = graph->create_node<ObjectInfoNode>();

    DiffuseBsdfNode *diffuseNode = graph->create_node<DiffuseBsdfNode>();

    graph->connect(objectNode->output("Color"), diffuseNode->input("Color"));
    graph->connect(diffuseNode->output("BSDF"), graph->output()->input("Surface"));

    // Create the instanceId AOV output
    const ustring instanceId(HdAovTokens->instanceId.GetString());

    OutputAOVNode *aovNode = graph->create_node<OutputAOVNode>();
    aovNode->set_name(instanceId);

    AttributeNode *instanceIdNode = graph->create_node<AttributeNode>();
    instanceIdNode->set_attribute(instanceId);

    graph->connect(instanceIdNode->output("Fac"), aovNode->input("Value"));

    const ustring elementId(HdAovTokens->elementId.GetString());

    OutputAOVNode *elementAovNode = graph->create_node<OutputAOVNode>();
    elementAovNode->set_name(elementId);

    AttributeNode *elementIdNode = graph->create_node<AttributeNode>();
    elementIdNode->set_attribute(elementId);

    graph->connect(elementIdNode->output("Fac"), elementAovNode->input("Value"));

    scene->default_surface->set_graph(std::move(graph));
    scene->default_surface->tag_update(scene);
  }
}

HdCyclesSession::~HdCyclesSession()
{
  if (_ownCyclesSession) {
    if (session && session->scene) {
      HdCyclesInstancer::ClearSharedPrototypesForScene(session->scene.get());
    }
    delete session;
  }
}

bool HdCyclesSession::ReplaceOwnedSession(const SessionParams &params, std::string &reason)
{
  const thread_scoped_lock lifecycleLock(_sessionMutex);

  if (!_ownCyclesSession) {
    reason = "external_session";
    return false;
  }
  if (!_allowSceneDeviceReplacement) {
    reason = "scene_device_replacement_not_allowed";
    return false;
  }
  if (_sessionReplaced) {
    reason = "session_already_replaced";
    return false;
  }
  if (GetSceneContentVersion() != 0) {
    reason = "scene_content_exists";
    return false;
  }
  if (!_aovBindings.empty()) {
    reason = "aov_bindings_exist";
    return false;
  }
  {
    const thread_scoped_lock lock(_displayAovBindingMutex);
    if (_displayAovBinding.renderBuffer != nullptr) {
      reason = "display_aov_binding_exists";
      return false;
    }
  }

  {
    HdCyclesSession replacement(params);
    replacement.session->scene->params.texture_limit = session->scene->params.texture_limit;
    std::swap(session, replacement.session);
    const uint64_t previousGeneration = _sessionGeneration.exchange(
        replacement._sessionGeneration.load());
    replacement._sessionGeneration.store(previousGeneration);
  }
  _sampleTarget.store(params.samples, std::memory_order_relaxed);
  _checkpointConfiguration.clear();
  materialOverride.Reset();
  lightLinks.Reset();
  InstallRenderDrivers();
  _sessionReplaced = true;
  reason.clear();
  return true;
}

void HdCyclesSession::ConfigureRenderDrivers(Hgi *hgi, const bool displaySupported)
{
  const thread_scoped_lock lifecycleLock(_sessionMutex);
  _hgi = hgi;
  _displaySupported = displaySupported;
  _renderDriversConfigured = true;
  InstallRenderDrivers();
}

void HdCyclesSession::InstallRenderDrivers()
{
  if (!_renderDriversConfigured) {
    return;
  }

  session->progress.reset();
  session->set_output_driver(make_unique<HdCyclesOutputDriver>(this));

#ifdef WITH_HYDRA_DISPLAY_DRIVER
  if (_displaySupported) {
    session->set_display_driver(make_unique<HdCyclesDisplayDriver>(this, _hgi, _viewportWireframe));
  }
  else {
    session->set_display_driver(nullptr);
  }
#endif
}

void HdCyclesSession::SetViewportHudEnabled(const bool enabled)
{
  _viewportHudEnabled.store(enabled, std::memory_order_relaxed);
}

bool HdCyclesSession::IsViewportHudEnabled() const
{
  return _viewportHudEnabled.load(std::memory_order_relaxed);
}

void HdCyclesSession::SetSampleTarget(const int samples)
{
  session->set_samples(samples);
  _sampleTarget.store(samples, std::memory_order_relaxed);
}

ViewportHudState HdCyclesSession::GetViewportHudState() const
{
  // The display driver calls this under the render pass's session lifecycle lock.
  // Cycles publishes progress through its own synchronized accessors.
  const Progress &progress = session->progress;
  ViewportHudState state;
  state.backend = Device::string_from_type(session->device->info.type);
  state.sample = progress.get_current_sample();
  state.max_samples = _sampleTarget.load(std::memory_order_relaxed);
  state.progress = progress.get_progress();
  double totalTime;
  progress.get_time(totalTime, state.elapsed_s);
  state.elapsed_s = std::max(0.0, state.elapsed_s);

  std::string status;
  std::string detail;
  progress.get_status(status, detail);
  if (status == "Rendering Done" || status == "Finished") {
    state.progress = 1.0;
  }
  // The sample line already reports the ordinary tracing status.
  if (status.compare(0, 7, "Sample ") != 0 || status.find('(') != std::string::npos) {
    state.status_banner = std::move(status);
  }
  if (!detail.empty() && detail.compare(0, 7, "Sample ") != 0) {
    if (!state.status_banner.empty()) {
      state.status_banner += " | ";
    }
    state.status_banner += detail;
  }

  // The session's allocator total may include GPU-mapped host memory. It is
  // useful as a Cycles allocation count, but is not a resident VRAM reading.
  state.memory_bytes = atomic_fetch_and_add_z(&session->stats.mem_used, 0);
  PopulateViewportGpuMemory(state, session->device.get());
  state.tx_cache_hits = GetHdCyclesTxCacheHits();
  state.tx_cache_misses = GetHdCyclesTxCacheMisses();
  {
    const CCL_NS::thread_scoped_lock lock(_displayAovBindingMutex);
    state.active_aov = _displayAovBinding.aovName.GetString();
  }
  return state;
}

void HdCyclesSession::UpdateScene()
{
  Scene *const scene = session->scene.get();

  // Update background depending on presence of a background light
  if (scene->light_manager->need_update()) {
    Light *background_light = nullptr;
    Object *background_object = nullptr;
    bool have_lights = false;
    for (Object *object : scene->objects) {
      have_lights |= object->get_is_geometry_light();
      if (!object->get_geometry()->is_light()) {
        continue;
      }

      have_lights = true;

      Light *light = static_cast<Light *>(object->get_geometry());
      if (light->is_background_light()) {
        background_light = light;
        background_object = object;
        break;
      }
    }

    if (!background_light) {
      scene->background->set_shader(scene->default_background);
      scene->background->set_transparent(true);

      /* Set background color depending to non-zero value if there are no
       * lights in the scene, to match behavior of other renderers. */
      for (ShaderNode *node : scene->default_background->graph->nodes) {
        if (node->is_a(BackgroundNode::get_node_type())) {
          BackgroundNode *bgNode = static_cast<BackgroundNode *>(node);
          bgNode->set_color((have_lights) ? zero_float3() : make_float3(0.5f));
        }
      }
    }
    else {
      scene->background->set_shader(background_light->get_shader());
      scene->background->set_transparent(
          (background_object->get_visibility() & PATH_RAY_VISIBILITY_CAMERA) == 0);
    }

    scene->background->tag_update(scene);
  }

#ifdef WITH_OSL
  if (scene->params.shadingsystem == SHADINGSYSTEM_OSL &&
      DeviceContainsGpu(session->device->info) &&
      !_oslRaytraceWarned.load(std::memory_order_relaxed))
  {
    for (const Shader *shader : scene->shaders) {
      if (shader == nullptr || shader->graph == nullptr) {
        continue;
      }
      for (const ShaderNode *node : shader->graph->nodes) {
        if (node == nullptr || node->type == nullptr) {
          continue;
        }
        const std::string nodeType = node->type->name.string();
        if (nodeType == "ambient_occlusion" || nodeType == "bevel") {
          _oslRaytraceWarned.store(true, std::memory_order_relaxed);
          const std::string deviceName = Device::string_from_type(session->device->info.type);
          std::fprintf(stderr,
                       "HDCYCLES_OSL_WARNING event=unsupported_shader_raytrace device=%s "
                       "shader=%s node=%s recommendation=CYCLES_DEVICE=CPU\n",
                       deviceName.c_str(),
                       shader->name.c_str(),
                       nodeType.c_str());
          std::fflush(stderr);
          TF_WARN("OptiX GPU OSL shader '%s' uses '%s', which requires shader ray-tracing "
                  "not supported by OptiX OSL (services_gpu.h osl_trace_set_* stubs). "
                  "Use CYCLES_DEVICE=CPU for full shader ray-tracing parity.",
                  shader->name.c_str(),
                  nodeType.c_str());
          break;
        }
      }
      if (_oslRaytraceWarned.load(std::memory_order_relaxed)) {
        break;
      }
    }
  }
#endif
}

void HdCyclesSession::TagSceneContentChanged()
{
  _sceneContentVersion.fetch_add(1, std::memory_order_relaxed);
}

uint64_t HdCyclesSession::GetSceneContentVersion() const
{
  return _sceneContentVersion.load(std::memory_order_relaxed);
}

void HdCyclesSession::SyncAovBindings(const HdRenderPassAovBindingVector &aovBindings)
{
  Scene *const scene = session->scene.get();

  // Validate all expressions together before changing the film or active bindings.
  _aovBindingsError.clear();
  vector<string> expressions;
  std::vector<std::string> expressionOwners;
  bool needVisibleLights = false;
  bool hasVisibleLights = false;
  bool needHoldoutCoverage = false;
  for (const HdRenderPassAovBinding &binding : aovBindings) {
    if (binding.aovName.GetString().rfind("__hdcycles_lpe_", 0) == 0) {
      _aovBindingsError = "RenderVar uses a reserved internal LPE pass name: " + binding.aovName.GetString();
      break;
    }
    CyclesPassMapping mapping;
    if (!ResolveAovBindingPassMapping(binding, mapping)) {
      continue;
    }
    if (mapping.isLightgroup && mapping.lightgroup.empty()) {
      _aovBindingsError = "Light group RenderVar '" + binding.aovName.GetString() +
                         "' requires a nonempty lightgroup:<name> source";
      break;
    }
    hasVisibleLights |= mapping.type == PASS_VISIBLE_LIGHTS;
    if (!mapping.isLpe) {
      continue;
    }
    needVisibleLights |= mapping.type == PASS_EMISSION;
    needHoldoutCoverage |= mapping.lpeHoldout;
    if (mapping.type == PASS_LPE) {
      expressions.push_back(mapping.lpe);
      expressionOwners.push_back(binding.aovName.GetString());
    }
    if (!mapping.unoccluded.empty()) {
      expressions.push_back(mapping.unoccluded);
      expressionOwners.push_back(binding.aovName.GetString());
    }
  }
  if (needHoldoutCoverage) {
    expressions.push_back("holdoutcoverage;C");
    expressionOwners.push_back(kLpeHoldoutCoveragePass);
  }
  if (!expressions.empty()) {
    const vector<string> errors = lpe_errors(expressions);
    for (size_t i = 0; i < errors.size(); ++i) {
      if (!errors[i].empty()) {
        if (!_aovBindingsError.empty()) _aovBindingsError += "; ";
        _aovBindingsError += "LPE RenderVar '" + expressionOwners[i] + "' (" + expressions[i] + "): " + errors[i];
      }
    }
  }
  if (!_aovBindingsError.empty()) {
    session->progress.set_error(_aovBindingsError);
    TF_RUNTIME_ERROR("%s", _aovBindingsError.c_str());
    return;
  }

  // Delete all existing passes
  auto &scene_passes = scene->passes;
  scene->delete_nodes(set<Pass *>(scene_passes.begin(), scene_passes.end()));

  // Update passes with requested AOV bindings
  _aovBindings = aovBindings;

  hdcycles::AovPassCache passCache;
  std::unordered_map<std::string, std::string> passNames;
  const auto addPass = [&](const TfToken &name, const CyclesPassMapping &mapping) {
    const auto create = [&] {
      Pass *pass = scene->create_node<Pass>();
      pass->set_type(mapping.type);
      pass->set_mode(mapping.mode);
      pass->set_name(ustring(name.GetString()));
      pass->set_include_albedo(mapping.includeAlbedo);
      if (mapping.type == PASS_LPE) pass->set_lpe(ustring(mapping.lpe));
      if (mapping.isLightgroup) pass->set_lightgroup(ustring(mapping.lightgroup));
    };
    std::string source = name.GetString();
    if (mapping.type == PASS_COMBINED ||
        Pass::is_denoised_on_request(mapping.type, mapping.isLightgroup)) {
      source = passCache.Acquire({int(mapping.type), int(mapping.mode), mapping.includeAlbedo,
                                 mapping.lightgroup, mapping.lpe}, source, create);
    }
    else {
      create();
    }
    passNames[name.GetString()] = source;
    return source;
  };
  const bool useDenoise = scene->integrator->get_use_denoise();
  const bool lightPassDenoise = useDenoise && Film::use_lightgroup_denoise(scene->integrator);
  const std::vector<std::string> denoiseAovs = GetDenoiseAovs();

  if (!GetBakeSettings().object.empty()) {
    for (const auto &[type, name] : {std::pair{PASS_BAKE_PRIMITIVE, kBakePrimitivePass},
                                     std::pair{PASS_BAKE_DIFFERENTIAL, kBakeDifferentialPass},
                                     std::pair{PASS_UV, "BakeUV"}}) {
      Pass *pass = scene->create_node<Pass>();
      pass->set_type(type);
      pass->set_mode(PassMode::NOISY);
      pass->set_name(ustring(name));
    }
    if (GetBakeSettings().useSources()) {
      Pass *pass = scene->create_node<Pass>();
      pass->set_type(PASS_BAKE_OBJECT);
      pass->set_mode(PassMode::NOISY);
      pass->set_name(ustring(kBakeObjectPass));
    }
  }

  bool useCryptomatteObject = false;
  bool useCryptomatteMaterial = false;
  bool useCryptomatteAsset = false;
  bool useCryptomatteDepthTwo = false;
  bool hasColorAov = false;
  for (const HdRenderPassAovBinding &aovBinding : aovBindings) {
    CyclesPassMapping mapping;
    hasColorAov |= aovBinding.aovName == HdAovTokens->color &&
                   ResolveAovBindingPassMapping(aovBinding, mapping) &&
                   mapping.type == PASS_COMBINED && !mapping.isLpe && !mapping.isLightgroup;
  }
  for (const HdRenderPassAovBinding &aovBinding : aovBindings) {
    CyclesPassMapping mapping;
    if (!ResolveAovBindingPassMapping(aovBinding, mapping)) {
      if (aovBinding.aovName.GetString().rfind("lpe:", 0) == 0) {
        TF_WARN("Unsupported Karma/Cycles LPE RenderVar '%s'", aovBinding.aovName.GetText());
      }
      else {
        TF_WARN("Unknown pass %s", aovBinding.aovName.GetText());
      }
      continue;
    }

    const bool requested = useDenoise && AovWantsDenoise(aovBinding, denoiseAovs);
    const bool onRequest = Pass::is_denoised_on_request(mapping.type, mapping.isLightgroup);
    const bool supports = Pass::get_info(mapping.type).support_denoise;
    const bool noisyBeauty = mapping.type == PASS_COMBINED && !requested &&
                             DenoiseAovNamed(aovBinding, denoiseAovs, "_denoise");
    const bool denoise = supports && useDenoise && !noisyBeauty &&
                         (!onRequest || (requested && lightPassDenoise));
    mapping.mode = denoise ? PassMode::DENOISED : PassMode::NOISY;
    if (requested && (!supports || (onRequest && !lightPassDenoise))) {
      TF_WARN("AOV '%s' is written noisy: denoising requires a supported light pass and a "
              "spatial denoiser without upscaling", aovBinding.aovName.GetText());
    }

    if (!mapping.isLpe && (aovBinding.aovName == kCryptomatteObjectAov ||
        aovBinding.aovName == kCryptomatteObject01Aov))
    {
      useCryptomatteObject = true;
      useCryptomatteDepthTwo |= aovBinding.aovName == kCryptomatteObject01Aov;
      continue;
    }
    if (!mapping.isLpe && (aovBinding.aovName == kCryptomatteMaterialAov ||
        aovBinding.aovName == kCryptomatteMaterial01Aov))
    {
      useCryptomatteMaterial = true;
      useCryptomatteDepthTwo |= aovBinding.aovName == kCryptomatteMaterial01Aov;
      continue;
    }
    if (!mapping.isLpe && (aovBinding.aovName == kCryptomatteAssetAov ||
        aovBinding.aovName == kCryptomatteAsset01Aov))
    {
      useCryptomatteAsset = true;
      useCryptomatteDepthTwo |= aovBinding.aovName == kCryptomatteAsset01Aov;
      continue;
    }
    if (!mapping.isLpe && !mapping.isLightgroup && mapping.type == PASS_COMBINED &&
        aovBinding.aovName == kAlphaAov && hasColorAov) {
      continue;  // Reuse color's Combined pass for alpha extraction.
    }
    addPass(aovBinding.aovName, mapping);
    if (!mapping.unoccluded.empty()) {
      CyclesPassMapping companion;
      companion.type = PASS_LPE;
      companion.mode = mapping.mode;
      companion.lpe = mapping.unoccluded;
      addPass(TfToken(LpeUnoccludedPassName(aovBinding.aovName.GetString())), companion);
    }
  }
  if (needVisibleLights && !hasVisibleLights) {
    CyclesPassMapping visible;
    visible.type = PASS_VISIBLE_LIGHTS;
    visible.mode = PassMode::NOISY;
    addPass(TfToken(kLpeVisibleLightsPass), visible);
  }
  if (needHoldoutCoverage) {
    CyclesPassMapping coverage;
    coverage.type = PASS_LPE;
    coverage.mode = PassMode::NOISY;
    coverage.lpe = "holdoutcoverage;C";
    addPass(TfToken(kLpeHoldoutCoveragePass), coverage);
  }

  const CryptomatteType cryptomattePasses = static_cast<CryptomatteType>(
      (useCryptomatteObject ? CRYPT_OBJECT : CRYPT_NONE) |
      (useCryptomatteMaterial ? CRYPT_MATERIAL : CRYPT_NONE) |
      (useCryptomatteAsset ? CRYPT_ASSET : CRYPT_NONE));
  scene->film->set_cryptomatte_passes(cryptomattePasses);
  const int cryptomatteDepth =
      cryptomattePasses == CRYPT_NONE ? 0 : (useCryptomatteDepthTwo ? 2 : 1);
  scene->film->set_cryptomatte_depth(cryptomatteDepth);

  // The kernel writes every depth layer for object, material, then asset consecutively. Allocate
  // hidden layers too when enabled types request different depths so subsequent offsets stay valid.
  CyclesPassMapping cryptomatteMapping;
  cryptomatteMapping.type = PASS_CRYPTOMATTE;
  cryptomatteMapping.mode = PassMode::NOISY;
  if (useCryptomatteObject) {
    addPass(kCryptomatteObjectAov, cryptomatteMapping);
    if (cryptomatteDepth > 1) {
      addPass(kCryptomatteObject01Aov, cryptomatteMapping);
    }
  }
  if (useCryptomatteMaterial) {
    addPass(kCryptomatteMaterialAov, cryptomatteMapping);
    if (cryptomatteDepth > 1) {
      addPass(kCryptomatteMaterial01Aov, cryptomatteMapping);
    }
  }
  if (useCryptomatteAsset) {
    addPass(kCryptomatteAssetAov, cryptomatteMapping);
    if (cryptomatteDepth > 1) {
      addPass(kCryptomatteAsset01Aov, cryptomatteMapping);
    }
  }

  const DeepOutput deep = GetDeepOutput();
  scene->film->set_deep_z_tolerance(deep.zTolerance);
  scene->film->set_deep_z_bias(deep.zBias);
  scene->film->set_deep_world_depth(deep.worldDepth);
  scene->film->set_deep_exclude_holdouts(deep.excludeHoldouts);
  _deepSampleCountPass.clear();
  _deepBeautyPass.clear();
  if (deep.slots > 0) {
    CyclesPassMapping mapping;
    mapping.mode = PassMode::NOISY;
    mapping.type = PASS_DEEP;
    for (int index = 0; index < 2 * deep.slots; ++index) {
      char name[32];
      std::snprintf(name, sizeof(name), "%s%02d", kDeepPassPrefix, index);
      addPass(TfToken(name), mapping);
    }
    for (const Pass *pass : scene->passes) {
      if (pass->get_type() == PASS_SAMPLE_COUNT && _deepSampleCountPass.empty()) {
        _deepSampleCountPass = pass->get_name().string();
      }
    }
    if (_deepSampleCountPass.empty()) {
      _deepSampleCountPass = kDeepSampleCountPass;
      mapping.type = PASS_SAMPLE_COUNT;
      addPass(TfToken(_deepSampleCountPass), mapping);
    }
    _deepBeautyPass = kDeepBeautyPass;
    mapping.type = PASS_COMBINED;
    _deepBeautyPass = addPass(TfToken(_deepBeautyPass), mapping);
  }
  SyncTemporalDenoisePass(scene);
  {
    const thread_scoped_lock lock(_aovSourcesMutex);
    _aovPassNames = std::move(passNames);
  }
  denoiseAovsChanged = false;
}

bool HdCyclesSession::PrepareCheckpoint(const std::string &path,
                                       const std::string &identity,
                                       const bool resume,
                                       const double interval,
                                       const int maxPayloadMb,
                                       const std::string &productIdentity)
{
  const auto reject = [this](const std::string &reason) {
    session->progress.set_error("Cycles checkpoint: " + reason);
    return false;
  };
  if (path.empty() && resume) {
    return reject("resume requires a checkpoint file");
  }
  std::ostringstream configuration;
  configuration.imbue(std::locale::classic());
  configuration << std::quoted(path) << std::quoted(identity) << std::quoted(productIdentity) << resume << ':'
                << std::setprecision(17) << interval << ':' << maxPayloadMb;
  if (configuration.str() == _checkpointConfiguration) {
    return true;
  }
  if (session->is_session_thread_rendering()) {
    return reject("cannot change storage or resume options during rendering; restart the delegate");
  }
  if (!path.empty()) {
    if (!session->params.background) {
      return reject("checkpoint storage is for final batch renders");
    }
    if (identity.size() != 64 ||
        !std::all_of(identity.begin(), identity.end(), [](const unsigned char ch) {
          return std::isxdigit(ch) != 0;
        })) {
      return reject("a scene/dependency SHA-256 identity is required; prepare the render with checkpoint_husk.py");
    }
    if (!std::isfinite(interval) || interval < 0.0 || maxPayloadMb < 1 || maxPayloadMb > 262144) {
      return reject("invalid storage interval or memory budget");
    }
    if (session->params.use_auto_tile || session->params.pixel_size != 1) {
      return reject("requires one full-resolution render buffer; disable automatic tiling and pixel scaling");
    }
  }
  session->checkpoint_written_cb = {};
  session->checkpoint_restore_cb = {};
  if (!path.empty()) {
    // Validate the caller's scene/dependency SHA above before adding the
    // independently rendered product. Identical film layouts must not allow
    // another camera's accumulation to resume from a copied checkpoint file.
    const std::string boundIdentity = identity + "\n" + HoudiniCyclesBuildIdentity +
                                      (productIdentity.empty() ? "" : "\n" + productIdentity);
    const uint64_t limit = uint64_t(maxPayloadMb) << 20;
    session->checkpoint_interval = interval;
    session->checkpoint_max_payload_bytes = size_t(limit);
    session->checkpoint_written_cb =
        [path, boundIdentity, limit](const SessionCheckpoint &snapshot, std::string &error) {
          try {
            if (snapshot.pixels.size() > limit / sizeof(float)) {
              throw cycles_houdini::CheckpointError("film exceeds checkpoint memory budget");
            }
            cycles_houdini::RenderCheckpoint stored;
            stored.identity = boundIdentity;
            stored.layout = CheckpointFilmLayout(snapshot.buffer_params);
            stored.width = snapshot.buffer_params.width;
            stored.height = snapshot.buffer_params.height;
            stored.pass_stride = snapshot.buffer_params.pass_stride;
            stored.rendered_samples = snapshot.rendered_samples;
            stored.sample_offset = snapshot.sample_offset;
            stored.adaptive_sampling_threshold = snapshot.adaptive_sampling_threshold;
            stored.path_trace_finished = snapshot.path_trace_finished;
            stored.pixels.assign(snapshot.pixels.begin(), snapshot.pixels.end());
            uint64_t used = uint64_t(stored.pixels.size()) * sizeof(float);
            for (const auto &chunk : snapshot.states) {
              if (chunk.bytes.size() > limit - used)
                throw cycles_houdini::CheckpointError("required state exceeds checkpoint memory budget");
              used += chunk.bytes.size();
              cycles_houdini::RenderCheckpointState state;
              state.type = chunk.type;
              state.version = chunk.version;
              state.bytes.assign(chunk.bytes.begin(), chunk.bytes.end());
              stored.states.push_back(std::move(state));
            }
            cycles_houdini::WriteRenderCheckpoint(path, stored);
            std::fprintf(stderr, "HDCYCLES_CHECKPOINT saved samples=%d offset=%d path=%s\n",
                         snapshot.rendered_samples, snapshot.sample_offset, path.c_str());
            return true;
          }
          catch (const std::exception &exception) {
            error = exception.what();
            return false;
          }
        };
    if (resume) {
      session->checkpoint_restore_cb =
          [path, boundIdentity, limit](const BufferParams &expected,
                                      SessionCheckpoint &snapshot,
                                      std::string &error) {
            try {
              const auto stored = cycles_houdini::ReadRenderCheckpoint(
                  path, boundIdentity, CheckpointFilmLayout(expected), limit);
              snapshot.buffer_params = expected;
              snapshot.pixels.assign(stored.pixels.begin(), stored.pixels.end());
              snapshot.rendered_samples = static_cast<int>(stored.rendered_samples);
              snapshot.sample_offset = static_cast<int>(stored.sample_offset);
              snapshot.adaptive_sampling_threshold = stored.adaptive_sampling_threshold;
              snapshot.path_trace_finished = stored.path_trace_finished;
              for (const auto &chunk : stored.states) {
                CheckpointState state;
                state.type = chunk.type;
                state.version = chunk.version;
                state.bytes.assign(chunk.bytes.begin(), chunk.bytes.end());
                snapshot.states.push_back(std::move(state));
              }
              std::fprintf(stderr, "HDCYCLES_CHECKPOINT resumed samples=%d offset=%d path=%s\n",
                           snapshot.rendered_samples, snapshot.sample_offset, path.c_str());
              return true;
            }
            catch (const std::exception &exception) {
              error = exception.what();
              return false;
            }
          };
    }
  }
  _checkpointConfiguration = configuration.str();
  return true;
}

DeepOutput HdCyclesSession::GetDeepOutput() const
{
  const thread_scoped_lock lock(_deepMutex);
  return _deepOutput;
}

void HdCyclesSession::SetDeepRasterWindow(const DeepRasterWindow &window)
{
  const thread_scoped_lock lock(_deepMutex);
  _deepRasterWindow = window;
}

DeepRasterWindow HdCyclesSession::GetDeepRasterWindow() const
{
  const thread_scoped_lock lock(_deepMutex);
  return _deepRasterWindow;
}

void HdCyclesSession::SetDeepOutput(const DeepOutput &output)
{
  const SceneLock sceneLock(this);
  SetDeepOutputUnderSceneLock(output, true);
}

bool HdCyclesSession::ActivateDeepOutputLocked(const DeepOutput &output)
{
  const thread_scoped_lock sceneLock(session->scene->mutex);
  return SetDeepOutputUnderSceneLock(output, false);
}

bool HdCyclesSession::SetDeepOutputUnderSceneLock(const DeepOutput &output, const bool notifyContentChanged)
{
  {
    const thread_scoped_lock lock(_deepMutex);
    if (DeepOutputsEqual(_deepOutput, output)) return true;
    if (session->is_session_thread_rendering()) {
      session->progress.set_error("Cycles deep output cannot change during rendering");
      return false;
    }
    if (output.slots < 0 || output.slots > 64 ||
        (output.slots > 0 && (output.path.empty() || !session->params.background))) {
      session->progress.set_error("Cycles deep output requires a named final-render product with 1..64 slots");
      return false;
    }
    _deepOutput = output;
  }
  if (output.slots > 0) {
    session->params.use_auto_tile = false;
    session->params.pixel_size = 1;
  }
  SyncAovBindings(_aovBindings);
  if (notifyContentChanged) TagSceneContentChanged();
  return _aovBindingsError.empty();
}

bool HdCyclesSession::SetDeepProducts(const std::vector<DeepRenderProduct> &products)
{
  const SceneLock sceneLock(this);
  {
    const thread_scoped_lock lock(_deepMutex);
    if (_deepProducts == products) return true;
    if (session->is_session_thread_rendering() || (!products.empty() && !session->params.background)) {
      session->progress.set_error("Cycles deep products require an idle final-render session");
      return false;
    }
    _deepProducts = products;
    ++_deepProductsVersion;
  }
  if (!SetDeepOutputUnderSceneLock({}, false)) return false;
  TagSceneContentChanged();
  return true;
}

std::vector<DeepRenderProduct> HdCyclesSession::GetDeepProducts() const
{
  const thread_scoped_lock lock(_deepMutex);
  return _deepProducts;
}

bool HdCyclesSession::DeepProductsNeedRender(const uint64_t sceneVersion, const unsigned settingsVersion,
                                            const std::string &batchIdentity) const
{
  const thread_scoped_lock lock(_deepMutex);
  return _deepProductsVersion != _renderedDeepProductsVersion ||
         sceneVersion != _renderedDeepSceneVersion || settingsVersion != _renderedDeepSettingsVersion ||
         batchIdentity != _renderedDeepBatchIdentity;
}

void HdCyclesSession::MarkDeepProductsRendered(const uint64_t sceneVersion, const unsigned settingsVersion,
                                              const std::string &batchIdentity)
{
  const thread_scoped_lock lock(_deepMutex);
  _renderedDeepProductsVersion = _deepProductsVersion;
  _renderedDeepSceneVersion = sceneVersion;
  _renderedDeepSettingsVersion = settingsVersion;
  _renderedDeepBatchIdentity = batchIdentity;
  ++_deepBatchExecutionCount;
}

uint64_t HdCyclesSession::GetDeepBatchExecutionCount() const
{
  const thread_scoped_lock lock(_deepMutex);
  return _deepBatchExecutionCount;
}

void HdCyclesSession::RemoveAovBinding(HdRenderBuffer *renderBuffer)
{
  for (HdRenderPassAovBinding &aovBinding : _aovBindings) {
    if (renderBuffer == aovBinding.renderBuffer) {
      aovBinding.renderBuffer = nullptr;
      break;
    }
  }

  const CCL_NS::thread_scoped_lock lock(_displayAovBindingMutex);
  if (renderBuffer == _displayAovBinding.renderBuffer) {
    _displayAovBinding = HdRenderPassAovBinding();
  }
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
