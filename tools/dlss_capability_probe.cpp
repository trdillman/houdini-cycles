/* SPDX-License-Identifier: Apache-2.0 */
// This executable queries the real installed NGX CUDA Ray Reconstruction provider.
// It is a GPU probe; run only under the qualification lane's device grant.
#include <windows.h>
#include <cuda.h>
#define NVSDK_NGX_HEADER_ONLY
#include <nvsdk_ngx.h>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <stdexcept>

static std::string Hex(const unsigned char *bytes, size_t size)
{
  constexpr char digits[] = "0123456789abcdef";
  std::string out;
  for (size_t i = 0; i < size; ++i) {
    out += digits[bytes[i] >> 4]; out += digits[bytes[i] & 15];
  }
  return out;
}

int main(int argc, char **argv)
{
  if (argc != 3) {
    std::cerr << "Usage: dlss_capability_probe <CUDA ordinal> <existing writable log directory>\n";
    return 4;
  }
  char *end = nullptr;
  const long ordinal = std::strtol(argv[1], &end, 10);
  if (!end || *end || ordinal < 0 || ordinal > 1024 || !std::filesystem::is_directory(argv[2])) return 4;
  const CUresult init = cuInit(0);
  CUdevice device = 0;
  CUuuid uuid{};
  int driver = 0;
  if (init != CUDA_SUCCESS || cuDeviceGet(&device, int(ordinal)) != CUDA_SUCCESS ||
      cuDeviceGetUuid(&uuid, device) != CUDA_SUCCESS || cuDriverGetVersion(&driver) != CUDA_SUCCESS) {
    std::cout << "{\"available\":false,\"cuda_init_result\":" << int(init) << "}\n";
    return 3;
  }
  const std::wstring logs = std::filesystem::absolute(argv[2]).wstring();
  NVSDK_NGX_FeatureDiscoveryInfo discovery{};
  discovery.SDKVersion = NVSDK_NGX_Version_API;
  discovery.FeatureID = NVSDK_NGX_Feature_RayReconstruction;
  discovery.Identifier.IdentifierType = NVSDK_NGX_Application_Identifier_Type_Project_Id;
  // A self-issued CUSTOM project GUID is explicitly supported for discovery.
  discovery.Identifier.v.ProjectDesc = {"3d9e81ba-a9fb-4a26-9be8-c54ac9df7ef8", NVSDK_NGX_ENGINE_TYPE_CUSTOM, "0.3.0"};
  discovery.ApplicationDataPath = logs.c_str();
  NVSDK_NGX_FeatureRequirement requirement{};
  const auto result = NVSDK_NGX_CUDA_GetFeatureRequirements(device, &discovery, &requirement);
  const bool available = NVSDK_NGX_SUCCEED(result) && requirement.FeatureSupported == NVSDK_NGX_FeatureSupportResult_Supported;
  std::cout << "{\"available\":" << (available ? "true" : "false")
            << ",\"sdk_commit\":\"9981c6350dc58c0ce21f024fd65e31e851c31689\",\"sdk_api\":" << unsigned(NVSDK_NGX_Version_API)
            << ",\"ngx_result\":" << unsigned(result) << ",\"support_flags\":" << unsigned(requirement.FeatureSupported)
            << ",\"minimum_architecture\":" << requirement.MinHWArchitecture
            << ",\"cuda_driver_api\":" << driver << ",\"cuda_ordinal\":" << ordinal
            << ",\"gpu_uuid\":\"" << Hex(reinterpret_cast<const unsigned char *>(uuid.bytes), sizeof(uuid.bytes))
            << "\",\"minimum_os_hex\":\"" << Hex(reinterpret_cast<const unsigned char *>(requirement.MinOSVersion), strnlen_s(requirement.MinOSVersion, sizeof(requirement.MinOSVersion))) << "\"}\n";
  return available ? 0 : 2;
}
