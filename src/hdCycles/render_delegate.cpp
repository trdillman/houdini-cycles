/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "render_delegate.h"
#include "deep_products.h"
#include "dielectric_priority_setting.h"
#include "device_selection_util.h"
#include "camera.h"
#include "curves.h"
#include "field.h"
#include "instancer.h"
#include "light.h"
#include "material.h"
#include "mesh.h"
#include "node_util.h"
#include "pointcloud.h"
#include "render_buffer.h"
#include "render_pass.h"
#include "session.h"
#include "temporal_denoise.h"
#include "aov_denoise.h"
#include "volume.h"
#include "bvh/params.h"
#include "scene/film.h"
#include "scene/integrator.h"
#include "scene/scene.h"
#include "scene/scene_attributes.h"
#include "session/session.h"

#include <pxr/base/tf/getenv.h>
#include <pxr/base/arch/systemInfo.h>
#include <pxr/base/tf/stringUtils.h>
#include <pxr/imaging/hd/extComputation.h>
#include <pxr/imaging/hd/renderIndex.h>
#include <pxr/imaging/hd/renderSettings.h>
#include <pxr/imaging/hd/utils.h>
#include <pxr/imaging/hgi/tokens.h>

#include <cctype>
#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <limits>
#include <sstream>

HDCYCLES_NAMESPACE_OPEN_SCOPE

TF_DEFINE_PUBLIC_TOKENS(HdCyclesRenderSettingsTokens, HD_CYCLES_RENDER_SETTINGS_TOKENS);

// clang-format off
TF_DEFINE_PRIVATE_TOKENS(_tokens,
    (cycles)
    (openvdbAsset)
);
// clang-format on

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
const TfToken kCryptomatteObjectAov("cryptomatte_object");
const TfToken kCryptomatteObject01Aov("cryptomatte_object01");
const TfToken kCryptomatteMaterialAov("cryptomatte_material");
const TfToken kCryptomatteMaterial01Aov("cryptomatte_material01");
const TfToken kCryptomatteAssetAov("cryptomatte_asset");
const TfToken kCryptomatteAsset01Aov("cryptomatte_asset01");

const TfTokenVector kSupportedRPrimTypes = {
    HdPrimTypeTokens->basisCurves,
    HdPrimTypeTokens->mesh,
    HdPrimTypeTokens->points,
#ifdef WITH_OPENVDB
    HdPrimTypeTokens->volume,
#endif
};

const TfTokenVector kSupportedSPrimTypes = {
    HdPrimTypeTokens->camera,
    HdPrimTypeTokens->material,
    HdPrimTypeTokens->diskLight,
    HdPrimTypeTokens->distantLight,
    HdPrimTypeTokens->domeLight,
    HdPrimTypeTokens->rectLight,
    HdPrimTypeTokens->sphereLight,
    HdPrimTypeTokens->cylinderLight,
    HdPrimTypeTokens->extComputation,
};

const TfTokenVector kSupportedBPrimTypes = {
    HdPrimTypeTokens->renderBuffer,
    HdPrimTypeTokens->renderSettings,
#ifdef WITH_OPENVDB
    _tokens->openvdbAsset,
#endif
};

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

int TextureResolutionLimit(const int targetMb)
{
  if (targetMb == 0) {
    return 0;
  }
  if (targetMb <= 512) {
    return 64;
  }
  if (targetMb <= 4096) {
    return 2048;
  }
  return 4096;
}

std::string GetDeviceId(const HdRenderSettingsMap &settings)
{
  const HdRenderSettingsMap::const_iterator it = settings.find(HdCyclesRenderSettingsTokens->deviceId);
  if (it == settings.end()) {
    return TfGetenv("CYCLES_DEVICE_ID");
  }
  return VtValue::Cast<std::string>(it->second).GetWithDefault(std::string());
}

std::string GetDeviceType(const HdRenderSettingsMap &settings)
{
  std::string deviceType = Device::string_from_type(DEVICE_CPU);
  HdRenderSettingsMap::const_iterator it =
      settings.find(HdCyclesRenderSettingsTokens->device);
  if (it == settings.end()) {
    it = settings.find(TfToken("cycles:device_type"));
  }
  if (it != settings.end()) {
    deviceType = VtValue::Cast<std::string>(it->second).GetWithDefault(deviceType);
  }
  else {
    const std::string deviceTypeEnv = TfGetenv("CYCLES_DEVICE");
    if (!deviceTypeEnv.empty()) {
      deviceType = deviceTypeEnv;
    }
  }
  std::transform(deviceType.begin(), deviceType.end(), deviceType.begin(), ::toupper);
  return deviceType;
}

void GpuDiagnosticsWrite(const char *format, ...)
{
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
      std::fclose(file);
    }
  }
}

bool EnvFlagEnabled(const char *name, const bool fallback = false)
{
  std::string value = TfGetenv(name);
  if (value.empty()) {
    return fallback;
  }
  std::transform(value.begin(), value.end(), value.begin(), [](unsigned char ch) {
    return static_cast<char>(std::tolower(ch));
  });
  return value == "1" || value == "true" || value == "yes" || value == "on";
}

int EnvIntClamped(const char *name, const int fallback, const int minValue, const int maxValue)
{
  const std::string value = TfGetenv(name);
  if (value.empty()) {
    return fallback;
  }

  try {
    size_t consumed = 0;
    const int parsed = std::stoi(value, &consumed);
    if (consumed != value.size()) {
      TF_WARN("Ignoring invalid integer environment value %s=%s", name, value.c_str());
      return fallback;
    }
    return std::min(std::max(minValue, parsed), maxValue);
  }
  catch (...) {
    TF_WARN("Ignoring invalid integer environment value %s=%s", name, value.c_str());
    return fallback;
  }
}

int IprMaxSamples()
{
  return EnvIntClamped("HDCYCLES_IPR_MAX_SAMPLES", Integrator::MAX_SAMPLES, 1, Integrator::MAX_SAMPLES);
}

int IprDefaultSamples()
{
  return EnvIntClamped("HDCYCLES_IPR_DEFAULT_SAMPLES", std::min(64, IprMaxSamples()), 1, IprMaxSamples());
}

bool IprCyclesDisplayDriverEnabled()
{
  return EnvFlagEnabled("HDCYCLES_IPR_CYCLES_DISPLAY_DRIVER", true);
}

void GpuDiagnosticsLogDevice(const char *label, const DeviceInfo &info)
{
  GpuDiagnosticsWrite(
      "HDCYCLES_GPU_DIAGNOSTICS %s type=%s id=%s description=%s num=%d "
      "display=%s gpuQueue=%s nanovdb=%s multiCount=%zu error=%s\n",
      label,
      Device::string_from_type(info.type).c_str(),
      info.id.c_str(),
      info.description.c_str(),
      info.num,
      info.display_device ? "true" : "false",
      info.has_gpu_queue ? "true" : "false",
      info.has_nanovdb ? "true" : "false",
      info.multi_devices.size(),
      info.error_msg.c_str());
}

const char *VolumeDiagnosticsOpenVDBState()
{
#ifdef WITH_OPENVDB
  return "true";
#else
  return "false";
#endif
}

std::string TrimWhitespace(std::string value)
{
  const auto isNotSpace = [](unsigned char ch) { return !std::isspace(ch); };
  value.erase(value.begin(), std::find_if(value.begin(), value.end(), isNotSpace));
  value.erase(std::find_if(value.rbegin(), value.rend(), isNotSpace).base(), value.end());
  return value;
}

std::vector<std::string> SplitString(const std::string &input, const char delim)
{
  std::vector<std::string> parts;
  std::stringstream ss(input);
  std::string item;
  while (std::getline(ss, item, delim)) {
    item = TrimWhitespace(item);
    if (!item.empty()) {
      parts.push_back(std::move(item));
    }
  }
  return parts;
}

bool IsMultiOrAutoDeviceSpec(const std::string &spec)
{
  return spec == "AUTO" || spec.find('+') != std::string::npos ||
         spec.find(',') != std::string::npos || spec.find(':') != std::string::npos;
}

struct DeviceSelectionResult {
  vector<DeviceInfo> devices;
  bool isMultiSpec = false;
  bool isAuto = false;
  bool isExplicitHybridCpu = false;
  bool singleCpuOnly = false;
  bool hasError = false;
  std::string errorMessage;
  DeviceType primaryType = DEVICE_CPU;
};

void AppendUniqueDevice(vector<DeviceInfo> &out, const DeviceInfo &candidate)
{
  const auto existing = std::find_if(out.begin(), out.end(), [&](const DeviceInfo &item) {
    return item.type == candidate.type && item.id == candidate.id;
  });
  if (existing == out.end()) {
    out.push_back(candidate);
  }
}

DeviceSelectionResult ResolveDeviceSelection(const std::string &rawSpec,
                                             const std::string &requestedDeviceId)
{
  DeviceSelectionResult result;
  std::string spec = TrimWhitespace(rawSpec);
  std::transform(spec.begin(), spec.end(), spec.begin(), [](unsigned char ch) {
    return static_cast<char>(std::toupper(ch));
  });

  if (spec.empty()) {
    spec = "CPU";
  }

  if (spec == "AUTO") {
    result.isAuto = true;
    for (const DeviceType candidate : {DEVICE_OPTIX, DEVICE_CUDA, DEVICE_CPU}) {
      vector<DeviceInfo> avail = Device::available_devices(DEVICE_MASK(candidate));
      if (!avail.empty()) {
        result.primaryType = candidate;
        result.devices = std::move(avail);
        break;
      }
    }
    result.singleCpuOnly = (result.primaryType == DEVICE_CPU);
    if (!requestedDeviceId.empty()) {
      const auto it = std::find_if(result.devices.begin(),
                                   result.devices.end(),
                                   [&](const DeviceInfo &info) { return info.id == requestedDeviceId; });
      if (it == result.devices.end()) {
        result.devices.clear();
        result.hasError = true;
        result.errorMessage = TfStringPrintf(
            "Cycles device affinity '%s' is unavailable for AUTO selection.",
            requestedDeviceId.c_str());
      }
      else {
        const DeviceInfo selected = *it;
        result.devices.assign(1, selected);
      }
    }
    return result;
  }

  result.isMultiSpec = IsMultiOrAutoDeviceSpec(spec);

  if (!result.isMultiSpec) {
    result.primaryType = Device::type_from_string(spec.c_str());
    result.singleCpuOnly = (result.primaryType == DEVICE_CPU);
    vector<DeviceInfo> avail = Device::available_devices(DEVICE_MASK(result.primaryType));
    if (!requestedDeviceId.empty()) {
      const auto ids = SplitString(requestedDeviceId, ',');
      if (ids.size() <= 1) {
        const auto selected = std::find_if(
            avail.begin(),
            avail.end(),
            [&](const DeviceInfo &info) { return info.id == requestedDeviceId; });
        if (selected == avail.end()) {
          result.hasError = true;
          result.errorMessage = TfStringPrintf(
              "Cycles device affinity '%s' is unavailable for device type %s.",
              requestedDeviceId.c_str(),
              Device::string_from_type(result.primaryType).c_str());
          return result;
        }
        result.devices.assign(1, *selected);
      }
      else {
        result.isMultiSpec = true;
        for (const std::string &id : ids) {
          const auto selected = std::find_if(
              avail.begin(), avail.end(), [&](const DeviceInfo &info) { return info.id == id; });
          if (selected == avail.end()) {
            result.hasError = true;
            result.errorMessage = TfStringPrintf(
                "Cycles device affinity '%s' is unavailable for device type %s.",
                id.c_str(),
                Device::string_from_type(result.primaryType).c_str());
            return result;
          }
          AppendUniqueDevice(result.devices, *selected);
        }
      }
    }
    else {
      result.devices = std::move(avail);
    }
    return result;
  }

  // Parse multi-GPU / hybrid mask such as:
  //   OPTIX+CPU, CUDA+CPU, OPTIX:0,1, CUDA:0,1+CPU, OPTIX:0+OPTIX:1
  bool hasGpu = false;
  bool hasCpu = false;
  DeviceType lastType = DEVICE_NONE;

  std::string normalized = spec;
  std::replace(normalized.begin(), normalized.end(), ',', '+');
  const auto tokens = SplitString(normalized, '+');
  if (tokens.empty()) {
    result.hasError = true;
    result.errorMessage = TfStringPrintf("Empty Cycles device mask '%s'.", rawSpec.c_str());
    return result;
  }

  for (const std::string &token : tokens) {
    const bool isAllDigits =
        !token.empty() &&
        std::all_of(token.begin(), token.end(), [](unsigned char ch) { return std::isdigit(ch); });

    DeviceType tokenType = DEVICE_NONE;
    bool hasIndex = false;
    int deviceIndex = -1;

    if (isAllDigits) {
      if (lastType == DEVICE_NONE) {
        result.hasError = true;
        result.errorMessage = TfStringPrintf(
            "Device index '%s' in mask '%s' has no preceding device type.",
            token.c_str(),
            rawSpec.c_str());
        return result;
      }
      tokenType = lastType;
      hasIndex = true;
      if (!cycles_houdini::ParseDeviceIndex(token, deviceIndex)) {
        result.hasError = true;
        result.errorMessage = TfStringPrintf("Device index '%s' exceeds the supported range.",
                                            token.c_str());
        return result;
      }
    }
    else {
      const size_t colonPos = token.find(':');
      const std::string typeName =
          (colonPos == std::string::npos) ? token : token.substr(0, colonPos);
      tokenType = Device::type_from_string(typeName.c_str());
      if (tokenType == DEVICE_NONE) {
        result.hasError = true;
        result.errorMessage = TfStringPrintf(
            "Unknown device type '%s' in Cycles device mask '%s'.",
            typeName.c_str(),
            rawSpec.c_str());
        return result;
      }
      if (colonPos != std::string::npos) {
        const std::string indexStr = token.substr(colonPos + 1);
        const bool validIndex = cycles_houdini::ParseDeviceIndex(indexStr, deviceIndex);
        if (!validIndex) {
          result.hasError = true;
          result.errorMessage = TfStringPrintf(
              "Invalid device index '%s' in Cycles device mask '%s'.",
              indexStr.c_str(),
              rawSpec.c_str());
          return result;
        }
        hasIndex = true;
      }
    }

    lastType = tokenType;
    if (result.primaryType == DEVICE_CPU && tokenType != DEVICE_CPU) {
      result.primaryType = tokenType;
    }

    const vector<DeviceInfo> avail = Device::available_devices(DEVICE_MASK(tokenType));
    if (avail.empty()) {
      result.hasError = true;
      result.errorMessage = TfStringPrintf(
          "No compatible %s device is available for mask '%s'.",
          Device::string_from_type(tokenType).c_str(),
          rawSpec.c_str());
      return result;
    }

    if (hasIndex) {
      if (deviceIndex < 0 || static_cast<size_t>(deviceIndex) >= avail.size()) {
        result.hasError = true;
        result.errorMessage = TfStringPrintf(
            "Device %s:%d is out of range (%zu available) in mask '%s'.",
            Device::string_from_type(tokenType).c_str(),
            deviceIndex,
            avail.size(),
            rawSpec.c_str());
        return result;
      }
      AppendUniqueDevice(result.devices, avail[static_cast<size_t>(deviceIndex)]);
    }
    else {
      for (const DeviceInfo &info : avail) {
        AppendUniqueDevice(result.devices, info);
      }
    }

    if (tokenType == DEVICE_CPU) {
      hasCpu = true;
    }
    else {
      hasGpu = true;
    }
  }

  result.isExplicitHybridCpu = hasGpu && hasCpu;
  result.singleCpuOnly = hasCpu && !hasGpu;
  return result;
}

SessionParams GetSessionParams(const HdRenderSettingsMap &settings)
{
  SessionParams params;
  params.threads = 0;
  std::string executable = ArchGetExecutablePath();
  executable = executable.substr(executable.find_last_of("/\\") + 1);
  std::transform(executable.begin(), executable.end(), executable.begin(), [](unsigned char ch) {
    return static_cast<char>(std::tolower(ch));
  });
  params.background = executable == "husk" || executable == "husk.exe";
  // Cycles' tiled render path assembles on disk instead of writing Hydra output tiles.
  params.use_auto_tile = false;
  params.use_resolution_divider = false;
  params.pixel_size = 1;

  HdRenderSettingsMap::const_iterator it;

  it = settings.find(TfToken("cycles:viewport:pixel_size"));
  if (it != settings.end()) {
    params.pixel_size = std::min(
        std::max(1, VtValue::Cast<int>(it->second).GetWithDefault(1)), 4);
  }

  // Pull all setting that contribute to device creation first
  it = settings.find(HdCyclesRenderSettingsTokens->threads);
  if (it != settings.end()) {
    params.threads = VtValue::Cast<int>(it->second).GetWithDefault(params.threads);
  }

  const std::string deviceType = GetDeviceType(settings);
  const std::string requestedDeviceId = GetDeviceId(settings);
  const DeviceSelectionResult selection = ResolveDeviceSelection(deviceType, requestedDeviceId);
  const DeviceType requestedDeviceType = selection.primaryType;

  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS device_request settingOrEnv=%s env_CYCLES_DEVICE=%s "
        "requestedType=%s requestedId=%s multiSpec=%d hybridCpu=%d threads=%d background=%s\n",
        deviceType.c_str(),
        TfGetenv("CYCLES_DEVICE").c_str(),
        Device::string_from_type(requestedDeviceType).c_str(),
        requestedDeviceId.c_str(),
        selection.isMultiSpec ? 1 : 0,
        selection.isExplicitHybridCpu ? 1 : 0,
        params.threads,
        params.background ? "true" : "false");
  }

  vector<DeviceInfo> devices = selection.devices;
  if (selection.hasError) {
    TF_RUNTIME_ERROR("%s", selection.errorMessage.c_str());
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite(
          "HDCYCLES_GPU_DIAGNOSTICS requested_device_error type=%s id=%s err=%s fallback=CPU\n",
          deviceType.c_str(),
          requestedDeviceId.c_str(),
          selection.errorMessage.c_str());
    }
    devices.clear();
  }
  else if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS requested_available_count type=%s count=%zu\n",
        Device::string_from_type(requestedDeviceType).c_str(),
        devices.size());
    for (size_t i = 0; i < devices.size(); ++i) {
      GpuDiagnosticsLogDevice("requested_available_device", devices[i]);
    }
  }

  if (devices.empty()) {
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite(
          "HDCYCLES_GPU_DIAGNOSTICS requested_device_unavailable type=%s fallback=CPU\n",
          deviceType.c_str());
    }
    devices = Device::available_devices(DEVICE_MASK_CPU);
    if (!devices.empty()) {
      params.device = devices.front();
      if (GpuDiagnosticsEnabled()) {
        GpuDiagnosticsLogDevice("selected_fallback_device", params.device);
      }
    }
    else if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS fallback_cpu_unavailable\n");
    }
  }
  else {
    // Cycles' Device::get_multi_device disables CPU subdevices when background==false.
    // Preserve explicit hybrid requests (e.g. OPTIX+CPU, CUDA+CPU) without altering
    // SessionParams::background or Hydra output-driver tile mode.
    const bool keepHybridCpu = params.background || selection.isExplicitHybridCpu;
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite(
          "HDCYCLES_GPU_DIAGNOSTICS before_multi_device count=%zu keepHybridCpu=%d\n",
          devices.size(),
          keepHybridCpu ? 1 : 0);
    }
    params.device = Device::get_multi_device(devices, params.threads, keepHybridCpu);
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS after_multi_device\n");
      GpuDiagnosticsLogDevice("selected_requested_device", params.device);
      for (size_t i = 0; i < params.device.multi_devices.size(); ++i) {
        GpuDiagnosticsLogDevice("selected_multi_subdevice", params.device.multi_devices[i]);
      }
    }
  }

  params.denoise_device = params.device;

  return params;
}

std::string GetNamespacedSettingString(const VtDictionary &settings, const char *name)
{
  const auto it = settings.find(name);
  if (it == settings.end()) {
    return {};
  }
  if (it->second.IsHolding<std::string>()) {
    return it->second.UncheckedGet<std::string>();
  }
  if (it->second.IsHolding<TfToken>()) {
    return it->second.UncheckedGet<TfToken>().GetString();
  }
  return {};
}

class HdCyclesRenderSettingsProbe final : public HdRenderSettings {
 public:
  HdCyclesRenderSettingsProbe(const SdfPath &id, std::atomic<size_t> &count)
      : HdRenderSettings(id), _count(count)
  {
    if (!id.IsEmpty()) ++_count;
  }

  ~HdCyclesRenderSettingsProbe() override
  {
    if (!GetId().IsEmpty()) --_count;
  }

 private:
  std::atomic<size_t> &_count;


 protected:
  void _Sync(HdSceneDelegate *sceneDelegate,
             HdRenderParam *renderParam,
             const HdDirtyBits *dirtyBits) override
  {
    const VtDictionary &settings = GetNamespacedSettings();
    const std::string device = GetNamespacedSettingString(settings, "cycles:device");
    const std::string deviceId = GetNamespacedSettingString(settings, "cycles:device_id");
    auto *cyclesSession = static_cast<HdCyclesSession *>(renderParam);
    // Solaris may mutate the scene index during parallel Bprim sync. Never
    // traverse it here. Use Hydra's synced active flag and delegate-local count.
    const bool active = IsActive();
    const size_t count = _count.load();
    const bool solePrimFallback =
        count == 1 && !GetId().IsEmpty() && IsValid() && !active;
    const bool eligible = active || solePrimFallback;
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite(
          "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=render_settings_sync id=%s eligible=%s "
          "active=%s sole_prim_fallback=%s render_settings_prim_count=%zu "
          "valid=%s settings=%zu "
          "dirty=%u scene_content=%llu device=%s device_id=%s\n",
          GetId().GetText(),
          eligible ? "true" : "false",
          active ? "true" : "false",
          solePrimFallback ? "true" : "false",
          count,
          IsValid() ? "true" : "false",
          settings.size(),
          static_cast<unsigned int>(*dirtyBits),
          static_cast<unsigned long long>(cyclesSession->GetSceneContentVersion()),
          device.c_str(),
          deviceId.c_str());
    }

    if (!eligible || !IsValid()) {
      return;
    }

    auto *const delegate = static_cast<HdCyclesDelegate *>(
        sceneDelegate->GetRenderIndex().GetRenderDelegate());
    const std::pair<const char *, VtValue> checkpointDefaults[] = {
        {"cycles:checkpoint_file", VtValue(std::string())},
        {"cycles:checkpoint_identity", VtValue(std::string())},
        {"cycles:checkpoint_resume", VtValue(false)},
        {"cycles:checkpoint_interval", VtValue(60.0)},
        {"cycles:checkpoint_max_mb", VtValue(8192)}};
    for (const auto &entry : checkpointDefaults) {
      const auto setting = settings.find(entry.first);
      delegate->SetRenderSetting(TfToken(entry.first),
                                setting != settings.end() ? setting->second : entry.second);
    }
    const std::pair<const char *, VtValue> bakeDefaults[] = {
        {"cycles:bake:target", VtValue(std::string())},
        {"cycles:bake:uv_map", VtValue(std::string())},
        {"cycles:bake:sources", VtValue(std::string())},
        {"cycles:bake:cage", VtValue(std::string())},
        {"cycles:bake:instance", VtValue(0)}, {"cycles:bake:udim", VtValue(1001)},
        {"cycles:bake:cage_extrusion", VtValue(0.0f)},
        {"cycles:bake:max_distance", VtValue(0.0f)},
        {"cycles:bake:normal_space", VtValue(std::string("world"))}};
    for (const auto &entry : bakeDefaults) {
      const auto setting = settings.find(entry.first);
      delegate->SetRenderSetting(TfToken(entry.first),
                                setting != settings.end() ? setting->second : entry.second);
    }
    const auto materialOverride = settings.find("cycles:material_override");
    delegate->SetRenderSetting(TfToken("cycles:material_override"),
        materialOverride != settings.end() ? materialOverride->second : VtValue(std::string()));
    for (const char *key : {"cycles:hud:enabled", "cycles:vram_limit_mb", "cycles:out_of_core"}) {
      const auto setting = settings.find(key);
      if (setting != settings.end()) {
        delegate->SetRenderSetting(TfToken(key), setting->second);
      }
    }
    if (delegate->IsDisplaySupported()) {
      // Husk already resolves sampling overrides before calling SetRenderSetting.
      for (const char *key : {"cycles:samples", "cycles:seed", "cycles:use_adaptive_sampling"}) {
        const auto setting = settings.find(key);
        if (setting != settings.end()) {
          delegate->SetRenderSetting(TfToken(key), setting->second);
        }
      }
    }

    const auto applyDeviceSettings = [&]() {
    if (device.empty()) {
      return;
    }
    std::string requestedType = device;
    std::transform(requestedType.begin(), requestedType.end(), requestedType.begin(), ::toupper);
    const bool isMultiOrAuto = IsMultiOrAutoDeviceSpec(requestedType);
    if (deviceId.empty() && requestedType != "CPU" && !isMultiOrAuto) {
      TF_RUNTIME_ERROR("Active Cycles Render Settings prim %s requests device %s without "
                       "cycles:device_id; session replacement was rejected.",
                       GetId().GetText(),
                       device.c_str());
      return;
    }

    HdRenderSettingsMap sessionSettings;
    sessionSettings[HdCyclesRenderSettingsTokens->device] = VtValue(device);
    if (!deviceId.empty()) {
      sessionSettings[HdCyclesRenderSettingsTokens->deviceId] = VtValue(deviceId);
    }
    sessionSettings[HdCyclesRenderSettingsTokens->threads] =
        VtValue(cyclesSession->session->params.threads);
    std::string selectionError;
    if (!HdCyclesDelegate::ValidateDeviceSettings(sessionSettings, &selectionError)) {
      TF_RUNTIME_ERROR("Active Cycles Render Settings prim %s has an invalid device selection: %s; "
                       "the existing session was preserved.",
                       GetId().GetText(), selectionError.c_str());
      return;
    }
    const SessionParams sessionParams = GetSessionParams(sessionSettings);

    const std::string resolvedType = Device::string_from_type(sessionParams.device.type);
    const bool typeMatches = isMultiOrAuto ?
                                 (sessionParams.device.type != DEVICE_NONE) :
                                 (resolvedType == requestedType);
    if (!typeMatches ||
        (!isMultiOrAuto && !deviceId.empty() && sessionParams.device.id != deviceId))
    {
      TF_RUNTIME_ERROR("Active Cycles Render Settings prim %s requested %s/%s but resolved "
                       "%s/%s; session replacement was rejected.",
                       GetId().GetText(),
                       requestedType.c_str(),
                       deviceId.c_str(),
                       Device::string_from_type(sessionParams.device.type).c_str(),
                       sessionParams.device.id.c_str());
      if (GpuDiagnosticsEnabled()) {
        GpuDiagnosticsWrite(
            "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=session_replace_rejected "
            "reason=device_resolution_mismatch requested_type=%s requested_id=%s "
            "resolved_type=%s resolved_id=%s\n",
            requestedType.c_str(),
            deviceId.c_str(),
            Device::string_from_type(sessionParams.device.type).c_str(),
            sessionParams.device.id.c_str());
      }
      return;
    }

    const DeviceInfo &currentDevice = cyclesSession->session->params.device;
    if (currentDevice.type == sessionParams.device.type &&
        currentDevice.id == sessionParams.device.id)
    {
      if (GpuDiagnosticsEnabled()) {
        GpuDiagnosticsWrite(
            "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=session_replace_not_needed "
            "selected_type=%s selected_id=%s\n",
            Device::string_from_type(currentDevice.type).c_str(),
            currentDevice.id.c_str());
      }
      return;
    }

    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite(
          "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=session_replace_begin "
          "requested_type=%s requested_id=%s\n",
          requestedType.c_str(),
          deviceId.c_str());
    }

    /* Scene-authored device settings arrive after delegate construction. Replace only the device
     * identity; rebuilding SessionParams from the device-only map would silently restore Cycles'
     * defaults for samples, time limits, tiles, and every other live session control. */
    SessionParams replacementParams = cyclesSession->session->params;
    replacementParams.device = sessionParams.device;
    replacementParams.denoise_device = sessionParams.device;

    std::string reason;
    if (!cyclesSession->ReplaceOwnedSession(replacementParams, reason)) {
      if (reason != "scene_device_replacement_not_allowed") {
        TF_RUNTIME_ERROR("Active Cycles Render Settings prim %s could not replace the newly "
                         "restarted delegate session: %s.",
                         GetId().GetText(),
                         reason.c_str());
      }
      if (GpuDiagnosticsEnabled()) {
        GpuDiagnosticsWrite(
            "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=session_replace_rejected reason=%s\n",
            reason.c_str());
      }
      return;
    }

    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsLogDevice("active_session_device", cyclesSession->session->device->info);
      const BVHLayoutMask bvhMask =
          cyclesSession->session->device->get_bvh_layout_mask(0);
      GpuDiagnosticsWrite(
          "HDCYCLES_GPU_DIAGNOSTICS active_bvh_layout=%s embree_mask=%d embree_compiled=%d\n",
          bvh_layout_name(cyclesSession->session->scene->params.bvh_layout),
          (bvhMask & BVH_LAYOUT_EMBREE) ? 1 : 0,
#ifdef WITH_EMBREE
          1
#else
          0
#endif
      );
      GpuDiagnosticsWrite(
          "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=session_replace_complete "
          "selected_type=%s selected_id=%s\n",
          Device::string_from_type(sessionParams.device.type).c_str(),
          sessionParams.device.id.c_str());
    }
    };
    applyDeviceSettings();
    auto dielectricPriority = settings.find("cycles:integrator:dielectric_default_priority");
    if (dielectricPriority == settings.end()) dielectricPriority = settings.find("cycles:dielectric_default_priority");
    delegate->SetRenderSetting(TfToken("cycles:integrator:dielectric_default_priority"),
        dielectricPriority != settings.end() ? dielectricPriority->second : VtValue(0));
    const auto temporalSeed = settings.find("cycles:seed");
    if (temporalSeed != settings.end()) {
      delegate->SetRenderSetting(TfToken("cycles:seed"), temporalSeed->second);
    }
    for (const auto &entry : {std::make_pair("cycles:denoising_temporal", VtValue(false)),
                              std::make_pair("cycles:denoising_history_id", VtValue(0))}) {
      const auto setting = settings.find(entry.first);
      delegate->SetRenderSetting(TfToken(entry.first),
                                setting != settings.end() ? setting->second : entry.second);
    }
    for (const auto &entry : {std::make_pair("cycles:scene_frame", "houdini:frame"),
                              std::make_pair("cycles:scene_fps", "houdini:fps")}) {
      auto setting = settings.find(entry.first);
      if (setting == settings.end()) setting = settings.find(entry.second);
      if (setting != settings.end()) delegate->SetRenderSetting(TfToken(entry.first), setting->second);
    }
    bool disableMotionBlur = false;
    if (const auto setting = settings.find("disableMotionBlur"); setting != settings.end()) {
      disableMotionBlur = setting->second.GetWithDefault(false);
    }
    for (const auto &product : GetRenderProducts()) {
      if (product.disableMotionBlur) {
        disableMotionBlur = true;
        break;
      }
    }
    delegate->SetRenderSetting(TfToken("cycles:disable_motion_blur"), VtValue(disableMotionBlur));
    std::vector<DeepRenderProduct> deepProducts;
    std::string deepError;
    if (!ResolveDeepProducts(GetRenderProducts(), deepProducts, deepError)) {
      cyclesSession->session->progress.set_error(deepError);
      TF_RUNTIME_ERROR("%s", deepError.c_str());
    }
    else cyclesSession->SetDeepProducts(deepProducts);
  }
};

}  // namespace

bool HdCyclesDelegate::ValidateDeviceSettings(const HdRenderSettingsMap &settingsMap,
                                              std::string *errorMessage)
{
  const std::string requestedDeviceId = GetDeviceId(settingsMap);
  const std::string requestedDeviceTypeName = GetDeviceType(settingsMap);
  const DeviceSelectionResult selection =
      ResolveDeviceSelection(requestedDeviceTypeName, requestedDeviceId);
  if (selection.hasError) {
    if (errorMessage != nullptr) {
      *errorMessage = selection.errorMessage;
    }
    return false;
  }
  if (selection.singleCpuOnly || !selection.devices.empty()) {
    return true;
  }
  if (errorMessage != nullptr) {
    *errorMessage = TfStringPrintf(
        "Cycles could not create the render delegate because no compatible %s device is "
        "available. Select CPU or repair the GPU driver/runtime; CPU fallback is disabled for "
        "explicit GPU selections.",
        requestedDeviceTypeName.c_str());
  }
  return false;
}

HdCyclesDelegate::HdCyclesDelegate(const HdRenderSettingsMap &settingsMap,
                                   Session *session_,
                                   const bool keep_nodes)
    : HdRenderDelegate()
{
  _deviceId = GetDeviceId(settingsMap);

  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS render_delegate_ctor_enter external_session=%s settings=%zu\n",
        session_ ? "true" : "false",
        settingsMap.size());
  }

  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_VOLUME_DIAGNOSTICS render_delegate_ctor_enter env=%s withOpenVDB=%s\n",
                 TfGetenv("HDCYCLES_VOLUME_DIAGNOSTICS").c_str(),
                 VolumeDiagnosticsOpenVDBState());
    std::fflush(stderr);
    TF_WARN("HDCYCLES_VOLUME_DIAGNOSTICS render_delegate_ctor_enter env=%s withOpenVDB=%s",
            TfGetenv("HDCYCLES_VOLUME_DIAGNOSTICS").c_str(),
            VolumeDiagnosticsOpenVDBState());
  }

  if (session_) {
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS before_hdcycles_session external=true\n");
    }
    _renderParam = std::make_unique<HdCyclesSession>(session_, keep_nodes);
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS after_hdcycles_session external=true\n");
    }
  }
  else {
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS before_get_session_params\n");
    }
    const SessionParams sessionParams = GetSessionParams(settingsMap);
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite(
          "HDCYCLES_GPU_DIAGNOSTICS after_get_session_params type=%s id=%s\n",
          Device::string_from_type(sessionParams.device.type).c_str(),
          sessionParams.device.id.c_str());
      GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS before_hdcycles_session external=false\n");
    }
    const bool allowSceneDeviceReplacement =
        settingsMap.find(HdCyclesRenderSettingsTokens->device) == settingsMap.end() &&
        settingsMap.find(HdCyclesRenderSettingsTokens->deviceId) == settingsMap.end();
    _renderParam = std::make_unique<HdCyclesSession>(sessionParams, allowSceneDeviceReplacement);
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite("HDCYCLES_GPU_DIAGNOSTICS after_hdcycles_session external=false\n");
    }
  }

  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsLogDevice("active_session_device", _renderParam->session->device->info);
    const BVHLayoutMask bvhMask = _renderParam->session->device->get_bvh_layout_mask(0);
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS active_bvh_layout=%s embree_mask=%d embree_compiled=%d\n",
        bvh_layout_name(_renderParam->session->scene->params.bvh_layout),
        (bvhMask & BVH_LAYOUT_EMBREE) ? 1 : 0,
#ifdef WITH_EMBREE
        1
#else
        0
#endif
    );
  }

#if defined(WITH_OPTIX) && !defined(WITH_OPENIMAGEDENOISE)
  _renderParam->session->scene->integrator->set_denoiser_type(DENOISER_OPTIX);
  _renderParam->session->scene->integrator->set_denoise_use_gpu(true);
#endif
  if (settingsMap.find(HdCyclesRenderSettingsTokens->samples) == settingsMap.end()) {
    _renderParam->SetSampleTarget(IprDefaultSamples());
  }
  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=ipr_sample_limits "
        "default=%d max=%d effective=%d settings_has_samples=%d env_default=%s env_max=%s\n",
        IprDefaultSamples(),
        IprMaxSamples(),
        _renderParam->session->params.samples,
        settingsMap.find(HdCyclesRenderSettingsTokens->samples) != settingsMap.end() ? 1 : 0,
        TfGetenv("HDCYCLES_IPR_DEFAULT_SAMPLES").c_str(),
        TfGetenv("HDCYCLES_IPR_MAX_SAMPLES").c_str());
  }

  if (std::getenv("HDCYCLES_IPR_DISPLAY_DIAG") != nullptr) {
    std::fprintf(stderr,
                 "HDCYCLES_IPR_DISPLAY_DIAG event=render_delegate_ipr_env "
                 "display_driver_enabled=%d default_samples=%d max_samples=%d\n",
                 IprCyclesDisplayDriverEnabled() ? 1 : 0,
                 IprDefaultSamples(),
                 IprMaxSamples());
  }

  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_VOLUME_DIAGNOSTICS render_delegate_created env=%s withOpenVDB=%s\n",
                 TfGetenv("HDCYCLES_VOLUME_DIAGNOSTICS").c_str(),
                 VolumeDiagnosticsOpenVDBState());
    std::fflush(stderr);
    TF_WARN("HDCYCLES_VOLUME_DIAGNOSTICS render_delegate_created env=%s withOpenVDB=%s",
            TfGetenv("HDCYCLES_VOLUME_DIAGNOSTICS").c_str(),
            VolumeDiagnosticsOpenVDBState());
  }

  for (const auto &setting : settingsMap) {
    // Skip over the settings known to be used for initialization only
    if (setting.first == HdCyclesRenderSettingsTokens->device ||
        setting.first == HdCyclesRenderSettingsTokens->deviceId ||
        setting.first == HdCyclesRenderSettingsTokens->threads)
    {
      continue;
    }

    SetRenderSetting(setting.first, setting.second);
  }
  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=delegate_ctor_complete scene_content=%llu\n",
        static_cast<unsigned long long>(_renderParam->GetSceneContentVersion()));
  }
}

HdCyclesDelegate::~HdCyclesDelegate() = default;

void HdCyclesDelegate::SetDrivers(const HdDriverVector &drivers)
{
  for (HdDriver *hdDriver : drivers) {
    if (hdDriver->name == HgiTokens->renderDriver && hdDriver->driver.IsHolding<Hgi *>()) {
      _hgi = hdDriver->driver.UncheckedGet<Hgi *>();
      break;
    }
  }
}

bool HdCyclesDelegate::IsDisplaySupported() const
{
#if defined(_WIN32) && defined(WITH_HYDRA_DISPLAY_DRIVER)
  const std::string envValue = TfGetenv("HDCYCLES_IPR_CYCLES_DISPLAY_DRIVER");
  bool isHuskBatch = false;
  if (envValue.empty()) {
    char modulePath[MAX_PATH] = {};
    if (GetModuleFileNameA(nullptr, modulePath, MAX_PATH) > 0) {
      std::string exeName(modulePath);
      std::transform(exeName.begin(), exeName.end(), exeName.begin(), [](unsigned char ch) {
        return static_cast<char>(std::tolower(ch));
      });
      if (exeName.size() >= 8 && exeName.compare(exeName.size() - 8, 8, "husk.exe") == 0) {
        isHuskBatch = true;
      }
    }
  }
  const bool envEnabled = IprCyclesDisplayDriverEnabled() && !isHuskBatch;
  const bool isBatch = _renderParam && _renderParam->session && _renderParam->session->params.background;
  const bool hasHgi = static_cast<bool>(_hgi);
  const bool isOpenGL = hasHgi && _hgi->GetAPIName() == HgiTokens->OpenGL;
  const bool supported = envEnabled && !isBatch && isOpenGL;
  if (std::getenv("HDCYCLES_IPR_DISPLAY_DIAG") != nullptr) {
    std::fprintf(stderr,
                 "HDCYCLES_IPR_DISPLAY_DIAG event=is_display_supported "
                 "env_enabled=%d is_husk=%d is_batch=%d has_hgi=%d is_opengl=%d supported=%d\n",
                 envEnabled ? 1 : 0,
                 isHuskBatch ? 1 : 0,
                 isBatch ? 1 : 0,
                 hasHgi ? 1 : 0,
                 isOpenGL ? 1 : 0,
                 supported ? 1 : 0);
  }
  return supported;
#else
  if (std::getenv("HDCYCLES_IPR_DISPLAY_DIAG") != nullptr) {
    std::fprintf(stderr,
                 "HDCYCLES_IPR_DISPLAY_DIAG event=is_display_supported "
                 "env_enabled=0 has_hgi=0 is_opengl=0 supported=0\n");
  }
  return false;
#endif
}

const TfTokenVector &HdCyclesDelegate::GetSupportedRprimTypes() const
{
  return kSupportedRPrimTypes;
}

const TfTokenVector &HdCyclesDelegate::GetSupportedSprimTypes() const
{
  return kSupportedSPrimTypes;
}

const TfTokenVector &HdCyclesDelegate::GetSupportedBprimTypes() const
{
  return kSupportedBPrimTypes;
}

HdRenderParam *HdCyclesDelegate::GetRenderParam() const
{
  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=get_render_param scene_content=%llu\n",
        static_cast<unsigned long long>(_renderParam->GetSceneContentVersion()));
  }
  return _renderParam.get();
}

HdResourceRegistrySharedPtr HdCyclesDelegate::GetResourceRegistry() const
{
  return HdResourceRegistrySharedPtr();
}

bool HdCyclesDelegate::IsPauseSupported() const
{
  return true;
}

bool HdCyclesDelegate::Pause()
{
  _renderParam->session->set_pause(true);
  return true;
}

bool HdCyclesDelegate::Resume()
{
  _renderParam->session->set_pause(false);
  return true;
}

HdRenderPassSharedPtr HdCyclesDelegate::CreateRenderPass(HdRenderIndex *index,
                                                         const HdRprimCollection &collection)
{
  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=create_render_pass scene_content=%llu\n",
        static_cast<unsigned long long>(_renderParam->GetSceneContentVersion()));
  }
  return HdRenderPassSharedPtr(new HdCyclesRenderPass(index, collection, _renderParam.get()));
}

HdInstancer *HdCyclesDelegate::CreateInstancer(HdSceneDelegate *delegate,
                                               const SdfPath &instancerId
#if PXR_VERSION < 2102
                                               ,
                                               const SdfPath &parentId
#endif
)
{
  return new HdCyclesInstancer(delegate,
                               instancerId
#if PXR_VERSION < 2102
                               ,
                               parentId
#endif
  );
}

void HdCyclesDelegate::DestroyInstancer(HdInstancer *instancer)
{
  delete instancer;
}

HdRprim *HdCyclesDelegate::CreateRprim(const TfToken &typeId,
                                       const SdfPath &rprimId
#if PXR_VERSION < 2102
                                       ,
                                       const SdfPath &instancerId
#endif
)
{
  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=create_rprim type=%s id=%s "
        "scene_content=%llu\n",
        typeId.GetText(),
        rprimId.GetText(),
        static_cast<unsigned long long>(_renderParam->GetSceneContentVersion()));
  }
  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_VOLUME_DIAGNOSTICS create_rprim type=%s id=%s withOpenVDB=%s\n",
                 typeId.GetText(),
                 rprimId.GetText(),
                 VolumeDiagnosticsOpenVDBState());
    std::fflush(stderr);
    TF_WARN("HDCYCLES_VOLUME_DIAGNOSTICS create_rprim type=%s id=%s withOpenVDB=%s",
            typeId.GetText(),
            rprimId.GetText(),
            VolumeDiagnosticsOpenVDBState());
  }

  GpuDiagnosticsWrite("Cycles scene_index name=%s prim=%s type=%s\n", GetRendererDisplayName().c_str(), rprimId.GetText(), typeId.GetText());
  if (typeId == HdPrimTypeTokens->mesh) {
    return new HdCyclesMesh(rprimId
#if PXR_VERSION < 2102
                            ,
                            instancerId
#endif
    );
  }
  if (typeId == HdPrimTypeTokens->basisCurves) {
    return new HdCyclesCurves(rprimId
#if PXR_VERSION < 2102
                              ,
                              instancerId
#endif
    );
  }
  if (typeId == HdPrimTypeTokens->points) {
    return new HdCyclesPoints(rprimId
#if PXR_VERSION < 2102
                              ,
                              instancerId
#endif
    );
  }
#ifdef WITH_OPENVDB
  if (typeId == HdPrimTypeTokens->volume) {
    return new HdCyclesVolume(rprimId
#  if PXR_VERSION < 2102
                              ,
                              instancerId
#  endif
    );
  }
#endif

  TF_CODING_ERROR("Unknown Rprim type %s", typeId.GetText());
  return nullptr;
}

void HdCyclesDelegate::DestroyRprim(HdRprim *rPrim)
{
  delete rPrim;
}

HdSprim *HdCyclesDelegate::CreateSprim(const TfToken &typeId, const SdfPath &sprimId)
{
  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=create_sprim type=%s id=%s "
        "scene_content=%llu\n",
        typeId.GetText(),
        sprimId.GetText(),
        static_cast<unsigned long long>(_renderParam->GetSceneContentVersion()));
  }
  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_VOLUME_DIAGNOSTICS create_sprim type=%s id=%s withOpenVDB=%s\n",
                 typeId.GetText(),
                 sprimId.GetText(),
                 VolumeDiagnosticsOpenVDBState());
    std::fflush(stderr);
    TF_WARN("HDCYCLES_VOLUME_DIAGNOSTICS create_sprim type=%s id=%s withOpenVDB=%s",
            typeId.GetText(),
            sprimId.GetText(),
            VolumeDiagnosticsOpenVDBState());
  }

  if (typeId == HdPrimTypeTokens->camera) {
    return new HdCyclesCamera(sprimId);
  }
  if (typeId == HdPrimTypeTokens->material) {
    return new HdCyclesMaterial(sprimId);
  }
  if (typeId == HdPrimTypeTokens->diskLight || typeId == HdPrimTypeTokens->distantLight ||
      typeId == HdPrimTypeTokens->domeLight || typeId == HdPrimTypeTokens->rectLight ||
      typeId == HdPrimTypeTokens->sphereLight || typeId == HdPrimTypeTokens->cylinderLight)
  {
    return new HdCyclesLight(sprimId, typeId);
  }
  if (typeId == HdPrimTypeTokens->extComputation) {
    return new HdExtComputation(sprimId);
  }

  TF_CODING_ERROR("Unknown Sprim type %s", typeId.GetText());
  return nullptr;
}

HdSprim *HdCyclesDelegate::CreateFallbackSprim(const TfToken &typeId)
{
  return CreateSprim(typeId, SdfPath::EmptyPath());
}

void HdCyclesDelegate::DestroySprim(HdSprim *sPrim)
{
  delete sPrim;
}

HdBprim *HdCyclesDelegate::CreateBprim(const TfToken &typeId, const SdfPath &bprimId)
{
  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=create_bprim type=%s id=%s "
        "scene_content=%llu\n",
        typeId.GetText(),
        bprimId.GetText(),
        static_cast<unsigned long long>(_renderParam->GetSceneContentVersion()));
  }
  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_VOLUME_DIAGNOSTICS create_bprim type=%s id=%s withOpenVDB=%s\n",
                 typeId.GetText(),
                 bprimId.GetText(),
                 VolumeDiagnosticsOpenVDBState());
    std::fflush(stderr);
    TF_WARN("HDCYCLES_VOLUME_DIAGNOSTICS create_bprim type=%s id=%s withOpenVDB=%s",
            typeId.GetText(),
            bprimId.GetText(),
            VolumeDiagnosticsOpenVDBState());
  }

  if (typeId == HdPrimTypeTokens->renderBuffer) {
    return new HdCyclesRenderBuffer(bprimId, IsDisplaySupported() ? _hgi : nullptr);
  }
  if (typeId == HdPrimTypeTokens->renderSettings) {
    return new HdCyclesRenderSettingsProbe(bprimId, _settingsCount);
  }
#ifdef WITH_OPENVDB
  if (typeId == _tokens->openvdbAsset) {
    return new HdCyclesField(bprimId, typeId);
  }
#endif

  TF_CODING_ERROR("Unknown Bprim type %s", typeId.GetText());
  return nullptr;
}

HdBprim *HdCyclesDelegate::CreateFallbackBprim(const TfToken &typeId)
{
  return CreateBprim(typeId, SdfPath::EmptyPath());
}

void HdCyclesDelegate::DestroyBprim(HdBprim *bPrim)
{
  delete bPrim;
}

void HdCyclesDelegate::CommitResources(HdChangeTracker *tracker)
{
  TF_UNUSED(tracker);

  if (GpuDiagnosticsEnabled()) {
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=commit_resources scene_content=%llu\n",
        static_cast<unsigned long long>(_renderParam->GetSceneContentVersion()));
  }
  const SceneLock lock(_renderParam.get());

  _renderParam->UpdateScene();
}

TfToken HdCyclesDelegate::GetMaterialBindingPurpose() const
{
  return HdTokens->full;
}

#if HD_API_VERSION < 41
TfToken HdCyclesDelegate::GetMaterialNetworkSelector() const
{
  return _tokens->cycles;
}
#else
TfTokenVector HdCyclesDelegate::GetMaterialRenderContexts() const
{
  return {_tokens->cycles, TfToken("mtlx"), TfToken("kma"), TfToken("vex"), TfToken()};
}
#endif

VtDictionary HdCyclesDelegate::GetRenderStats() const
{
  const SessionLifecycleLock lifecycleLock(_renderParam.get());
  const Stats &stats = _renderParam->session->stats;
  const Progress &progress = _renderParam->session->progress;

  double totalTime;
  double renderTime;
  progress.get_time(totalTime, renderTime);
  const double fractionDone = progress.get_progress();

  std::string status;
  std::string substatus;
  progress.get_status(status, substatus);
  if (!substatus.empty()) {
    status += " | " + substatus;
  }
  if (progress.get_error()) {
    status = progress.get_error_message();
  }
  const int targetMb = _vramLimitMb.load();
  const int textureLimit = TextureResolutionLimit(targetMb);

  return {{"rendererName", VtValue("Cycles")},
          {"rendererVersion", VtValue(GfVec3i(0, 0, 0))},
          // SideFX's native fatal-delegate contract. USD diagnostics alone are
          // suppressed by default in husk and cannot set its process exit code.
          {"huskErrorStatus", VtValue(progress.get_error() ? 1 : 0)},
          {"cycles:session_generation", VtValue(_renderParam->GetSessionGeneration())},
          {"cycles:session_owned", VtValue(_renderParam->OwnsCyclesSession())},
          {"cycles:device_type", VtValue(Device::string_from_type(
               _renderParam->session->device->info.type))},
          {"percentDone", VtValue(floor_to_int(fractionDone * 100))},
          {"fractionDone", VtValue(fractionDone)},
          {"loadClockTime", VtValue(totalTime - renderTime)},
          {"peakMemory", VtValue(stats.mem_peak)},
          {"totalClockTime", VtValue(totalTime)},
          {"totalMemory", VtValue(stats.mem_used)},
          {"tx_cache_hits", VtValue(static_cast<uint64_t>(GetHdCyclesTxCacheHits()))},
          {"tx_cache_misses", VtValue(static_cast<uint64_t>(GetHdCyclesTxCacheMisses()))},
          {"cycles:vram_limit_mb", VtValue(targetMb)},
          {"cycles:texture_limit", VtValue(textureLimit)},
          {"cycles:vram_policy_mode",
           VtValue(textureLimit > 0 ? "texture_resolution_limit" : "native_texture_resolution")},
          {"cycles:out_of_core_requested", VtValue(_outOfCore.load())},
          {"cycles:host_fallback_policy", VtValue("backend_managed")},
          {"renderProgressAnnotation", VtValue(status)}};
}

HdAovDescriptor HdCyclesDelegate::GetDefaultAovDescriptor(const TfToken &name) const
{
  if (name == HdAovTokens->color) {
    HdFormat colorFormat = HdFormatFloat32Vec4;
    if (IsDisplaySupported()) {
      // Can use Cycles 'DisplayDriver' in OpenGL, but it only supports 'half4' format
      colorFormat = HdFormatFloat16Vec4;
    }

    return HdAovDescriptor(colorFormat, false, VtValue(GfVec4f(0.0f)));
  }
  if (name == HdAovTokens->depth) {
    return HdAovDescriptor(HdFormatFloat32, false, VtValue(1.0f));
  }
  if (name == HdAovTokens->normal) {
    return HdAovDescriptor(HdFormatFloat32Vec3, false, VtValue(GfVec3f(0.0f)));
  }
  if (name == kEmissionAov || name == kPositionAov || name == kVolumeAov ||
      name == kAoAov || name == kDiffuseColorAov || name == kGlossyColorAov ||
      name == kDiffuseDirectAov ||
      name == kDiffuseIndirectAov || name == kGlossyDirectAov || name == kGlossyIndirectAov)
  {
    return HdAovDescriptor(HdFormatFloat32Vec3, false, VtValue(GfVec3f(0.0f)));
  }
  if (name == kRoughnessAov) {
    return HdAovDescriptor(HdFormatFloat32, false, VtValue(0.0f));
  }
  if (name == kSampleCountAov) {
    return HdAovDescriptor(HdFormatFloat32, false, VtValue(0.0f));
  }
  if (name == kMotionAov || name == kCryptomatteObjectAov ||
      name == kCryptomatteObject01Aov || name == kCryptomatteMaterialAov ||
      name == kCryptomatteMaterial01Aov || name == kCryptomatteAssetAov ||
      name == kCryptomatteAsset01Aov)
  {
    return HdAovDescriptor(HdFormatFloat32Vec4, false, VtValue(GfVec4f(0.0f)));
  }
  if (name == HdAovTokens->primId || name == HdAovTokens->instanceId ||
      name == HdAovTokens->elementId)
  {
    return HdAovDescriptor(HdFormatInt32, false, VtValue(-1));
  }

  CyclesPassMapping mapping;
  if (ResolveCyclesPassMapping(name, mapping)) {
    const int numComponents =
        Pass::get_info(mapping.type, mapping.mode, mapping.includeAlbedo, mapping.isLightgroup)
            .num_components;
    if (numComponents == 1) {
      return HdAovDescriptor(HdFormatFloat32, false, VtValue(0.0f));
    }
    if (numComponents == 4) {
      return HdAovDescriptor(HdFormatFloat32Vec4, false, VtValue(GfVec4f(0.0f)));
    }
    return HdAovDescriptor(HdFormatFloat32Vec3, false, VtValue(GfVec3f(0.0f)));
  }

  return HdAovDescriptor();
}

HdRenderSettingDescriptorList HdCyclesDelegate::GetRenderSettingDescriptors() const
{
  Scene *const scene = _renderParam->session->scene.get();

  HdRenderSettingDescriptorList descriptors;

  descriptors.push_back({
      "Material Override", TfToken("cycles:material_override"), VtValue(std::string()),
  });

  descriptors.push_back({
      "Device",
      HdCyclesRenderSettingsTokens->device,
      VtValue(TfToken(Device::string_from_type(_renderParam->session->params.device.type))),
  });
  descriptors.push_back({
      "Device ID",
      HdCyclesRenderSettingsTokens->deviceId,
      VtValue(_deviceId),
  });
  descriptors.push_back({
      "Time Limit",
      HdCyclesRenderSettingsTokens->timeLimit,
      VtValue(0.0),
  });
  descriptors.push_back({"Checkpoint File", TfToken("cycles:checkpoint_file"), VtValue(std::string())});
  descriptors.push_back({"Checkpoint Input Identity", TfToken("cycles:checkpoint_identity"), VtValue(std::string())});
  descriptors.push_back({"Resume Checkpoint", TfToken("cycles:checkpoint_resume"), VtValue(false)});
  descriptors.push_back({"Checkpoint Interval", TfToken("cycles:checkpoint_interval"), VtValue(60.0)});
  descriptors.push_back({"Checkpoint Memory Budget (MiB)", TfToken("cycles:checkpoint_max_mb"), VtValue(8192)});
  descriptors.push_back({
      "Sample Count",
      HdCyclesRenderSettingsTokens->samples,
      VtValue(IprDefaultSamples()),
  });
  descriptors.push_back({
      "Sample Offset",
      HdCyclesRenderSettingsTokens->sampleOffset,
      VtValue(0),
  });
  descriptors.push_back({
      "Display AOV",
      HdCyclesRenderSettingsTokens->displayAov,
      VtValue(_displayAov),
  });
  descriptors.push_back({
      "Film Exposure",
      HdCyclesRenderSettingsTokens->filmExposure,
      VtValue(scene->film->get_exposure()),
  });
  descriptors.push_back({
      "Mist Start",
      HdCyclesRenderSettingsTokens->mistStart,
      VtValue(scene->film->get_mist_start()),
  });
  descriptors.push_back({
      "Mist Depth",
      HdCyclesRenderSettingsTokens->mistDepth,
      VtValue(scene->film->get_mist_depth()),
  });
  descriptors.push_back({
      "Mist Falloff",
      HdCyclesRenderSettingsTokens->mistFalloff,
      VtValue(scene->film->get_mist_falloff()),
  });

  for (const SocketType &socket : scene->integrator->type->inputs) {
    descriptors.push_back({socket.ui_name.string(),
                           TfToken("cycles:integrator:" + socket.name.string()),
                           GetNodeValue(scene->integrator, socket)});
  }

  // Expose spec-level cycles:* RenderSettings aliases so husk forwards them
  // from USD RenderSettings prims into SetRenderSetting().
  descriptors.push_back({"Device Type", TfToken("cycles:device_type"), VtValue(TfToken(Device::string_from_type(_renderParam->session->params.device.type)))});
  descriptors.push_back({"Use Adaptive Sampling", TfToken("cycles:use_adaptive_sampling"), VtValue(scene->integrator->get_use_adaptive_sampling())});
  descriptors.push_back({"Adaptive Threshold", TfToken("cycles:adaptive_threshold"), VtValue(scene->integrator->get_adaptive_threshold())});
  descriptors.push_back({"Min Samples", TfToken("cycles:min_samples"), VtValue(scene->integrator->get_adaptive_min_samples())});
  descriptors.push_back({"Seed", TfToken("cycles:seed"), VtValue(scene->integrator->get_seed())});
  descriptors.push_back({"Max Bounces", TfToken("cycles:max_bounces"), VtValue(scene->integrator->get_max_bounce())});
  descriptors.push_back({"Diffuse Bounces", TfToken("cycles:diffuse_bounces"), VtValue(scene->integrator->get_max_diffuse_bounce())});
  descriptors.push_back({"Glossy Bounces", TfToken("cycles:glossy_bounces"), VtValue(scene->integrator->get_max_glossy_bounce())});
  descriptors.push_back({"Transmission Bounces", TfToken("cycles:transmission_bounces"), VtValue(scene->integrator->get_max_transmission_bounce())});
  descriptors.push_back({"Volume Bounces", TfToken("cycles:volume_bounces"), VtValue(scene->integrator->get_max_volume_bounce())});
  descriptors.push_back({"Sample Clamp Direct", TfToken("cycles:sample_clamp_direct"), VtValue(scene->integrator->get_sample_clamp_direct())});
  descriptors.push_back({"Sample Clamp Indirect", TfToken("cycles:sample_clamp_indirect"), VtValue(scene->integrator->get_sample_clamp_indirect())});
  descriptors.push_back({"Reflective Caustics", TfToken("cycles:caustics_reflective"), VtValue(scene->integrator->get_caustics_reflective())});
  descriptors.push_back({"Refractive Caustics", TfToken("cycles:caustics_refractive"), VtValue(scene->integrator->get_caustics_refractive())});
  descriptors.push_back({"Use Denoising", TfToken("cycles:use_denoising"), VtValue(scene->integrator->get_use_denoise())});
  descriptors.push_back({"Denoise AOVs", TfToken("cycles:denoise_aovs"), VtValue(VtStringArray())});
  descriptors.push_back({"Karma Image Filters", TfToken("karma:global:imagefilter"), VtValue(std::string("[]"))});
  const DenoiserType currentDenoiser = scene->integrator->get_denoiser_type();
  descriptors.push_back({"Denoiser", TfToken("cycles:denoiser"),
      VtValue(TfToken(currentDenoiser == DENOISER_DLSS ? "DLSS" :
                     currentDenoiser == DENOISER_OPTIX ? "OPTIX" : "OIDN"))});
  descriptors.push_back({"Denoising Input Passes", TfToken("cycles:denoising_input_passes"), VtValue(TfToken("RGB_ALBEDO_NORMAL"))});
  descriptors.push_back({"Denoising Start Sample", TfToken("cycles:denoising_start_sample"), VtValue(scene->integrator->get_denoise_start_sample())});
  descriptors.push_back({"Temporal Denoising", TfToken("cycles:denoising_temporal"), VtValue(false)});
  descriptors.push_back({"Temporal History ID (Change at Cuts)", TfToken("cycles:denoising_history_id"), VtValue(0)});
  descriptors.push_back({"Texture Memory Target (MB)", TfToken("cycles:vram_limit_mb"), VtValue(0)});
  descriptors.push_back({"Out-of-Core Request (Legacy)", TfToken("cycles:out_of_core"), VtValue(true)});
  descriptors.push_back({"Use OSL Shading System", TfToken("cycles:use_osl"), VtValue(scene->params.shadingsystem == SHADINGSYSTEM_OSL)});
  descriptors.push_back({"Viewport HUD", TfToken("cycles:hud:enabled"), VtValue(true)});
  descriptors.push_back({"Bake Target", TfToken("cycles:bake:target"), VtValue(std::string())});
  descriptors.push_back({"Bake UV Map", TfToken("cycles:bake:uv_map"), VtValue(std::string())});
  descriptors.push_back({"Bake Source Paths", TfToken("cycles:bake:sources"), VtValue(std::string())});
  descriptors.push_back({"Bake Cage", TfToken("cycles:bake:cage"), VtValue(std::string())});
  descriptors.push_back({"Bake Instance", TfToken("cycles:bake:instance"), VtValue(0)});
  descriptors.push_back({"Bake UDIM", TfToken("cycles:bake:udim"), VtValue(1001)});
  descriptors.push_back({"Bake Cage Extrusion", TfToken("cycles:bake:cage_extrusion"), VtValue(0.0f)});
  descriptors.push_back({"Bake Max Distance", TfToken("cycles:bake:max_distance"), VtValue(0.0f)});
  descriptors.push_back({"Bake Normal Space", TfToken("cycles:bake:normal_space"), VtValue(std::string("world"))});
  descriptors.push_back({"Viewport Pixel Size", TfToken("cycles:viewport:pixel_size"), VtValue(1)});
  descriptors.push_back({"Scene Frame", TfToken("cycles:scene_frame"), VtValue(1.0)});
  descriptors.push_back({"Scene Frames Per Second", TfToken("cycles:scene_fps"), VtValue(24.0)});
  descriptors.push_back({"Houdini Frame", TfToken("houdini:frame"), VtValue(1.0)});
  descriptors.push_back({"Houdini Frames Per Second", TfToken("houdini:fps"), VtValue(24.0)});
  descriptors.push_back({"CPU Path Guiding", TfToken("cycles:use_guiding"), VtValue(false)});
  descriptors.push_back({"Path Guiding Training Samples", TfToken("cycles:guiding_training_samples"), VtValue(128)});
  descriptors.push_back({"Navigation Pixel Size (1 Disables)", TfToken("cycles:viewport:navigation_pixel_size"), VtValue(4)});
  descriptors.push_back({"Wireframe Overlay (Mesh Cage, X-Ray)", TfToken("cycles:viewport:wireframe_overlay"), VtValue(false)});
  descriptors.push_back({"Default Dielectric Priority", TfToken("cycles:integrator:dielectric_default_priority"), VtValue(0)});

  return descriptors;
}

void HdCyclesDelegate::SetRenderSetting(const PXR_NS::TfToken &key, const PXR_NS::VtValue &value)
{
  if (key == TfToken("cycles:integrator:dielectric_default_priority") ||
      key == TfToken("cycles:dielectric_default_priority")) {
    int priority = 0;
    const SceneLock lock(_renderParam.get());
    if (!DecodeDielectricDefaultPriority(value, priority)) {
      _renderParam->session->progress.set_error("Cycles default dielectric priority requires a nonnegative integer");
      TF_RUNTIME_ERROR("Cycles default dielectric priority requires a nonnegative integer");
      return;
    }
    if (lock.scene->integrator->get_dielectric_default_priority() != priority) {
      lock.scene->integrator->set_dielectric_default_priority(priority);
      lock.scene->integrator->tag_modified();
      _renderParam->TagSceneContentChanged();
      ++_settingsVersion;
    }
    if (std::getenv("HDCYCLES_NATIVE_NODE_DIAGNOSTICS")) {
      std::fprintf(stderr, "HDCYCLES_DIELECTRIC_PRIORITY value=%d\n", priority);
      std::fflush(stderr);
    }
    return;
  }
  if (key == TfToken("cycles:integrator:guiding_training_samples")) {
    const int samples = VtValue::Cast<int>(value).GetWithDefault(0);
    const SceneLock lock(_renderParam.get());
    if (samples < 1) {
      _renderParam->session->progress.set_error("Cycles path-guiding training samples must be at least one");
      TF_RUNTIME_ERROR("Invalid Cycles path-guiding training sample count");
      return;
    }
    lock.scene->integrator->set_guiding_training_samples(samples);
    lock.scene->integrator->tag_modified();
    ++_settingsVersion;
    return;
  }
  if (key == TfToken("cycles:denoising_temporal") || key == TfToken("cycles:denoising_history_id")) {
    const SceneLock lock(_renderParam.get());
    if (key == TfToken("cycles:denoising_temporal")) {
      if (!value.IsHolding<bool>()) {
        TF_RUNTIME_ERROR("Temporal denoising must be a boolean");
        return;
      }
      lock.scene->integrator->denoise_temporal = value.UncheckedGet<bool>();
      if (value.UncheckedGet<bool>() && _renderParam->session->params.background) {
        _renderParam->session->params.use_auto_tile = false;
        _renderParam->session->params.pixel_size = 1;
      }
      SyncTemporalDenoisePass(lock.scene);
    }
    else if (!value.IsHolding<int>() || value.UncheckedGet<int>() < 0) {
      TF_RUNTIME_ERROR("Temporal denoising history ID must be a non-negative integer");
      return;
    }
    HdRenderDelegate::SetRenderSetting(key, value);
    lock.scene->integrator->tag_modified();
    ++_settingsVersion;
    return;
  }
  if (key == TfToken("cycles:use_guiding") || key == TfToken("cycles:guiding_training_samples")) {
    SetRenderSetting(TfToken(key == TfToken("cycles:use_guiding") ?
                                "cycles:integrator:use_guiding" :
                                "cycles:integrator:guiding_training_samples"), value);
    return;
  }
  if (key == TfToken("cycles:integrator:use_guiding")) {
    const SessionLifecycleLock lock(_renderParam.get());
    const bool enable = VtValue::Cast<bool>(value).GetWithDefault(false);
    if (enable && !lock.session->device->info.has_guiding) {
      lock.session->progress.set_error("Cycles path guiding requires a CPU device in a build with OpenPGL support");
      TF_RUNTIME_ERROR("Cycles path guiding is unavailable on the active device/build");
      return;
    }
    const thread_scoped_lock sceneLock(lock.session->scene->mutex);
    lock.session->scene->integrator->set_use_guiding(enable);
    lock.session->scene->integrator->tag_modified();
    ++_settingsVersion;
    return;
  }
  if (key.GetString().rfind("cycles:bake:", 0) == 0) {
    if (HdRenderDelegate::GetRenderSetting(key) == value) return;
    BakeSettings bake = _renderParam->GetBakeSettings();
    const std::string name = key.GetString().substr(12);
    const auto stringValue = [&]() {
      if (value.IsHolding<SdfPath>()) return value.UncheckedGet<SdfPath>().GetString();
      if (value.IsHolding<TfToken>()) return value.UncheckedGet<TfToken>().GetString();
      return VtValue::Cast<std::string>(value).GetWithDefault(std::string());
    };
    if (name == "target") bake.object = stringValue();
    else if (name == "uv_map") bake.uvMap = stringValue();
    else if (name == "sources") { bake.sources = stringValue(); bake.selectedToActive = !bake.sources.empty(); }
    else if (name == "cage") bake.cage = stringValue();
    else if (name == "instance") bake.instance = VtValue::Cast<int>(value).GetWithDefault(-1);
    else if (name == "udim") bake.udim = VtValue::Cast<int>(value).GetWithDefault(0);
    else if (name == "cage_extrusion") bake.cageExtrusion = VtValue::Cast<float>(value).GetWithDefault(-1.0f);
    else if (name == "max_distance") bake.maxRayDistance = VtValue::Cast<float>(value).GetWithDefault(-1.0f);
    else if (name == "normal_space") {
      const std::string space = stringValue();
      if (space != "world" && space != "object" && space != "tangent" && space != "tangent_signed") {
        TF_RUNTIME_ERROR("Unknown Cycles bake normal space %s", space.c_str()); return;
      }
      _renderParam->bakeNormalSpace = space == "world" ? 0 : space == "object" ? 1 : space == "tangent" ? 2 : 3;
    }
    else { TF_WARN("Unknown Cycles bake setting %s", key.GetText()); return; }
    if (bake.instance < 0 || bake.udim < 1001 || !std::isfinite(bake.cageExtrusion) ||
        bake.cageExtrusion < 0 || !std::isfinite(bake.maxRayDistance) || bake.maxRayDistance < 0) {
      TF_RUNTIME_ERROR("Invalid Cycles bake setting %s", key.GetText()); return;
    }
    _renderParam->SetBakeSettings(bake);
    HdRenderDelegate::SetRenderSetting(key, value);
    ++_settingsVersion;
    return;
  }
  if (key == TfToken("karma:global:imagefilter") || key == TfToken("cycles:denoise_aovs")) {
    if (HdRenderDelegate::GetRenderSetting(key) == value) return;
    HdRenderDelegate::SetRenderSetting(key, value);
    const VtValue filters = HdRenderDelegate::GetRenderSetting(TfToken("karma:global:imagefilter"));
    std::vector<std::string> names = ParseKarmaDenoiseAovs(
        VtValue::Cast<std::string>(filters).GetWithDefault(std::string("[]")));
    const auto authored = DenoiseAovNames(HdRenderDelegate::GetRenderSetting(TfToken("cycles:denoise_aovs")));
    names.insert(names.end(), authored.begin(), authored.end());
    _renderParam->SetDenoiseAovs(std::move(names));
    ++_settingsVersion;
    return;
  }
  if (key == TfToken("cycles:scene_frame") || key == TfToken("cycles:scene_fps") ||
      key == TfToken("houdini:frame") || key == TfToken("houdini:fps")) {
    const bool isFrame = key == TfToken("cycles:scene_frame") || key == TfToken("houdini:frame");
    const TfToken canonical(isFrame ? "cycles:scene_frame" : "cycles:scene_fps");
    const double number = VtValue::Cast<double>(value).GetWithDefault(
        std::numeric_limits<double>::quiet_NaN());
    if (!std::isfinite(number) || (!isFrame && number <= 0.0)) {
      TF_RUNTIME_ERROR("Cycles scene frame must be finite and frame rate must be positive");
      return;
    }
    const SceneLock lock(_renderParam.get());
    HdRenderDelegate::SetRenderSetting(canonical, VtValue(number));
    const double frame = VtValue::Cast<double>(HdRenderDelegate::GetRenderSetting(
        TfToken("cycles:scene_frame"))).GetWithDefault(1.0);
    const double fps = VtValue::Cast<double>(HdRenderDelegate::GetRenderSetting(
        TfToken("cycles:scene_fps"))).GetWithDefault(24.0);
    auto *attributes = lock.scene->scene_attribute;
    attributes->set_frame(float(frame));
    attributes->set_time(float((frame - 1.0) / fps));
    attributes->tag_update(lock.scene, SceneAttributes::UPDATE_ALL);
    _renderParam->TagSceneContentChanged();
    ++_settingsVersion;
    return;
  }
  if (key.GetString().rfind("cycles:checkpoint_", 0) == 0 ||
      key == TfToken("cycles:material_override")) {
    if (HdRenderDelegate::GetRenderSetting(key) != value) {
      HdRenderDelegate::SetRenderSetting(key, value);
      ++_settingsVersion;
    }
    return;
  }
  if (key == TfToken("cycles:viewport:wireframe_overlay")) {
    HdRenderDelegate::SetRenderSetting(key, VtValue(VtValue::Cast<bool>(value).GetWithDefault(false)));
    return;
  }
  if (key == TfToken("resolution") || key == TfToken("dataWindowNDC")) {
    HdRenderDelegate::SetRenderSetting(key, value);
    return;
  }
  if (key == TfToken("cycles:viewport:navigation_pixel_size")) {
    const int pixelSize = std::clamp(VtValue::Cast<int>(value).GetWithDefault(4), 1, 8);
    const VtValue normalized(pixelSize);
    if (HdRenderDelegate::GetRenderSetting(key) != normalized) {
      HdRenderDelegate::SetRenderSetting(key, normalized);
    }
    return;
  }
  Scene *const scene = _renderParam->session->scene.get();
  Session *const session = _renderParam->session;

  if (GpuDiagnosticsEnabled() &&
      (key == HdCyclesRenderSettingsTokens->device ||
       key == HdCyclesRenderSettingsTokens->deviceId))
  {
    const std::string settingValue =
        VtValue::Cast<std::string>(value).GetWithDefault(std::string());
    GpuDiagnosticsWrite(
        "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=set_render_setting key=%s value=%s "
        "scene_content=%llu\n",
        key.GetText(),
        settingValue.c_str(),
        static_cast<unsigned long long>(_renderParam->GetSceneContentVersion()));
  }

  if (key == TfToken("houdini:cop_texture_changed")) {
    // Houdini has paused rendering before this notification. Replace handles
    // now; the actual COP read happens later on Cycles' image-loader thread.
    const thread_scoped_lock lock(scene->mutex);
    if (RefreshHdCyclesOpTextures(scene)) {
      _renderParam->TagSceneContentChanged();
      ++_settingsVersion;
    }
  }
  else if (key == HdCyclesRenderSettingsTokens->stageMetersPerUnit) {
    _renderParam->SetStageMetersPerUnit(
        VtValue::Cast<double>(value).GetWithDefault(_renderParam->GetStageMetersPerUnit()));
  }
  else if (key == HdCyclesRenderSettingsTokens->timeLimit) {
    session->set_time_limit(
        VtValue::Cast<double>(value).GetWithDefault(session->params.time_limit));
  }
  else if (key == HdCyclesRenderSettingsTokens->samples) {
    int samples = VtValue::Cast<int>(value).GetWithDefault(session->params.samples);
    samples = std::min(std::max(1, samples), IprMaxSamples());
    _renderParam->SetSampleTarget(samples);
    if (GpuDiagnosticsEnabled()) {
      GpuDiagnosticsWrite(
          "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=set_render_setting "
          "key=cycles:samples effective=%d max=%d\n",
          samples,
          IprMaxSamples());
    }
  }
  else if (key == HdCyclesRenderSettingsTokens->sampleOffset) {
    session->params.sample_subset_offset = VtValue::Cast<int>(value).GetWithDefault(
        session->params.sample_subset_offset);
    session->params.sample_subset_length = Integrator::MAX_SAMPLES;
    session->params.use_sample_subset = session->params.sample_subset_offset > 0;
    ++_settingsVersion;
  }
  else if (key == HdCyclesRenderSettingsTokens->displayAov) {
    _displayAov = VtValue::Cast<std::string>(value).GetWithDefault(std::string("color"));
    if (_displayAov == "beauty") {
      _displayAov = "color";
    }
    ++_settingsVersion;
  }
  else if (key == HdCyclesRenderSettingsTokens->filmExposure) {
    const float exposure =
        VtValue::Cast<float>(value).GetWithDefault(scene->film->get_exposure());
    if (!std::isfinite(exposure)) {
      TF_WARN("Ignoring non-finite Cycles film exposure");
      return;
    }
    scene->film->set_exposure(exposure);
    ++_settingsVersion;
  }
  else if (key == HdCyclesRenderSettingsTokens->mistStart) {
    scene->film->set_mist_start(
        VtValue::Cast<float>(value).GetWithDefault(scene->film->get_mist_start()));
    ++_settingsVersion;
  }
  else if (key == HdCyclesRenderSettingsTokens->mistDepth) {
    scene->film->set_mist_depth(
        VtValue::Cast<float>(value).GetWithDefault(scene->film->get_mist_depth()));
    ++_settingsVersion;
  }
  else if (key == HdCyclesRenderSettingsTokens->mistFalloff) {
    scene->film->set_mist_falloff(
        VtValue::Cast<float>(value).GetWithDefault(scene->film->get_mist_falloff()));
    ++_settingsVersion;
  }
  else {
    const std::string &keyString = key.GetString();
    // Map spec-level cycles:* aliases onto Cycles Integrator / Session settings.
    auto setIntegratorBool = [&](const char *socketName) {
      if (const SocketType *socket = scene->integrator->type->find_input(ustring(socketName))) {
        SetNodeValue(scene->integrator, *socket, value);
        ++_settingsVersion;
      }
    };
    auto setIntegratorInt = [&](const char *socketName) {
      if (const SocketType *socket = scene->integrator->type->find_input(ustring(socketName))) {
        SetNodeValue(scene->integrator, *socket, value);
        ++_settingsVersion;
      }
    };
    auto setIntegratorFloat = [&](const char *socketName) {
      if (const SocketType *socket = scene->integrator->type->find_input(ustring(socketName))) {
        SetNodeValue(scene->integrator, *socket, value);
        ++_settingsVersion;
      }
    };

    if (keyString.rfind("cycles:integrator:", 0) == 0) {
      const ustring socketName(keyString, sizeof("cycles:integrator:") - 1);
      if (const SocketType *socket = scene->integrator->type->find_input(socketName)) {
        SetNodeValue(scene->integrator, *socket, value);
        if (GpuDiagnosticsEnabled() && socketName == ustring("use_deterministic_gpu")) {
          GpuDiagnosticsWrite(
              "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=deterministic_gpu_scheduling "
              "enabled=%d\n",
              scene->integrator->get_use_deterministic_gpu() ? 1 : 0);
        }
        ++_settingsVersion;
      }
    }
    else if (keyString == "cycles:use_adaptive_sampling") {
      setIntegratorBool("use_adaptive_sampling");
    }
    else if (keyString == "cycles:adaptive_threshold") {
      setIntegratorFloat("adaptive_threshold");
    }
    else if (keyString == "cycles:min_samples") {
      setIntegratorInt("adaptive_min_samples");
    }
    else if (keyString == "cycles:seed") {
      setIntegratorInt("seed");
    }
    else if (keyString == "cycles:max_bounces") {
      setIntegratorInt("max_bounce");
    }
    else if (keyString == "cycles:diffuse_bounces") {
      setIntegratorInt("max_diffuse_bounce");
    }
    else if (keyString == "cycles:glossy_bounces") {
      setIntegratorInt("max_glossy_bounce");
    }
    else if (keyString == "cycles:transmission_bounces") {
      setIntegratorInt("max_transmission_bounce");
    }
    else if (keyString == "cycles:volume_bounces") {
      setIntegratorInt("max_volume_bounce");
    }
    else if (keyString == "cycles:sample_clamp_direct") {
      setIntegratorFloat("sample_clamp_direct");
    }
    else if (keyString == "cycles:sample_clamp_indirect") {
      setIntegratorFloat("sample_clamp_indirect");
    }
    else if (keyString == "cycles:caustics_reflective") {
      setIntegratorBool("caustics_reflective");
    }
    else if (keyString == "cycles:caustics_refractive") {
      setIntegratorBool("caustics_refractive");
    }
    else if (keyString == "cycles:use_denoising") {
      setIntegratorBool("use_denoise");
#if defined(WITH_OPTIX) && !defined(WITH_OPENIMAGEDENOISE)
      scene->integrator->set_denoiser_type(DENOISER_OPTIX);
      scene->integrator->set_denoise_use_gpu(true);
#endif
      scene->integrator->tag_modified();
    }
    else if (keyString == "cycles:denoising_start_sample") {
      setIntegratorInt("denoise_start_sample");
    }
    else if (keyString == "cycles:hud:enabled") {
      const bool hudOn = VtValue::Cast<bool>(value).GetWithDefault(true);
      _renderParam->SetViewportHudEnabled(hudOn);
    }
    else if (keyString == "cycles:viewport:pixel_size") {
      const int pixelSize = std::clamp(VtValue::Cast<int>(value).GetWithDefault(1), 1, 4);
      const VtValue normalized(pixelSize);
      // Keep the user's baseline separate from render-pass navigation changes.
      // Reapplying the same authored value must not cancel an active reduction.
      if (HdRenderDelegate::GetRenderSetting(key) != normalized) {
        HdRenderDelegate::SetRenderSetting(key, normalized);
        session->params.pixel_size = pixelSize;
      }
    }
    else if (keyString == "cycles:denoiser") {
      std::string mode = VtValue::Cast<std::string>(value).GetWithDefault(std::string("OPTIX"));
      if (value.IsHolding<TfToken>()) {
        mode = value.UncheckedGet<TfToken>().GetString();
      }
      std::transform(mode.begin(), mode.end(), mode.begin(), ::toupper);
      if (mode == "OPTIX") {
        scene->integrator->set_denoiser_type(DENOISER_OPTIX);
        scene->integrator->set_denoise_use_gpu(true);
        scene->integrator->tag_modified();
        ++_settingsVersion;
      }
      else if (mode == "DLSS") {
        // The optional engine provider validates support at render time. Keep
        // the explicit selection intact so an unavailable provider fails visibly.
        scene->integrator->set_denoiser_type(DENOISER_DLSS);
        scene->integrator->set_denoise_use_gpu(true);
        scene->integrator->tag_modified();
        ++_settingsVersion;
      }
      else if (mode == "OIDN") {
        scene->integrator->set_denoiser_type(DENOISER_OPENIMAGEDENOISE);
        scene->integrator->tag_modified();
        ++_settingsVersion;
      }
      else if (mode == "NONE" || mode == "OFF") {
        scene->integrator->set_use_denoise(false);
        scene->integrator->tag_modified();
        ++_settingsVersion;
      }
    }
    else if (keyString == "cycles:denoising_input_passes") {
      std::string passes =
          VtValue::Cast<std::string>(value).GetWithDefault(std::string("RGB_ALBEDO_NORMAL"));
      if (value.IsHolding<TfToken>()) {
        passes = value.UncheckedGet<TfToken>().GetString();
      }
      std::transform(passes.begin(), passes.end(), passes.begin(), ::toupper);
      DenoiserPassMask passMask = scene->integrator->get_denoiser_passes() &
                                 ~(DENOISER_PASS_ALBEDO | DENOISER_PASS_NORMAL);
      if (passes == "RGB") {
        // Keep any separately requested temporal/depth passes.
      }
      else if (passes == "RGB_ALBEDO") {
        passMask |= DENOISER_PASS_ALBEDO;
      }
      else {
        passMask |= DENOISER_PASS_ALBEDO | DENOISER_PASS_NORMAL;
      }
      scene->integrator->set_denoiser_passes(passMask);
      ++_settingsVersion;
    }
    else if (keyString == "cycles:vram_limit_mb") {
      const int targetMb = std::max(0, VtValue::Cast<int>(value).GetWithDefault(_vramLimitMb.load()));
      const int textureLimit = TextureResolutionLimit(targetMb);
      {
        // Cycles reads this limit when it loads an image. Already uploaded images keep their
        // resolution until reloaded, for example when the renderer is restarted.
        const thread_scoped_lock lock(scene->mutex);
        if (scene->params.texture_limit != textureLimit) {
          scene->params.texture_limit = textureLimit;
          ++_settingsVersion;
        }
      }
      _vramLimitMb.store(targetMb);
      if (GpuDiagnosticsEnabled()) {
        GpuDiagnosticsWrite(
            "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=vram_policy "
            "target_mb=%d texture_limit=%d auto_tile=%d host_fallback=backend_managed\n",
            targetMb,
            textureLimit,
            session->params.use_auto_tile ? 1 : 0);
      }
    }
    else if (keyString == "cycles:out_of_core") {
      const bool requested = VtValue::Cast<bool>(value).GetWithDefault(_outOfCore.load());
      _outOfCore.store(requested);
      if (GpuDiagnosticsEnabled()) {
        GpuDiagnosticsWrite(
            "HDCYCLES_GPU_DIAGNOSTICS lifecycle event=legacy_out_of_core_request "
            "requested=%d host_fallback=backend_managed\n",
            requested ? 1 : 0);
      }
    }
  }
}

VtValue HdCyclesDelegate::GetRenderSetting(const TfToken &key) const
{
  if (key == TfToken("cycles:integrator:dielectric_default_priority") ||
      key == TfToken("cycles:dielectric_default_priority")) {
    const SessionLifecycleLock lock(_renderParam.get());
    return VtValue(lock.session->scene->integrator->get_dielectric_default_priority());
  }
  if (key == TfToken("cycles:use_guiding") || key == TfToken("cycles:guiding_training_samples")) {
    return GetRenderSetting(TfToken(key == TfToken("cycles:use_guiding") ?
                                      "cycles:integrator:use_guiding" :
                                      "cycles:integrator:guiding_training_samples"));
  }
  if (key == TfToken("karma:global:imagefilter") || key == TfToken("cycles:denoise_aovs")) {
    return HdRenderDelegate::GetRenderSetting(key);
  }
  if (key == TfToken("cycles:scene_frame") || key == TfToken("cycles:scene_fps") ||
      key == TfToken("houdini:frame") || key == TfToken("houdini:fps")) {
    const bool isFrame = key == TfToken("cycles:scene_frame") || key == TfToken("houdini:frame");
    return HdRenderDelegate::GetRenderSetting(TfToken(isFrame ? "cycles:scene_frame" : "cycles:scene_fps"));
  }
  if (key.GetString().rfind("cycles:checkpoint_", 0) == 0 ||
      key == TfToken("cycles:material_override")) {
    return HdRenderDelegate::GetRenderSetting(key);
  }
  if (key == TfToken("cycles:viewport:wireframe_overlay")) {
    return VtValue(VtValue::Cast<bool>(HdRenderDelegate::GetRenderSetting(key)).GetWithDefault(false));
  }
  if (key == TfToken("resolution") || key == TfToken("dataWindowNDC")) {
    return HdRenderDelegate::GetRenderSetting(key);
  }
  if (key == TfToken("cycles:viewport:navigation_pixel_size")) {
    return VtValue(std::clamp(VtValue::Cast<int>(HdRenderDelegate::GetRenderSetting(key)).GetWithDefault(4), 1, 8));
  }
  Scene *const scene = _renderParam->session->scene.get();
  Session *const session = _renderParam->session;

  if (key == HdCyclesRenderSettingsTokens->stageMetersPerUnit) {
    return VtValue(_renderParam->GetStageMetersPerUnit());
  }
  if (key == HdCyclesRenderSettingsTokens->device) {
    return VtValue(TfToken(Device::string_from_type(session->params.device.type)));
  }
  if (key == HdCyclesRenderSettingsTokens->deviceId) {
    return VtValue(_deviceId);
  }
  if (key == HdCyclesRenderSettingsTokens->threads) {
    return VtValue(session->params.threads);
  }
  if (key == HdCyclesRenderSettingsTokens->timeLimit) {
    return VtValue(session->params.time_limit);
  }
  if (key == HdCyclesRenderSettingsTokens->samples) {
    return VtValue(session->params.samples);
  }
  if (key == HdCyclesRenderSettingsTokens->sampleOffset) {
    return VtValue((session->params.use_sample_subset) ? session->params.sample_subset_offset : 0);
  }
  if (key == HdCyclesRenderSettingsTokens->displayAov) {
    return VtValue(_displayAov);
  }
  if (key == HdCyclesRenderSettingsTokens->filmExposure) {
    return VtValue(scene->film->get_exposure());
  }
  if (key == HdCyclesRenderSettingsTokens->mistStart) {
    return VtValue(scene->film->get_mist_start());
  }
  if (key == HdCyclesRenderSettingsTokens->mistDepth) {
    return VtValue(scene->film->get_mist_depth());
  }
  if (key == HdCyclesRenderSettingsTokens->mistFalloff) {
    return VtValue(scene->film->get_mist_falloff());
  }
  if (key == TfToken("cycles:vram_limit_mb")) {
    return VtValue(_vramLimitMb.load());
  }
  if (key == TfToken("cycles:out_of_core")) {
    return VtValue(_outOfCore.load());
  }
  if (key == TfToken("cycles:use_osl")) {
    return VtValue(scene->params.shadingsystem == SHADINGSYSTEM_OSL);
  }
  if (key == TfToken("cycles:hud:enabled")) {
    return VtValue(_renderParam->IsViewportHudEnabled());
  }
  if (key == TfToken("cycles:viewport:pixel_size")) {
    return VtValue(std::clamp(VtValue::Cast<int>(HdRenderDelegate::GetRenderSetting(key)).GetWithDefault(1), 1, 4));
  }

  const std::string &keyString = key.GetString();
  if (keyString.rfind("cycles:integrator:", 0) == 0) {
    const ustring socketName(keyString, sizeof("cycles:integrator:") - 1);
    if (const SocketType *socket = scene->integrator->type->find_input(socketName)) {
      return GetNodeValue(scene->integrator, *socket);
    }
  }

  return HdRenderDelegate::GetRenderSetting(key);
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
