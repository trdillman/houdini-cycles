# SPDX-License-Identifier: Apache-2.0
# Native Houdini SDK / OpenUSD ABI policy guard (H21 and H22).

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
  if(HOUDINI_CYCLES_EXPECT_HOUDINI_MAJOR)
    string(REGEX MATCH "^[0-9]+" _hc_houdini_major "${Houdini_VERSION}")
    if(NOT _hc_houdini_major STREQUAL HOUDINI_CYCLES_EXPECT_HOUDINI_MAJOR)
      message(FATAL_ERROR "Preset expects Houdini ${HOUDINI_CYCLES_EXPECT_HOUDINI_MAJOR}, SDK is ${Houdini_VERSION}")
    endif()
  endif()

  # Houdini's imported target otherwise appends /std:c++17 after the
  # engine's C++20 switch. Keep all other SDK ABI flags intact.
  get_target_property(_hc_sdk_options Houdini INTERFACE_COMPILE_OPTIONS)
  if(_hc_sdk_options)
    list(FILTER _hc_sdk_options EXCLUDE REGEX "(/std:c\\+\\+|-std=c\\+\\+)")
    set_property(TARGET Houdini PROPERTY INTERFACE_COMPILE_OPTIONS "${_hc_sdk_options}")
  endif()
  if(MSVC)
    # UT_Options in the H21 SDK still calls shared_ptr::unique(), removed from
    # MSVC's default C++20 surface. Restore only that SDK compatibility member.
    set_property(TARGET Houdini APPEND PROPERTY INTERFACE_COMPILE_DEFINITIONS
      _HAS_DEPRECATED_SHARED_PTR_UNIQUE=1)
  endif()
  if(Houdini_VERSION VERSION_LESS "22.0")
    # H21's UT_IndexedHashMap returns a 32-bit hash, while its bundled oneTBB
    # C++20 concept requires size_t. Keep the SDK's supported pre-concept path;
    # this changes template validation only, not the container or its ABI.
    set_property(TARGET Houdini APPEND PROPERTY INTERFACE_COMPILE_DEFINITIONS
      __TBB_USE_CONSTRAINTS=0)
  endif()
  file(STRINGS "${HOUDINI_ROOT}/toolkit/include/pxr/pxr.h" _hc_pxr_line REGEX "^#define PXR_VERSION [0-9]+")
  string(REGEX MATCH "[0-9]+$" _hc_pxr_version "${_hc_pxr_line}")
  if(NOT _hc_pxr_version)
    message(FATAL_ERROR "Cannot identify OpenUSD ABI from the SDK pxr.h")
  endif()
  set(HOUDINI_CYCLES_USD_VERSION "${_hc_pxr_version}" CACHE STRING "OpenUSD ABI from Houdini SDK" FORCE)
  if(_hc_pxr_version GREATER_EQUAL 2605)
    set(HDCYCLES_DISCOVERY_PLUGIN_BASE SdrDiscoveryPlugin PARENT_SCOPE)
    set(HDCYCLES_PARSER_PLUGIN_BASE SdrParserPlugin PARENT_SCOPE)
  else()
    set(HDCYCLES_DISCOVERY_PLUGIN_BASE NdrDiscoveryPlugin PARENT_SCOPE)
    set(HDCYCLES_PARSER_PLUGIN_BASE NdrParserPlugin PARENT_SCOPE)
  endif()

  # The imported SDK, rather than a Houdini-version guess, owns Python ABI.
  set(_hc_python_targets)
  foreach(minor RANGE 9 15)
    if(TARGET Houdini::Dep::python3.${minor})
      list(APPEND _hc_python_targets Houdini::Dep::python3.${minor})
      set(_hc_python_version "3.${minor}")
    endif()
  endforeach()
  list(LENGTH _hc_python_targets _hc_python_count)
  if(NOT _hc_python_count EQUAL 1)
    message(FATAL_ERROR "Expected exactly one SDK Python import target, found: ${_hc_python_targets}")
  endif()
  set(HOUDINI_CYCLES_PYTHON_TARGET "${_hc_python_targets}" PARENT_SCOPE)
  set(HOUDINI_CYCLES_PYTHON_VERSION "${_hc_python_version}" CACHE STRING "Python ABI from Houdini SDK" FORCE)
  set(HOUDINI_CYCLES_PYTHON_LIB_SUBDIR "python${_hc_python_version}libs" CACHE STRING "Houdini Python asset directory" FORCE)
  if(WIN32)
    set(HOUDINI_CYCLES_PACKAGE_PLATFORM windows PARENT_SCOPE)
  elseif(APPLE)
    set(HOUDINI_CYCLES_PACKAGE_PLATFORM macos PARENT_SCOPE)
  elseif(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    set(HOUDINI_CYCLES_PACKAGE_PLATFORM linux PARENT_SCOPE)
  else()
    message(FATAL_ERROR "Unsupported Houdini target platform: ${CMAKE_SYSTEM_NAME}")
  endif()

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
    if(NOT HOUDINI_CYCLES_STATIC_EMBREE_NO_SYCL)
      message(FATAL_ERROR
        "Houdini 21 builds require WITH_CYCLES_EMBREE=OFF unless a verified static, no-SYCL Embree 4 build is provided. "
        "Dynamic Embree 4/SYCL crashes during process teardown. "
        "To enable safely, build Embree 4 statically with -DEMBREE_STATIC_LIB=ON -DEMBREE_SYCL_SUPPORT=OFF, "
        "point -DEMBREE_ROOT_DIR=<prefix> (containing include/embree4/rtcore_config.h and static lib/embree4.lib), "
        "and pass -DHOUDINI_CYCLES_STATIC_EMBREE_NO_SYCL=ON.")
    endif()

    set(_hc_embree_root "${EMBREE_ROOT_DIR}")
    if(NOT _hc_embree_root AND DEFINED ENV{EMBREE_ROOT_DIR})
      set(_hc_embree_root "$ENV{EMBREE_ROOT_DIR}")
    endif()
    if(NOT _hc_embree_root AND CYCLES_PRECOMPILED_LIBRARIES_DIR)
      set(_hc_embree_root "${CYCLES_PRECOMPILED_LIBRARIES_DIR}/embree")
    endif()

    set(_hc_embree_config "${_hc_embree_root}/include/embree4/rtcore_config.h")
    if(WIN32)
      set(_hc_embree_lib "${_hc_embree_root}/lib/embree4.lib")
    else()
      set(_hc_embree_lib "${_hc_embree_root}/lib/libembree4.a")
    endif()
    if(NOT EXISTS "${_hc_embree_config}")
      message(FATAL_ERROR
        "HOUDINI_CYCLES_STATIC_EMBREE_NO_SYCL=ON requires Embree 4 headers at ${_hc_embree_config}. "
        "Pass -DEMBREE_ROOT_DIR=<static-no-sycl-embree-prefix>.")
    endif()

    file(READ "${_hc_embree_config}" _hc_embree_config_text)
    if(NOT _hc_embree_config_text MATCHES "(^|[\r\n])#define[ \t]+EMBREE_STATIC_LIB")
      message(FATAL_ERROR
        "Embree at '${_hc_embree_root}' is NOT a static build (missing '#define EMBREE_STATIC_LIB' in rtcore_config.h). "
        "Rebuild Embree 4 with -DEMBREE_STATIC_LIB=ON -DEMBREE_SYCL_SUPPORT=OFF.")
    endif()
    if(_hc_embree_config_text MATCHES "(^|[\r\n])#define[ \t]+EMBREE_SYCL_SUPPORT")
      message(FATAL_ERROR
        "Embree at '${_hc_embree_root}' was built WITH SYCL support ('#define EMBREE_SYCL_SUPPORT' in rtcore_config.h). "
        "Houdini 21 requires a no-SYCL build (-DEMBREE_SYCL_SUPPORT=OFF).")
    endif()

    if(NOT EXISTS "${_hc_embree_lib}")
      message(FATAL_ERROR
        "HOUDINI_CYCLES_STATIC_EMBREE_NO_SYCL=ON requires static library '${_hc_embree_lib}'.")
    endif()

    file(GLOB _hc_embree_package_configs
      "${_hc_embree_root}/lib/cmake/embree*/embree-config.cmake")
    list(LENGTH _hc_embree_package_configs _hc_embree_package_config_count)
    if(NOT _hc_embree_package_config_count EQUAL 1)
      message(FATAL_ERROR "Static Embree requires one installed embree-config.cmake declaring its tasking provider.")
    endif()
    list(GET _hc_embree_package_configs 0 _hc_embree_package_config)
    file(READ "${_hc_embree_package_config}" _hc_embree_package_text)
    if(NOT _hc_embree_package_text MATCHES "SET\\([ \t]*EMBREE_TASKING_SYSTEM[ \t]+TBB[ \t]*\\)")
      message(FATAL_ERROR
        "Static Embree must use Houdini's TBB tasking provider. INTERNAL tasking collides with OpenPGL's Embree helpers. "
        "Rebuild with tools/build/build_static_embree4.py --tbb-dir=<Houdini TBB config>.")
    endif()

    file(GLOB _hc_embree_sycl_artifacts
      "${_hc_embree_root}/lib/*sycl*"
      "${_hc_embree_root}/bin/*sycl*"
      "${_hc_embree_root}/bin/embree4*.dll"
      "${_hc_embree_root}/lib/libembree4.so*"
      "${_hc_embree_root}/lib/libembree4*.dylib")
    if(_hc_embree_sycl_artifacts)
      message(FATAL_ERROR
        "Embree at '${_hc_embree_root}' contains disallowed SYCL or dynamic Embree runtime artifacts: "
        "${_hc_embree_sycl_artifacts}")
    endif()

    unset(_hc_embree_root)
    unset(_hc_embree_config)
    unset(_hc_embree_lib)
    unset(_hc_embree_config_text)
    unset(_hc_embree_sycl_artifacts)
    unset(_hc_embree_package_configs)
    unset(_hc_embree_package_config_count)
    unset(_hc_embree_package_config)
    unset(_hc_embree_package_text)
  endif()

  if(Houdini_VERSION VERSION_GREATER_EQUAL "21" AND WITH_CYCLES_OPENIMAGEDENOISE AND NOT HOUDINI_CYCLES_ALLOW_OIDN_ABI)
    message(WARNING
      "Houdini 21 ships an ONNX Runtime that can conflict with Cycles' OIDN build. "
      "Defaulting to OptiX denoiser in-process; pass -DHOUDINI_CYCLES_ALLOW_OIDN_ABI=ON only with an isolated OIDN build.")
  endif()

  # Resolve Houdini USD & MaterialX paths
  set(HOUDINI_USD_INCLUDE_DIR "${HOUDINI_ROOT}/toolkit/include" CACHE PATH "Houdini OpenUSD headers")
  if(WIN32)
    set(_hc_dsolib "${HOUDINI_ROOT}/custom/houdini/dsolib")
  elseif(EXISTS "${HOUDINI_ROOT}/dsolib")
    set(_hc_dsolib "${HOUDINI_ROOT}/dsolib")
  elseif(APPLE AND EXISTS "${HOUDINI_ROOT}/Libraries")
    set(_hc_dsolib "${HOUDINI_ROOT}/Libraries")
  else()
    message(FATAL_ERROR "No native Houdini dsolib/Libraries directory under ${HOUDINI_ROOT}")
  endif()
  set(HOUDINI_DSOLIB_DIR "${_hc_dsolib}" CACHE PATH "Houdini import libs")

  if(WITH_CYCLES_PTEX)
    find_path(PTEX_INCLUDE_DIR NAMES Ptexture.h
      HINTS "${PTEX_ROOT_DIR}/include" "${HOUDINI_ROOT}/toolkit/include" NO_DEFAULT_PATH)
    find_library(PTEX_LIBRARY NAMES Ptex Ptex_sidefx
      HINTS "${PTEX_ROOT_DIR}/lib" "${HOUDINI_DSOLIB_DIR}" NO_DEFAULT_PATH)
    if(NOT PTEX_INCLUDE_DIR OR NOT PTEX_LIBRARY)
      message(FATAL_ERROR "WITH_CYCLES_PTEX requires ABI-matched Ptexture.h and Ptex library; set PTEX_ROOT_DIR or PTEX_INCLUDE_DIR/PTEX_LIBRARY explicitly")
    endif()
  endif()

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
