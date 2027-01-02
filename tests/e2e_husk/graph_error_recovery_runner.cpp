// SPDX-License-Identifier: Apache-2.0
// Public Hydra/USD integration: no hdCycles headers, helpers or static engine linkage.
#include <pxr/base/gf/camera.h>
#include <pxr/base/gf/frustum.h>
#include <pxr/base/js/json.h>
#include <pxr/base/js/value.h>
#include <pxr/base/plug/registry.h>
#include <pxr/base/plug/plugin.h>
#include <pxr/base/vt/dictionary.h>
#include <pxr/imaging/hd/engine.h>
#include <pxr/imaging/hd/pluginRenderDelegateUniqueHandle.h>
#include <pxr/imaging/hd/renderBuffer.h>
#include <pxr/imaging/hd/renderDelegate.h>
#include <pxr/imaging/hd/rendererPluginRegistry.h>
#include <pxr/imaging/hd/sceneIndexPluginRegistry.h>
#include <pxr/imaging/hd/tokens.h>
#include <pxr/imaging/hdx/taskController.h>
#include <pxr/usd/usd/stage.h>
#include <pxr/usd/usdGeom/camera.h>
#include <pxr/usd/usdShade/shader.h>
#include <pxr/usdImaging/usdImaging/sceneIndices.h>
#include <pxr/usdImaging/usdImaging/stageSceneIndex.h>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <thread>

PXR_NAMESPACE_USING_DIRECTIVE
namespace {
constexpr int Width = 96, Height = 72;
const SdfPath A("/Looks/NativeA/Surface"), B("/Looks/NativeB/Surface");

template<class T> T Stat(const VtDictionary &stats, const std::string &key)
{
  auto i = stats.find(key);
  if (i == stats.end() || !i->second.IsHolding<T>())
    throw std::runtime_error("Missing or incorrectly typed public render statistic: " + key);
  return i->second.UncheckedGet<T>();
}

void Roughness(const UsdStageRefPtr &stage, const SdfPath &path, bool valid)
{
  UsdShadeShader shader(stage->GetPrimAtPath(path));
  shader.GetPrim().RemoveProperty(TfToken("inputs:roughness"));
  if (valid) shader.CreateInput(TfToken("roughness"), SdfValueTypeNames->Float).Set(.4f);
  else shader.CreateInput(TfToken("roughness"), SdfValueTypeNames->String).Set(std::string("not a number"));
}

void Filter(const UsdStageRefPtr &stage, bool valid)
{
  if (!valid) {
    // Ensure the authored output exists on the USD shader prim so UsdImaging
    // forwards the connection to Hydra, where MaterialX validation rejects
    // NoSuchOutput against ND_constant_float's NodeDef.
    UsdShadeShader(stage->GetPrimAtPath(SdfPath("/lightFilters/Multiplier")))
        .CreateOutput(TfToken("NoSuchOutput"), SdfValueTypeNames->Float);
  }
  const auto input = stage->GetPrimAtPath(SdfPath("/lightFilters/Filter"))
                         .GetAttribute(TfToken("inputs:intensity"));
  if (!input.SetConnections({SdfPath(valid ? "/lightFilters/Multiplier.outputs:out" :
                                            "/lightFilters/Multiplier.outputs:NoSuchOutput")}))
    throw std::runtime_error("Could not edit the actual connected light filter");
}

void WriteImage(HdRenderBuffer *buffer, const std::filesystem::path &path)
{
  if (!buffer || buffer->GetFormat() != HdFormatFloat32Vec4 ||
      buffer->GetWidth() != Width || buffer->GetHeight() != Height)
    throw std::runtime_error("CPU color AOV must be 96x72 float32 RGBA");
  buffer->Resolve();
  const float *pixels = static_cast<const float *>(buffer->Map());
  if (!pixels) throw std::runtime_error("CPU color AOV map failed");
  std::ofstream output(path, std::ios::binary);
  output << "PF\n" << Width << ' ' << Height << "\n-1.0\n";
  for (int i = 0; i < Width * Height; ++i)
    output.write(reinterpret_cast<const char *>(pixels + 4*i), 3*sizeof(float));
  buffer->Unmap();
  if (!output) throw std::runtime_error("Could not persist the actual CPU color AOV");
}
} // namespace

int main(int argc, char **argv)
{
  if (argc != 4) {
    std::cerr << "Usage: graph_error_recovery_runner plugInfo.json scene.usda output-directory\n";
    return 2;
  }
  const std::filesystem::path out(argv[3]);
  std::filesystem::create_directories(out);
  JsObject receipt{{"passed", JsValue(false)}, {"delegate_creations", JsValue(0)}};
  JsArray phases;
  const auto persist = [&]() {
    receipt["phases"] = JsValue(phases);
    std::ofstream file(out / "hydra_trace.json");
    JsWriteToStream(JsValue(receipt), file);
  };
  try {
    PlugRegistry::GetInstance().RegisterPlugins(argv[1]);
    const auto plugin = PlugRegistry::GetInstance().GetPluginWithName("hdCycles");
    if (!plugin) throw std::runtime_error("Candidate hdCycles plugin was not discovered");
    receipt["plugin_path"] = JsValue(plugin->GetPath());
    HdRenderSettingsMap settings;
    settings[TfToken("cycles:device")] = VtValue(std::string("CPU"));
    settings[TfToken("cycles:threads")] = VtValue(2);
    settings[TfToken("cycles:samples")] = VtValue(16);
    settings[TfToken("cycles:use_denoising")] = VtValue(false);
    auto delegate = HdRendererPluginRegistry::GetInstance().CreateRenderDelegate(
        TfToken("HdCyclesPlugin"), settings);
    if (!delegate) throw std::runtime_error("Candidate CPU render delegate creation failed");
    receipt["delegate_creations"] = JsValue(1);
    auto stage = UsdStage::Open(argv[2]);
    if (!stage) throw std::runtime_error("Fixture USD could not be opened");
    std::unique_ptr<HdRenderIndex> index(HdRenderIndex::New(delegate.Get(), {}));
    UsdImagingCreateSceneIndicesInfo createInfo;
    createInfo.stage = stage;
    UsdImagingSceneIndices sceneIndices = UsdImagingCreateSceneIndices(createInfo);
    sceneIndices.stageSceneIndex->SetTime(UsdTimeCode(1));
    const HdSceneIndexBaseRefPtr cyclesScene =
        HdSceneIndexPluginRegistry::GetInstance().AppendSceneIndicesForRenderer(
            "Cycles", sceneIndices.finalSceneIndex);
    index->InsertSceneIndex(cyclesScene ? cyclesScene : sceneIndices.finalSceneIndex,
                            SdfPath("/scene"));
    HdxTaskController controller(index.get(), SdfPath("/tasks"), false); // GPU disabled.
    controller.SetEnablePresentation(false);
    controller.SetEnableSelection(false);
    controller.SetViewportRenderOutput(TfToken());
    controller.SetRenderOutputs({HdAovTokens->color});
    controller.SetRenderBufferSize(GfVec2i(Width, Height));
    controller.SetRenderViewport(GfVec4d(0, 0, Width, Height));
    const SdfPath camIndexPath("/scene/World/Camera");
    if (index->GetSprim(HdPrimTypeTokens->camera, camIndexPath)) {
      controller.SetCameraPath(camIndexPath);
    }
    else {
      const GfCamera gfCam = UsdGeomCamera(stage->GetPrimAtPath(SdfPath("/World/Camera")))
                                 .GetCamera(UsdTimeCode(1));
      controller.SetFreeCameraMatrices(gfCam.GetTransform().GetInverse(),
                                       gfCam.GetFrustum().ComputeProjectionMatrix());
    }
    HdEngine engine;
    const auto tasks = controller.GetRenderingTaskPaths();
    uint64_t generation = 0;
    auto phase = [&](const char *name, bool blocked, const char *expectedOwner = "") {
      std::cout << "HDCYCLES_RECOVERY_PHASE_BEGIN " << name << std::endl;
      sceneIndices.stageSceneIndex->ApplyPendingUpdates();
      const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(90);
      int iterations = 0, blockedObservations = 0;
      VtDictionary stats;
      for (;;) {
        engine.Execute(index.get(), tasks);
        ++iterations;
        stats = delegate->GetRenderStats();
        if (Stat<std::string>(stats, "cycles:device_type") != "CPU" ||
            !Stat<bool>(stats, "cycles:session_owned"))
          throw std::runtime_error("Gate requires the actual owned CPU Session");
        const uint64_t current = Stat<uint64_t>(stats, "cycles:session_generation");
        if (!current || (generation && current != generation))
          throw std::runtime_error("Native Session was replaced during the edit sequence");
        generation = current;
        const int error = Stat<int>(stats, "huskErrorStatus");
        if (blocked) {
          if (error != 1) throw std::runtime_error(std::string(name) + " failed to stay blocked");
          const auto annotation = Stat<std::string>(stats, "renderProgressAnnotation");
          if (annotation.find(expectedOwner) == std::string::npos)
            throw std::runtime_error(std::string(name) + " diagnostic did not name remaining bad prim: " + annotation);
          if (++blockedObservations == 5) break;
        }
        else {
          if (error) throw std::runtime_error(std::string(name) + " did not recover: " +
              Stat<std::string>(stats, "renderProgressAnnotation"));
          if (controller.IsConverged()) break;
        }
        if (std::chrono::steady_clock::now() >= deadline)
          throw std::runtime_error(std::string(name) + " exceeded its 90 second deadline");
        std::this_thread::sleep_for(std::chrono::milliseconds(25));
      }
      JsObject result{{"name", JsValue(name)}, {"blocked", JsValue(blocked)},
        {"iterations", JsValue(iterations)}, {"blocked_observations", JsValue(blockedObservations)},
        {"husk_error_status", JsValue(Stat<int>(stats, "huskErrorStatus"))},
        {"annotation", JsValue(Stat<std::string>(stats, "renderProgressAnnotation"))},
        {"session_generation", JsValue(generation)}, {"device", JsValue("CPU")}};
      if (!blocked) {
        const std::string filename = std::string(name) + ".pfm";
        WriteImage(controller.GetRenderOutput(HdAovTokens->color), out / filename);
        result["image"] = JsValue(filename);
      }
      phases.emplace_back(result);
      persist();
      std::cout << "HDCYCLES_RECOVERY_PHASE_END " << name << std::endl;
    };
    phase("valid_initial", false);
    Roughness(stage, A, false);
    phase("material_a_invalid", true, "/Looks/NativeA");
    Roughness(stage, A, true);
    phase("material_a_recovered", false);
    // Both authoring edits precede the next Hydra sync, so both prims must be
    // rejected in that same sync. Do not use USD queries inside SdfChangeBlock.
    Roughness(stage, A, false);
    Roughness(stage, B, false);
    phase("materials_ab_invalid", true, "/Looks/Native");
    Roughness(stage, A, true);
    phase("material_a_fixed_b_blocked", true, "/Looks/NativeB");
    Roughness(stage, B, true);
    phase("materials_recovered", false);
    Roughness(stage, A, false);
    Filter(stage, false);
    phase("material_a_and_filter_invalid", true, "/scene/");
    Roughness(stage, A, true);
    phase("material_a_fixed_filter_blocked", true, "/World/Light0");
    Filter(stage, true);
    phase("all_recovered", false);
    auto color = UsdShadeShader(stage->GetPrimAtPath(A)).GetInput(TfToken("base_color"));
    color.Set(GfVec3f(.05f, .8f, .15f));
    phase("color_edit_causal", false);
    color.Set(GfVec3f(.8f, .15f, .05f));
    phase("color_restored", false);
    receipt["passed"] = JsValue(true);
    persist();
    return 0;
  }
  catch (const std::exception &error) {
    receipt["error"] = JsValue(std::string(error.what()));
    persist();
    std::cerr << "HDCYCLES_RECOVERY_FAILED " << error.what() << std::endl;
    return 1;
  }
}
