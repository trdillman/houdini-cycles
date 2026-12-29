# SPDX-License-Identifier: Apache-2.0
# Houdini 21.0.440 / OpenUSD 25.05 / MSVC ABI Policy Guard

function(houdini_cycles_configure_hdk)
  if(NOT HOUDINI_ROOT OR NOT EXISTS "${HOUDINI_ROOT}/toolkit/include/UT/UT_Version.h")
    message(FATAL_ERROR
      "HOUDINI_ROOT must point to an installed Houdini HDK (e.g. C:/Program Files/Side Effects Software/Houdini 21.0.440)")
  endif()

  if(HOUDINI_CYCLES_H21_OPTIX_PRESET)
    set(_houdini_version_args "21.0.440" EXACT)
  endif()
  find_package(Houdini ${_houdini_version_args} CONFIG REQUIRED
    PATHS "${HOUDINI_ROOT}/toolkit/cmake"
    NO_DEFAULT_PATH
  )
  set(Houdini_VERSION "${Houdini_VERSION}" PARENT_SCOPE)

  if(TARGET Houdini::Dep::OpenColorIO)
    set_property(TARGET Houdini::Dep::OpenColorIO PROPERTY IMPORTED_GLOBAL TRUE)
  endif()

  if(NOT TARGET Houdini::Dep::openvdb_sesi)
    message(FATAL_ERROR
      "Houdini::Dep::openvdb_sesi is required for zero-copy OpenVDB handoff; "
      "do not substitute a non-Houdini OpenVDB runtime.")
  endif()

  if(TARGET Houdini::Dep::tbb12)
    set(HOUDINI_CYCLES_TBB_TARGET Houdini::Dep::tbb12 PARENT_SCOPE)
  elseif(TARGET Houdini::Dep::tbb)
    set(HOUDINI_CYCLES_TBB_TARGET Houdini::Dep::tbb PARENT_SCOPE)
  else()
    message(FATAL_ERROR "Houdini TBB import target (tbb12/tbb) not found.")
  endif()

  # Hard-won Houdini 21 ABI guards (ported from upstream/cycles/src/houdini/houdini_build_policy.cmake)
  if(Houdini_VERSION VERSION_GREATER_EQUAL "21" AND WITH_CYCLES_EMBREE)
    message(FATAL_ERROR
      "Houdini 21 builds require WITH_CYCLES_EMBREE=OFF: Embree 4.4/SYCL8 crashes during process teardown.")
  endif()

  if(Houdini_VERSION VERSION_GREATER_EQUAL "21" AND WITH_CYCLES_OPENIMAGEDENOISE AND NOT HOUDINI_CYCLES_ALLOW_OIDN_ABI)
    message(WARNING
      "Houdini 21 ships an ONNX Runtime that can conflict with Cycles' OIDN build. "
      "Defaulting to OptiX denoiser in-process; pass -DHOUDINI_CYCLES_ALLOW_OIDN_ABI=ON only with an isolated OIDN build.")
  endif()

  # Resolve Houdini USD & MaterialX paths
  set(HOUDINI_USD_INCLUDE_DIR "${HOUDINI_ROOT}/toolkit/include" CACHE PATH "Houdini OpenUSD headers")
  set(HOUDINI_DSOLIB_DIR "${HOUDINI_ROOT}/custom/houdini/dsolib" CACHE PATH "Houdini import libs")

  find_library(HOUDINI_DM_LIBRARY NAMES DM libDM PATHS "${HOUDINI_DSOLIB_DIR}" NO_DEFAULT_PATH REQUIRED)
  find_library(HOUDINI_RE_LIBRARY NAMES RE libRE PATHS "${HOUDINI_DSOLIB_DIR}" NO_DEFAULT_PATH REQUIRED)
  find_library(HOUDINI_GUI_LIBRARY NAMES GUI libGUI PATHS "${HOUDINI_DSOLIB_DIR}" NO_DEFAULT_PATH REQUIRED)
  find_library(HOUDINI_FS_LIBRARY NAMES FS libFS PATHS "${HOUDINI_DSOLIB_DIR}" NO_DEFAULT_PATH)
  find_library(HOUDINI_UT_LIBRARY NAMES UT libUT PATHS "${HOUDINI_DSOLIB_DIR}" NO_DEFAULT_PATH)

  set(HOUDINI_DM_LIBRARY "${HOUDINI_DM_LIBRARY}" PARENT_SCOPE)
  set(HOUDINI_RE_LIBRARY "${HOUDINI_RE_LIBRARY}" PARENT_SCOPE)
  set(HOUDINI_GUI_LIBRARY "${HOUDINI_GUI_LIBRARY}" PARENT_SCOPE)
  set(HOUDINI_FS_LIBRARY "${HOUDINI_FS_LIBRARY}" PARENT_SCOPE)
  set(HOUDINI_UT_LIBRARY "${HOUDINI_UT_LIBRARY}" PARENT_SCOPE)
endfunction()
