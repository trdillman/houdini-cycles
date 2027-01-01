/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "plugin.h"
#include "render_delegate.h"
#include "util/log.h"
#include "util/path.h"

#include <pxr/base/arch/fileSystem.h>
#include <pxr/base/arch/symbols.h>
#include <pxr/base/tf/diagnostic.h>
#include <pxr/base/tf/getenv.h>
#include <pxr/base/plug/plugin.h>
#include <pxr/base/plug/thisPlugin.h>
#include <pxr/base/tf/envSetting.h>
#include <pxr/imaging/hd/rendererPluginRegistry.h>

#include <cstdarg>
#include <cstdio>

PXR_NAMESPACE_OPEN_SCOPE

namespace {

bool VolumeDiagnosticsEnabled()
{
  const std::string value = TfGetenv("HDCYCLES_VOLUME_DIAGNOSTICS");
  return !value.empty() && value[0] != '0';
}

bool GpuDiagnosticsEnabled()
{
  const std::string value = TfGetenv("HDCYCLES_GPU_DIAGNOSTICS");
  return !value.empty() && value[0] != '0';
}

void GpuDiagnosticsWrite(const char *format, ...)
{
  if (!GpuDiagnosticsEnabled()) {
    return;
  }

  char message[4096];
  va_list args;
  va_start(args, format);
  std::vsnprintf(message, sizeof(message), format, args);
  va_end(args);

  std::fputs(message, stderr);
  std::fflush(stderr);

  const std::string path = TfGetenv("HDCYCLES_GPU_DIAGNOSTICS_FILE");
  if (!path.empty()) {
    if (FILE *file = std::fopen(path.c_str(), "a")) {
      std::fputs(message, file);
      std::fflush(file);
      std::fclose(file);
    }
  }
}

bool LightDiagnosticsEnabled()
{
  const std::string value = TfGetenv("HDCYCLES_LIGHT_DIAGNOSTICS");
  return !value.empty() && value[0] != '0';
}

std::string GpuDiagnosticCyclesUserPath()
{
  if (!GpuDiagnosticsEnabled()) {
    return "";
  }
  return TfGetenv("HDCYCLES_GPU_DIAGNOSTIC_CYCLES_USER_PATH");
}

}  // namespace

TF_DEFINE_ENV_SETTING(CYCLES_LOGGING, false, "Enable Cycles logging")
TF_DEFINE_ENV_SETTING(CYCLES_LOGGING_LEVEL, "warning", "Cycles logging level")

HdCyclesPlugin::HdCyclesPlugin()
{
  GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS plugin_ctor_enter\n");
  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_VOLUME_DIAGNOSTICS plugin_ctor_enter env=%s\n",
                 TfGetenv("HDCYCLES_VOLUME_DIAGNOSTICS").c_str());
    std::fflush(stderr);
    TF_WARN("HDCYCLES_VOLUME_DIAGNOSTICS plugin_ctor_enter env=%s",
            TfGetenv("HDCYCLES_VOLUME_DIAGNOSTICS").c_str());
  }

  const PlugPluginPtr plugin = PLUG_THIS_PLUGIN;
  if (GpuDiagnosticsEnabled()) {
    std::string loadedLibraryPath;
    PXR_NS::ArchGetAddressInfo(reinterpret_cast<void *>(&GpuDiagnosticsWrite),
                             &loadedLibraryPath,
                             nullptr,
                             nullptr,
                             nullptr);
    GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS plugin_library path=%s\n",
                        loadedLibraryPath.c_str());
    GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS plugin_declared path=%s\n",
                        plugin->GetPath().c_str());
  }
  // Initialize Cycles paths relative to the plugin resource path
  std::string rootPath = PXR_NS::ArchAbsPath(plugin->GetResourcePath());
  if (LightDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_LIGHT_DIAGNOSTICS plugin_ctor_enter resource_path=%s root_path=%s\n",
                 plugin->GetResourcePath().c_str(),
                 rootPath.c_str());
    std::fflush(stderr);
  }
  const std::string gpuDiagnosticUserPath = GpuDiagnosticCyclesUserPath();
  GpuDiagnosticsWrite(
      "HDCYCLES_GPU_DIAGNOSTICS plugin_before_path_init resource=%s root=%s user=%s\n",
      plugin->GetResourcePath().c_str(),
      rootPath.c_str(),
      gpuDiagnosticUserPath.c_str());
  if (!gpuDiagnosticUserPath.empty()) {
    CCL_NS::path_init(std::move(rootPath), gpuDiagnosticUserPath);
  }
  else {
    CCL_NS::path_init(std::move(rootPath));
  }
  GpuDiagnosticsWrite(
      "HDCYCLES_GPU_DIAGNOSTICS plugin_after_path_init user=%s\n",
      gpuDiagnosticUserPath.c_str());

  if (TfGetEnvSetting(CYCLES_LOGGING)) {
    CCL_NS::log_level_set(TfGetEnvSetting(CYCLES_LOGGING_LEVEL));
  }
  GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS plugin_ctor_complete\n");
}

HdCyclesPlugin::~HdCyclesPlugin() {}

#if PXR_VERSION < 2302
bool HdCyclesPlugin::IsSupported() const
{
  if (LightDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_LIGHT_DIAGNOSTICS IsSupported pxr_version=%d returning=true\n",
                 PXR_VERSION);
    std::fflush(stderr);
  }
  return true;
}
#else
bool HdCyclesPlugin::IsSupported(bool gpuEnabled) const
{
  if (LightDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_LIGHT_DIAGNOSTICS IsSupported pxr_version=%d gpu_enabled=%d returning=true\n",
                 PXR_VERSION,
                 int(gpuEnabled));
    std::fflush(stderr);
  }
  return true;
}
#endif

HdRenderDelegate *HdCyclesPlugin::CreateRenderDelegate()
{
  return CreateRenderDelegate({});
}

HdRenderDelegate *HdCyclesPlugin::CreateRenderDelegate(const HdRenderSettingsMap &settingsMap)
{
  GpuDiagnosticsWrite(
      "HDCYCLES_GPU_DIAGNOSTICS create_render_delegate_enter settings=%zu\n",
      settingsMap.size());
  std::string deviceError;
  if (!HD_CYCLES_NS::HdCyclesDelegate::ValidateDeviceSettings(settingsMap, &deviceError)) {
    TF_RUNTIME_ERROR("%s", deviceError.c_str());
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS create_render_delegate_rejected reason=unavailable_explicit_device\n");
    return nullptr;
  }
  HdRenderDelegate *delegate = new HD_CYCLES_NS::HdCyclesDelegate(settingsMap);
  GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS create_render_delegate_return delegate=%p\n",
                      static_cast<void *>(delegate));
  return delegate;
}

void HdCyclesPlugin::DeleteRenderDelegate(HdRenderDelegate *renderDelegate)
{
  delete renderDelegate;
}

// USD's type system accounts for namespace, so we'd have to register our name as
// HdCycles::HdCyclesPlugin in plugInfo.json, which isn't all that bad for JSON,
// but those colons may cause issues for any USD specific tooling. So just put our
// plugin class in the pxr namespace (which USD's type system will elide).
TF_REGISTRY_FUNCTION(TfType)
{
  HdRendererPluginRegistry::Define<PXR_NS::HdCyclesPlugin>();
}

PXR_NAMESPACE_CLOSE_SCOPE
