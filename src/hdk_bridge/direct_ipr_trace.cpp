/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/direct_ipr_trace.h"

#include <atomic>
#include <chrono>
#include <cstdlib>
#include <fstream>
#include <mutex>
#include <string>

namespace ccl::houdini {

namespace {

constexpr size_t kMaxTraceTextBytes = 384;

std::atomic<uint64_t> &trace_sequence()
{
  static std::atomic<uint64_t> value{0};
  return value;
}

std::mutex &trace_mutex()
{
  static std::mutex mutex;
  return mutex;
}

std::string escape_trace_text(const char *text)
{
  if (!text) {
    return {};
  }

  std::string escaped;
  escaped.reserve(kMaxTraceTextBytes);
  for (size_t index = 0; index < kMaxTraceTextBytes && text[index] != '\0'; ++index) {
    const unsigned char value = static_cast<unsigned char>(text[index]);
    switch (value) {
      case '"':
        escaped += "\\\"";
        break;
      case '\\':
        escaped += "\\\\";
        break;
      case '\b':
        escaped += "\\b";
        break;
      case '\f':
        escaped += "\\f";
        break;
      case '\n':
        escaped += "\\n";
        break;
      case '\r':
        escaped += "\\r";
        break;
      case '\t':
        escaped += "\\t";
        break;
      default:
        if (value < 0x20 || value >= 0x80) {
          constexpr char hex[] = "0123456789abcdef";
          escaped += "\\u00";
          escaped += hex[value >> 4];
          escaped += hex[value & 0x0f];
        }
        else {
          escaped += static_cast<char>(value);
        }
        break;
    }
  }
  return escaped;
}

}  // namespace

uint64_t direct_ipr_monotonic_microseconds() noexcept
{
  using Clock = std::chrono::steady_clock;
  return static_cast<uint64_t>(
      std::chrono::duration_cast<std::chrono::microseconds>(Clock::now().time_since_epoch()).count());
}

bool direct_ipr_trace_enabled() noexcept
{
  const char *const path = std::getenv("CYCLES_HOUDINI_IPR_TRACE_PATH");
  return path && *path;
}

void emit_direct_ipr_trace(const DirectIprTraceEvent &event) noexcept
{
  try {
    const char *const path = std::getenv("CYCLES_HOUDINI_IPR_TRACE_PATH");
    if (!path || !*path) {
      return;
    }

    std::lock_guard<std::mutex> lock(trace_mutex());
    std::ofstream output(path, std::ios::out | std::ios::app | std::ios::binary);
    if (!output) {
      return;
    }

    const uint64_t sequence = trace_sequence().fetch_add(1, std::memory_order_relaxed) + 1;
    output << "{\"sequence\":" << sequence << ",\"monotonic_microseconds\":"
           << direct_ipr_monotonic_microseconds() << ",\"duration_microseconds\":"
           << event.duration_microseconds << ",\"camera_generation\":" << event.camera_generation
           << ",\"milestone\":\""
           << escape_trace_text(event.milestone) << "\",\"detail\":\""
           << escape_trace_text(event.detail) << "\"}\n";
    output.flush();
  }
  catch (...) {
    /* Observability must not alter the renderer's error or lifecycle behavior. */
  }
}

}  // namespace ccl::houdini
