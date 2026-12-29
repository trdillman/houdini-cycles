/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "session.h"
#include "material.h"
#include "output_driver.h"
#ifdef WITH_HYDRA_DISPLAY_DRIVER
#  include "display_driver.h"
#endif
#include "scene/object.h"
#include "scene/shader.h"
// Have to include shader.h before background.h so that 'set_shader' uses the correct 'set'
// overload taking a 'Node *', rather than the one taking a 'bool'
#include "scene/background.h"
#include "scene/light.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "session/session.h"

#include <algorithm>
#include <utility>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

const TfToken kEmissionAov("emission");
const TfToken kPositionAov("position");
const TfToken kVolumeAov("volume");
const TfToken kAoAov("ao");
const TfToken kDiffuseColorAov("diffuse_color");
const TfToken kGlossyColorAov("glossy_color");
const TfToken kDiffuseDirectAov("diffuse_direct");
const TfToken kDiffuseIndirectAov("diffuse_indirect");
const TfToken kGlossyDirectAov("glossy_direct");
const TfToken kGlossyIndirectAov("glossy_indirect");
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
    {kDiffuseColorAov, PASS_DIFFUSE_COLOR},
    {kGlossyColorAov, PASS_GLOSSY_COLOR},
    {kDiffuseDirectAov, PASS_DIFFUSE_DIRECT},
    {kDiffuseIndirectAov, PASS_DIFFUSE_INDIRECT},
    {kGlossyDirectAov, PASS_GLOSSY_DIRECT},
    {kGlossyIndirectAov, PASS_GLOSSY_INDIRECT},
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

}  // namespace

SceneLock::SceneLock(const HdRenderParam *renderParam)
    : scene(nullptr),
      renderSession(static_cast<const HdCyclesSession *>(renderParam)),
      sessionLock(renderSession->_sessionMutex),
      sceneLock((scene = renderSession->session->scene.get())->mutex)
{
}

SceneLock::~SceneLock() = default;

bool HdCyclesSession::SetShutterInterval(double shutterOpen, double shutterClose)
{
  const CCL_NS::thread_scoped_lock lock(_shutterMutex);
  const bool changed = _renderSettingsShutterId.IsEmpty() &&
                       (_shutterOpen != shutterOpen || _shutterClose != shutterClose);
  _shutterOpen = shutterOpen;
  _shutterClose = shutterClose;
  return changed;
}

bool HdCyclesSession::SetRenderSettingsShutterInterval(const SdfPath &id,
                                                      bool eligible,
                                                      double shutterOpen,
                                                      double shutterClose)
{
  const CCL_NS::thread_scoped_lock lock(_shutterMutex);
  const bool hadSettings = !_renderSettingsShutterId.IsEmpty();
  const double oldOpen = hadSettings ? _renderSettingsShutterOpen : _shutterOpen;
  const double oldClose = hadSettings ? _renderSettingsShutterClose : _shutterClose;
  if (eligible) {
    _renderSettingsShutterId = id;
    _renderSettingsShutterOpen = shutterOpen;
    _renderSettingsShutterClose = shutterClose;
  }
  else if (_renderSettingsShutterId == id) {
    _renderSettingsShutterId = SdfPath();
  }
  const bool hasSettings = !_renderSettingsShutterId.IsEmpty();
  return oldOpen != (hasSettings ? _renderSettingsShutterOpen : _shutterOpen) ||
         oldClose != (hasSettings ? _renderSettingsShutterClose : _shutterClose);
}

void HdCyclesSession::GetShutterInterval(double &shutterOpen, double &shutterClose) const
{
  const CCL_NS::thread_scoped_lock lock(_shutterMutex);
  const bool hasSettings = !_renderSettingsShutterId.IsEmpty();
  shutterOpen = hasSettings ? _renderSettingsShutterOpen : _shutterOpen;
  shutterClose = hasSettings ? _renderSettingsShutterClose : _shutterClose;
}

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
  const char *useOslEnv = std::getenv("CYCLES_USE_OSL");
  const bool wantOsl = (useOslEnv && useOslEnv[0] == '1') || params.device.type == DEVICE_CPU;
  if (wantOsl) {
    sceneParams.shadingsystem = SHADINGSYSTEM_OSL;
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
  }
  _sampleTarget.store(params.samples, std::memory_order_relaxed);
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
    session->set_display_driver(make_unique<HdCyclesDisplayDriver>(this, _hgi));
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
  state.tx_cache_hits = GetHdCyclesTxCacheHits();
  state.tx_cache_misses = GetHdCyclesTxCacheMisses();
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
          (background_object->get_visibility() & PATH_RAY_CAMERA) == 0);
    }

    scene->background->tag_update(scene);
  }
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

  // Delete all existing passes
  const vector<Pass *> &scene_passes = scene->passes;
  scene->delete_nodes(set<Pass *>(scene_passes.begin(), scene_passes.end()));

  // Update passes with requested AOV bindings
  _aovBindings = aovBindings;

  const auto addPass = [scene](const TfToken &name, const PassType type) {
    const PassMode mode = (type == PASS_SAMPLE_COUNT || type == PASS_CRYPTOMATTE) ?
                              PassMode::NOISY :
                              PassMode::DENOISED;
    Pass *pass = scene->create_node<Pass>();
    pass->set_type(type);
    pass->set_mode(mode);
    pass->set_name(ustring(name.GetString()));
  };

  bool useCryptomatteObject = false;
  bool useCryptomatteMaterial = false;
  bool useCryptomatteAsset = false;
  bool useCryptomatteDepthTwo = false;
  bool hasColorAov = false;
  for (const HdRenderPassAovBinding &aovBinding : aovBindings) {
    hasColorAov |= aovBinding.aovName == HdAovTokens->color;
  }
  for (const HdRenderPassAovBinding &aovBinding : aovBindings) {
    const auto cyclesAov = kAovToPass.find(aovBinding.aovName);
    if (cyclesAov == kAovToPass.end()) {
      // TODO: Use PASS_AOV_COLOR and PASS_AOV_VALUE for these?
      TF_WARN("Unknown pass %s", aovBinding.aovName.GetText());
      continue;
    }

    if (aovBinding.aovName == kCryptomatteObjectAov ||
        aovBinding.aovName == kCryptomatteObject01Aov)
    {
      useCryptomatteObject = true;
      useCryptomatteDepthTwo |= aovBinding.aovName == kCryptomatteObject01Aov;
      continue;
    }
    if (aovBinding.aovName == kCryptomatteMaterialAov ||
        aovBinding.aovName == kCryptomatteMaterial01Aov)
    {
      useCryptomatteMaterial = true;
      useCryptomatteDepthTwo |= aovBinding.aovName == kCryptomatteMaterial01Aov;
      continue;
    }
    if (aovBinding.aovName == kCryptomatteAssetAov ||
        aovBinding.aovName == kCryptomatteAsset01Aov)
    {
      useCryptomatteAsset = true;
      useCryptomatteDepthTwo |= aovBinding.aovName == kCryptomatteAsset01Aov;
      continue;
    }
    if (aovBinding.aovName == kAlphaAov && hasColorAov) {
      continue;  // Reuse color's Combined pass for alpha extraction.
    }
    addPass(aovBinding.aovName, cyclesAov->second);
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
  if (useCryptomatteObject) {
    addPass(kCryptomatteObjectAov, PASS_CRYPTOMATTE);
    if (cryptomatteDepth > 1) {
      addPass(kCryptomatteObject01Aov, PASS_CRYPTOMATTE);
    }
  }
  if (useCryptomatteMaterial) {
    addPass(kCryptomatteMaterialAov, PASS_CRYPTOMATTE);
    if (cryptomatteDepth > 1) {
      addPass(kCryptomatteMaterial01Aov, PASS_CRYPTOMATTE);
    }
  }
  if (useCryptomatteAsset) {
    addPass(kCryptomatteAssetAov, PASS_CRYPTOMATTE);
    if (cryptomatteDepth > 1) {
      addPass(kCryptomatteAsset01Aov, PASS_CRYPTOMATTE);
    }
  }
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
