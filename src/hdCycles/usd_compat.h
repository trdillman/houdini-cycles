// SPDX-License-Identifier: Apache-2.0
#pragma once

// OpenUSD version compatibility shim for Houdini 21.0 (OpenUSD 25.05) and
// Houdini 22.0 (OpenUSD 26.05). All PXR_VERSION checks should live here so
// render delegate sources stay free of scattered version conditionals.

#include <pxr/pxr.h>

#ifndef PXR_VERSION
#  error "PXR_VERSION must be defined by <pxr/pxr.h>."
#endif

// OpenUSD version feature guards.
#if PXR_VERSION >= 2505
#  define HDCYCLES_HAS_USD_2505 1
#else
#  define HDCYCLES_HAS_USD_2505 0
#endif

#if PXR_VERSION >= 2605
#  define HDCYCLES_HAS_USD_2605 1
#else
#  define HDCYCLES_HAS_USD_2605 0
#endif

// Hydra 2 Scene Index availability.
#if PXR_VERSION >= 2505
#  define HDCYCLES_HAS_HYDRA_2 1
#else
#  define HDCYCLES_HAS_HYDRA_2 0
#endif

// Python runtime library subdir hint matching Houdini's embedded Python minor.
// Override via compiler flag (-DHDCYCLES_PYTHON_LIB_SUBDIR="python3.x") if a
// custom Houdini build bundles a different Python version.
#ifndef HDCYCLES_PYTHON_LIB_SUBDIR
#  if HDCYCLES_HAS_USD_2605
#    define HDCYCLES_PYTHON_LIB_SUBDIR "python3.13"
#  else
#    define HDCYCLES_PYTHON_LIB_SUBDIR "python3.11"
#  endif
#endif

// Sdr / Ndr shader registry compatibility hints.
// OpenUSD 25.05+ prefers Sdr over deprecated Ndr APIs; OpenUSD 26.05+ may
// remove remaining legacy Ndr aliases in favor of Sdr-native types.
#if HDCYCLES_HAS_USD_2605
#  define HDCYCLES_SDR_USES_UNIFIED_NODE_API 1
#  define HDCYCLES_SDR_HAS_LEGACY_NDR_ALIASES 0
#else
#  define HDCYCLES_SDR_USES_UNIFIED_NODE_API 0
#  define HDCYCLES_SDR_HAS_LEGACY_NDR_ALIASES 1
#endif

// Hydra 2 Scene Index API compatibility hints.
#if HDCYCLES_HAS_USD_2605
#  define HDCYCLES_HYDRA2_HAS_USD_2605_SCENE_INDEX 1
#else
#  define HDCYCLES_HYDRA2_HAS_USD_2605_SCENE_INDEX 0
#endif

namespace HdCycles {
namespace UsdCompat {

constexpr int kPxrVersion = PXR_VERSION;
constexpr bool kHasUsd2505 = (HDCYCLES_HAS_USD_2505 != 0);
constexpr bool kHasUsd2605 = (HDCYCLES_HAS_USD_2605 != 0);
constexpr bool kHasHydra2 = (HDCYCLES_HAS_HYDRA_2 != 0);
constexpr const char *kPythonLibSubdir = HDCYCLES_PYTHON_LIB_SUBDIR;

// Returns the preferred Sdr shader property/node metadata lookup strategy tag.
constexpr bool HasUnifiedSdrNodeApi() noexcept
{
  return HDCYCLES_SDR_USES_UNIFIED_NODE_API != 0;
}

// Helper for SdrDiscoveryResult source type token lookups across 25.05 / 26.05.
template<typename SdrResultT>
inline auto GetSdrNodeIdentifier(const SdrResultT &result) -> decltype(result.identifier)
{
  return result.identifier;
}

}  // namespace UsdCompat
}  // namespace HdCycles
