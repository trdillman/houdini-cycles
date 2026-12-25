/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <cstdint>

namespace ccl::houdini {

struct DirectIprTraceEvent {
  uint64_t sequence;
  uint64_t camera_generation;
  const char *milestone;
  const char *detail;
  uint64_t duration_microseconds = 0;
};

uint64_t direct_ipr_monotonic_microseconds() noexcept;

/* True when CYCLES_HOUDINI_IPR_TRACE_PATH is set, so callers can skip building costly detail. */
bool direct_ipr_trace_enabled() noexcept;

/* Writes an opt-in, best-effort trace record. This must never affect rendering. */
void emit_direct_ipr_trace(const DirectIprTraceEvent &event) noexcept;

}  // namespace ccl::houdini
