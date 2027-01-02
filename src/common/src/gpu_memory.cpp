// SPDX-License-Identifier: Apache-2.0
#include "cycles_houdini/gpu_memory.h"

#include <fstream>
#include <filesystem>
#include <limits>
#include <map>
#include <set>
#include <sstream>

#if defined(__linux__) && defined(HDCYCLES_WITH_NVML)
#  include <dlfcn.h>
#  include <unistd.h>
#  include <nvml.h>
#endif

#ifdef _WIN32
#  ifndef WIN32_LEAN_AND_MEAN
#    define WIN32_LEAN_AND_MEAN
#  endif
#  ifndef NOMINMAX
#    define NOMINMAX
#  endif
#  include <windows.h>
#  include <pdh.h>
#  include <pdhmsg.h>
#  include <cwchar>
#endif

namespace cycles_houdini {

#if defined(__linux__) && defined(HDCYCLES_WITH_NVML)
namespace {
ProcessGpuResidentMemory QueryNvmlResidentMemory()
{
  void *library = dlopen("libnvidia-ml.so.1", RTLD_NOW | RTLD_LOCAL);
  if (!library) return {};
  struct CloseLibrary { void *library; ~CloseLibrary() { dlclose(library); } } close{library};
  const auto initialize = reinterpret_cast<decltype(&nvmlInit_v2)>(dlsym(library, "nvmlInit_v2"));
  const auto shutdown = reinterpret_cast<decltype(&nvmlShutdown)>(dlsym(library, "nvmlShutdown"));
  const auto device_count = reinterpret_cast<decltype(&nvmlDeviceGetCount_v2)>(dlsym(library, "nvmlDeviceGetCount_v2"));
  const auto device_handle = reinterpret_cast<decltype(&nvmlDeviceGetHandleByIndex_v2)>(dlsym(library, "nvmlDeviceGetHandleByIndex_v2"));
  using ProcessQuery = decltype(&nvmlDeviceGetComputeRunningProcesses_v3);
  const ProcessQuery queries[] = {
      reinterpret_cast<ProcessQuery>(dlsym(library, "nvmlDeviceGetComputeRunningProcesses_v3")),
      reinterpret_cast<ProcessQuery>(dlsym(library, "nvmlDeviceGetGraphicsRunningProcesses_v3"))};
  if (!initialize || !shutdown || !device_count || !device_handle || !queries[0] || !queries[1] ||
      initialize() != NVML_SUCCESS) return {};
  struct Shutdown { decltype(&nvmlShutdown) function; ~Shutdown() { function(); } } stop{shutdown};
  unsigned int count = 0;
  if (device_count(&count) != NVML_SUCCESS || !count) return {};
  ProcessGpuResidentMemory result{true, 0, "NVML process used GPU memory"};
  for (unsigned int index = 0; index < count; ++index) {
    nvmlDevice_t device = nullptr;
    if (device_handle(index, &device) != NVML_SUCCESS) return {};
    std::map<std::pair<unsigned int, unsigned int>, uint64_t> allocations;
    for (const auto query : queries) {
      std::vector<nvmlProcessInfo_t> processes(64);
      nvmlReturn_t status = NVML_ERROR_INSUFFICIENT_SIZE;
      unsigned int capacity = 0;
      for (int attempt = 0; attempt < 3 && status == NVML_ERROR_INSUFFICIENT_SIZE; ++attempt) {
        capacity = static_cast<unsigned int>(processes.size());
        status = query(device, &capacity, processes.data());
        if (status == NVML_ERROR_INSUFFICIENT_SIZE) processes.resize(capacity + 16);
      }
      if (status != NVML_SUCCESS || capacity > processes.size()) return {};
      for (unsigned int i = 0; i < capacity; ++i) {
        const auto &process = processes[i];
        if (process.pid != static_cast<unsigned int>(getpid())) continue;
        if (process.usedGpuMemory == NVML_VALUE_NOT_AVAILABLE) return {};
        const auto key = std::make_pair(process.gpuInstanceId, process.computeInstanceId);
        allocations[key] = std::max(allocations[key], static_cast<uint64_t>(process.usedGpuMemory));
      }
    }
    // Compute and graphics APIs can report the same per-PID allocation.
    for (const auto &[key, bytes] : allocations) {
      if (bytes > std::numeric_limits<uint64_t>::max() - result.bytes) return {};
      result.bytes += bytes;
    }
  }
  return result;
}
}  // namespace
#endif

ProcessGpuResidentMemory SumDrmResidentMemory(const std::vector<std::string> &records)
{
  std::map<std::pair<std::string, std::string>, uint64_t> clients;
  for (const auto &record : records) {
    std::string device, client;
    uint64_t resident = 0;
    bool observed = false;
    std::istringstream lines(record);
    std::string line;
    while (std::getline(lines, line)) {
      const auto colon = line.find(':');
      if (colon == std::string::npos) continue;
      const auto key = line.substr(0, colon);
      std::istringstream value(line.substr(colon + 1));
      if (key == "drm-pdev") value >> device;
      else if (key == "drm-client-id") value >> client;
      else if (key == "drm-resident-vram") {
        std::string number, unit, extra;
        value >> number >> unit;
        if (number.empty() || number.find_first_not_of("0123456789") != std::string::npos ||
            (value >> extra)) return {};
        uint64_t scale = 1;
        if (unit == "KiB" || unit == "kB") scale = 1024;
        else if (unit == "MiB") scale = 1024 * 1024;
        else if (!unit.empty() && unit != "B") return {};
        try {
          const auto bytes = std::stoull(number);
          if (bytes > std::numeric_limits<uint64_t>::max() / scale) return {};
          resident = bytes * scale;
        }
        catch (...) { return {}; }
        observed = true;
      }
    }
    if (!observed) continue;
    // Client IDs are scoped to a DRM device, not globally unique.
    if (device.empty() || client.empty()) return {};
    const auto key = std::make_pair(device, client);
    // Duplicated FDs can be read while residency changes. Count the client once.
    clients[key] = std::max(clients[key], resident);
  }
  if (clients.empty()) return {};
  ProcessGpuResidentMemory result{true, 0, "DRM resident-vram"};
  for (const auto &[key, bytes] : clients) {
    if (bytes > std::numeric_limits<uint64_t>::max() - result.bytes) return {};
    result.bytes += bytes;
  }
  return result;
}

ProcessGpuResidentMemory QueryProcessGpuResidentMemory()
{
#ifdef _WIN32
  DWORD characters = 0;
  constexpr auto pattern = L"\\GPU Process Memory(*)\\Dedicated Usage";
  const auto expanded = PdhExpandWildCardPathW(nullptr, pattern, nullptr, &characters, 0);
  if ((expanded != PDH_MORE_DATA && expanded != ERROR_SUCCESS) || !characters) return {};
  std::vector<wchar_t> paths(characters + 1);
  if (PdhExpandWildCardPathW(nullptr, pattern, paths.data(), &characters, 0) != ERROR_SUCCESS) return {};
  const auto prefix = L"(pid_" + std::to_wstring(GetCurrentProcessId()) + L"_";
  std::set<std::wstring> matches;
  for (const auto *path = paths.data(); *path; path += std::wcslen(path) + 1) {
    if (std::wstring(path).find(prefix) != std::wstring::npos) matches.insert(path);
  }
  ProcessGpuResidentMemory result{true, 0, "WDDM process dedicated"};
  if (matches.empty()) return result;  // Working provider, known zero for this PID.
  PDH_HQUERY query = nullptr;
  if (PdhOpenQueryW(nullptr, 0, &query) != ERROR_SUCCESS) return {};
  struct CloseQuery { PDH_HQUERY query; ~CloseQuery() { PdhCloseQuery(query); } } close{query};
  std::vector<PDH_HCOUNTER> counters;
  for (const auto &path : matches) {
    PDH_HCOUNTER counter = nullptr;
    if (PdhAddEnglishCounterW(query, path.c_str(), 0, &counter) != ERROR_SUCCESS) return {};
    counters.push_back(counter);
  }
  if (PdhCollectQueryData(query) != ERROR_SUCCESS) return {};
  for (const auto counter : counters) {
    PDH_FMT_COUNTERVALUE value{};
    if (PdhGetFormattedCounterValue(counter, PDH_FMT_LARGE, nullptr, &value) != ERROR_SUCCESS ||
        (value.CStatus != PDH_CSTATUS_VALID_DATA && value.CStatus != PDH_CSTATUS_NEW_DATA) ||
        value.largeValue < 0) return {};
    const auto bytes = static_cast<uint64_t>(value.largeValue);
    if (bytes > std::numeric_limits<uint64_t>::max() - result.bytes) return {};
    result.bytes += bytes;
  }
  return result;
#elif defined(__linux__)
#  ifdef HDCYCLES_WITH_NVML
  const auto nvml = QueryNvmlResidentMemory();
  if (nvml.available) return nvml;
#  endif
  std::vector<std::string> records;
  std::error_code error;
  for (const auto &entry : std::filesystem::directory_iterator("/proc/self/fdinfo", error)) {
    std::ifstream input(entry.path());
    if (input) records.emplace_back(std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>());
  }
  return SumDrmResidentMemory(records);
#else
  // Metal's currentAllocatedSize counts allocations, not resident VRAM. The
  // backend supplies that separately; never substitute accelerator-wide data.
  return {};
#endif
}

}  // namespace cycles_houdini
