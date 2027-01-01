# SPDX-License-Identifier: Apache-2.0
cmake_minimum_required(VERSION 3.22)
if(POLICY CMP0144)
  cmake_policy(SET CMP0144 NEW)
endif()

project(houdini_cycles VERSION 0.3.2 LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

# Default to symbol hiding on non-Windows so Cycles' internal OIIO/OSL/LLVM never collide with Houdini
set(CMAKE_CXX_VISIBILITY_PRESET hidden)
set(CMAKE_VISIBILITY_INLINES_HIDDEN ON)

# Ensure NDEBUG is defined on non-Debug configs so Houdini pxr.h never flips _DEBUG on
add_compile_definitions(
  $<$<CONFIG:Debug>:DEBUG>
  $<$<CONFIG:Debug>:_DEBUG>
  $<$<CONFIG:Release>:NDEBUG>
  $<$<CONFIG:MinSizeRel>:NDEBUG>
  $<$<CONFIG:RelWithDebInfo>:NDEBUG>
)

list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")

option(HOUDINI_CYCLES_BUILD_HYDRA "Build primary Solaris / Hydra 2 front-end (hdCycles, sdrCycles, mtlx_translator)" ON)
option(HOUDINI_CYCLES_BUILD_HDK "Build preserved Direct HDK front-end (hdk_bridge)" ON)
option(HOUDINI_CYCLES_BUILD_TESTS "Build CTest unit and contract suites" ON)
option(HOUDINI_CYCLES_BUILD_GPU_TESTS "Build and register native GPU tests for execution by the authorized GPU owner" OFF)
option(HOUDINI_CYCLES_BUILD_CYCLES_ENGINE "Build the selected Cycles engine targets" ON)
set(HOUDINI_CYCLES_ENGINE_SOURCE_DIR "${PROJECT_SOURCE_DIR}/third_party/cycles" CACHE PATH "Independent, pinned Cycles source checkout")
get_filename_component(HOUDINI_CYCLES_ENGINE_SOURCE_DIR "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}" ABSOLUTE BASE_DIR "${PROJECT_SOURCE_DIR}")
option(HOUDINI_CYCLES_ALLOW_OIDN_ABI "Allow linking Cycles OIDN inside Houdini 21 process" OFF)

if(HOUDINI_CYCLES_H21_OPTIX_PRESET)
  include(Houdini21Optix)
endif()
if(HOUDINI_CYCLES_H21_OPTIX_PRESET OR HOUDINI_CYCLES_PRODUCTION_PRESET)
  if(NOT HOUDINI_CYCLES_BUILD_CYCLES_ENGINE OR NOT HOUDINI_CYCLES_BUILD_HYDRA OR NOT HOUDINI_CYCLES_BUILD_HDK)
    message(FATAL_ERROR "Production presets require the Cycles engine and both Houdini front ends.")
  endif()
  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  # Every ordered patch layer is a configure input. Its tracked content is also
  # included in the frontend source identity embedded in all packaged DSOs.
  set(_hc_bootstrap_inputs "${PROJECT_SOURCE_DIR}/tools/build/bootstrap_cycles.py")
  set(_hc_patch_manifest "${PROJECT_SOURCE_DIR}/tools/build/cycles-patches.json")
  if(EXISTS "${_hc_patch_manifest}")
    file(READ "${_hc_patch_manifest}" _hc_patch_json)
    string(JSON _hc_patch_count LENGTH "${_hc_patch_json}")
    if(_hc_patch_count LESS 1)
      message(FATAL_ERROR "Cycles patch manifest must not be empty")
    endif()
    math(EXPR _hc_patch_last "${_hc_patch_count} - 1")
    foreach(_hc_patch_index RANGE 0 ${_hc_patch_last})
      string(JSON _hc_patch_path GET "${_hc_patch_json}" ${_hc_patch_index})
      list(APPEND _hc_bootstrap_inputs "${PROJECT_SOURCE_DIR}/${_hc_patch_path}")
    endforeach()
    list(APPEND _hc_bootstrap_inputs "${_hc_patch_manifest}")
  else()
    list(APPEND _hc_bootstrap_inputs "${PROJECT_SOURCE_DIR}/tools/build/cycles-h21.patch")
  endif()
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${_hc_bootstrap_inputs})
  execute_process(
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/tools/build/bootstrap_cycles.py" --destination "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}" --check
    RESULT_VARIABLE _cycles_bootstrap_result
  )
  if(NOT _cycles_bootstrap_result EQUAL 0)
    message(FATAL_ERROR "The production Cycles checkout did not pass verification. See Developer Build Quick Start in README.md.")
  endif()
endif()

# Force third_party/cycles to build core engine libraries only; top-level src/ owns Hydra & HDK targets
set(CYCLES_STANDALONE_REPOSITORY TRUE)
set(WITH_CYCLES_STANDALONE OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_STANDALONE_GUI OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_HYDRA_RENDER_DELEGATE OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_HYDRA_TESTS OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_HOUDINI_DIRECT OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_HOUDINI_TESTS OFF CACHE BOOL "" FORCE)

if(HOUDINI_CYCLES_H21_OPTIX_PRESET OR HOUDINI_CYCLES_PRODUCTION_PRESET OR (HOUDINI_ROOT AND EXISTS "${HOUDINI_ROOT}/toolkit/include/UT/UT_Version.h"))
  if(UNIX)
    include(HoudiniNativePlatform)
  endif()
  include(Houdini21Toolchain)
  houdini_cycles_configure_hdk()
  if(HOUDINI_CYCLES_PRODUCTION_PRESET AND NOT HOUDINI_CYCLES_H21_OPTIX_PRESET)
    include(HoudiniShaderDependencies)
  endif()
  set(HOUDINI_CYCLES_HAS_HDK TRUE)
else()
  set(HOUDINI_CYCLES_HAS_HDK FALSE)
  message(STATUS "HOUDINI_ROOT not set or incomplete; building host-only cycles_bridge & unit tests.")
endif()

if(HOUDINI_CYCLES_BUILD_CYCLES_ENGINE)
  if(NOT EXISTS "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/CMakeLists.txt")
    message(FATAL_ERROR "Cycles engine source missing. Run python tools/build/bootstrap_cycles.py or use the win-host-tests preset.")
  endif()
  if(OpenImageIO_DIR)
    find_package(OpenImageIO CONFIG QUIET)
    if(TARGET OpenImageIO::OpenImageIO)
      get_target_property(_oiio_inc OpenImageIO::OpenImageIO INTERFACE_INCLUDE_DIRECTORIES)
      if(_oiio_inc)
        set(_oiio_clean_inc)
        foreach(_d IN LISTS _oiio_inc)
          if(EXISTS "${_d}")
            list(APPEND _oiio_clean_inc "${_d}")
          endif()
        endforeach()
        set_target_properties(OpenImageIO::OpenImageIO PROPERTIES INTERFACE_INCLUDE_DIRECTORIES "${_oiio_clean_inc}")
      endif()
      if(NOT TARGET bf::dependencies::openimageio)
        add_library(bf::dependencies::openimageio ALIAS OpenImageIO::OpenImageIO)
      endif()
    endif()
  endif()
  add_subdirectory("${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}" "${PROJECT_BINARY_DIR}/third_party/cycles")
  if(TARGET cycles_node_catalog)
    # The Houdini catalog is tracked in src/hdCycles/resources. The standalone
    # generator is an explicit target and retains its own source identity check.
    set_property(TARGET cycles_node_catalog PROPERTY EXCLUDE_FROM_ALL TRUE)
  endif()
endif()

# Shared C++ core
add_subdirectory(src/common)
add_subdirectory(src/cycles_bridge)

# Primary front-end: Solaris / USD Hydra 2
if(HOUDINI_CYCLES_BUILD_HYDRA)
  add_subdirectory(src/mtlx_translator)
  if(HOUDINI_CYCLES_HAS_HDK)
    add_subdirectory(src/sdrCycles)
    add_subdirectory(src/hdCycles)
  endif()
endif()

# Preserved secondary front-end: Classic Direct HDK
if(HOUDINI_CYCLES_BUILD_HDK AND HOUDINI_CYCLES_HAS_HDK)
  add_subdirectory(src/hdk_bridge)
endif()

if(HOUDINI_CYCLES_BUILD_TESTS)
  enable_testing()
  add_subdirectory(tests/cpp)
endif()

include(BuildIdentity)
houdini_cycles_add_build_identity()
