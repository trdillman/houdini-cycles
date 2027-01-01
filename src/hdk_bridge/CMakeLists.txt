# SPDX-FileCopyrightText: 2011-2026 Blender Foundation
#
# SPDX-License-Identifier: Apache-2.0

if(NOT HOUDINI_ROOT OR NOT EXISTS "${HOUDINI_ROOT}/toolkit/include/UT/UT_Version.h")
  message(FATAL_ERROR
    "WITH_CYCLES_HOUDINI_DIRECT requires HOUDINI_ROOT to identify an exact Houdini HDK")
endif()

if(NOT TARGET Houdini)
  find_package(Houdini CONFIG REQUIRED
    PATHS "${HOUDINI_ROOT}/toolkit/cmake"
    NO_DEFAULT_PATH
  )
  # Share this exact HDK color provider with the sibling display contract test.
  set_property(TARGET Houdini::Dep::OpenColorIO PROPERTY IMPORTED_GLOBAL TRUE)
endif()
include("${CMAKE_CURRENT_SOURCE_DIR}/houdini_build_policy.cmake")
cycles_houdini_validate_build_policy()

# Houdini checks the compiler identity exported by UT_DSOVersion.h before it
# calls an operator registration entry point. Houdini 20.5.278 accepts the
# VS 2022 17.9 toolset (_MSC_VER 1939), but rejects newer compiler identities
# with a modal "Incompatible compiler versions" error. Fail during configure
# instead of producing a DSO that dependency-only tests can load but Houdini
# will silently reject in headless discovery.
if(MSVC AND Houdini_VERSION VERSION_EQUAL "20.5.278" AND MSVC_VERSION GREATER 1939)
  message(FATAL_ERROR
    "Houdini 20.5.278 direct DSOs require MSVC 14.39 / _MSC_VER 1939 or older; "
    "the active compiler reports _MSC_VER ${MSVC_VERSION}. Install Visual Studio "
    "component Microsoft.VisualStudio.Component.VC.14.39.17.9.x86.x64 and configure "
    "from a vcvars environment selected with -vcvars_ver=14.39. Do not override "
    "HoudiniCompilerVersion: that would falsify the HDK ABI identity.")
endif()

set(CYCLES_HOUDINI_DSO_OUTPUT_DIR "${CMAKE_BINARY_DIR}/houdini/dso" CACHE PATH
  "Artifact-local output directory for the direct Cycles Houdini DSO")

# Preserve the public houdini/*.h include namespace without copying frontend
# files into the independently pinned engine source checkout.
file(GLOB _hdk_headers CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/*.h")
foreach(_header IN LISTS _hdk_headers)
  get_filename_component(_name "${_header}" NAME)
  file(WRITE "${CMAKE_CURRENT_BINARY_DIR}/include/houdini/${_name}"
    "#include \"${_header}\"\n")
endforeach()

add_library(cycles_houdini_direct STATIC
  device_policy.cpp
  device_policy.h
  houdini_abi.cpp
  houdini_abi.h
  houdini_material_catalog.cpp
  houdini_material_catalog.h
  houdini_material_terminal_contract.cpp
  houdini_material_terminal_contract.h
  packed_instance_contract.cpp
  packed_instance_contract.h
  houdini_scene_extraction_contract.cpp
  houdini_scene_extraction_contract.h
  material_graph_contract.cpp
  material_graph_contract.h
  direct_ipr_trace.cpp
  direct_ipr_trace.h
  latest_camera_update_queue.cpp
  latest_camera_update_queue.h
  cycles_ipr_controller.cpp
  cycles_ipr_controller.h
  render_bridge.cpp
  render_bridge.h
  render_output_validation.cpp
  render_output_validation.h
  scene_viewer_frame_store.cpp
  scene_viewer_frame_store.h
  scene_viewer_hud.cpp
  scene_viewer_hud.h
  scene_snapshot.cpp
  scene_snapshot.h
)
target_include_directories(cycles_houdini_direct
  PUBLIC "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src" "${CMAKE_CURRENT_BINARY_DIR}/include"
  PRIVATE "${HOUDINI_ROOT}/toolkit/include"
)
set_property(TARGET cycles_houdini_direct PROPERTY CXX_STANDARD 20)
if(NOT TARGET Houdini::Dep::openvdb_sesi)
  message(FATAL_ERROR
    "WITH_CYCLES_HOUDINI_DIRECT volume support requires Houdini::Dep::openvdb_sesi; "
    "do not substitute a non-Houdini OpenVDB runtime")
endif()

if(TARGET Houdini::Dep::tbb12)
  set(_cycles_houdini_tbb_target Houdini::Dep::tbb12)
elseif(TARGET Houdini::Dep::tbb)
  set(_cycles_houdini_tbb_target Houdini::Dep::tbb)
else()
  message(FATAL_ERROR
    "WITH_CYCLES_HOUDINI_DIRECT volume support requires Houdini's TBB import target")
endif()
target_link_libraries(cycles_houdini_direct
  PUBLIC
    cycles_bridge
    Houdini::Dep::openvdb_sesi
    ${_cycles_houdini_tbb_target}
)
unset(_cycles_houdini_tbb_target)

set(_cycles_houdini_runtime_libraries
  cycles_device
  cycles_kernel
  cycles_scene
  cycles_session
  cycles_bvh
  cycles_subd
  cycles_graph
  cycles_util
)
if(WITH_CYCLES_OSL)
  list(APPEND _cycles_houdini_runtime_libraries cycles_kernel_osl)
endif()
if(TARGET extern_sky)
  list(APPEND _cycles_houdini_runtime_libraries extern_sky)
elseif(TARGET bf_intern_sky)
  list(APPEND _cycles_houdini_runtime_libraries bf_intern_sky)
endif()
cycles_external_libraries_append(_cycles_houdini_runtime_libraries)

add_library(cycles_houdini_runtime STATIC
  cycles_scene_session_adapter.cpp
  cycles_scene_session_adapter.h
  material_graph_translator.cpp
  material_graph_translator.h
)
target_include_directories(cycles_houdini_runtime PUBLIC "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src")
target_link_libraries(cycles_houdini_runtime
  PUBLIC cycles_houdini_direct
  PUBLIC ${_cycles_houdini_runtime_libraries}
)
set_property(TARGET cycles_houdini_runtime PROPERTY CXX_STANDARD 20)

find_library(CYCLES_HOUDINI_DM_LIBRARY
  NAMES DM libDM
  PATHS "${HOUDINI_DSOLIB_DIR}"
  NO_DEFAULT_PATH
  REQUIRED
)
find_library(CYCLES_HOUDINI_RE_LIBRARY
  NAMES RE libRE
  PATHS "${HOUDINI_DSOLIB_DIR}"
  NO_DEFAULT_PATH
  REQUIRED
)
find_library(CYCLES_HOUDINI_GUI_LIBRARY
  NAMES GUI libGUI
  PATHS "${HOUDINI_DSOLIB_DIR}"
  NO_DEFAULT_PATH
  REQUIRED
)

add_library(cycles_houdini_rop SHARED
  cycles_rop_node.cpp
  cycles_rop_node.h
  direct_scene_change_observer.cpp
  direct_scene_change_observer.h
  cycles_scene_viewer_display.cpp
  cycles_scene_viewer_display.h
  scene_viewer_display_color.cpp
  scene_viewer_display_color.h
  houdini_material_extractor.cpp
  houdini_material_extractor.h
  houdini_scene_extractor.cpp
  houdini_scene_extractor.h
)
target_include_directories(cycles_houdini_rop PRIVATE ..)
target_link_libraries(cycles_houdini_rop
  PRIVATE
    cycles_houdini_runtime
    Houdini
    Houdini::Dep::OpenColorIO
    ${CYCLES_HOUDINI_DM_LIBRARY}
    ${CYCLES_HOUDINI_RE_LIBRARY}
    ${CYCLES_HOUDINI_GUI_LIBRARY}
)
if(WITH_CYCLES_HOUDINI_TESTS)
  target_compile_definitions(cycles_houdini_rop PRIVATE CYCLES_HOUDINI_TESTING)
endif()
set_property(TARGET cycles_houdini_rop PROPERTY CXX_STANDARD 20)
houdini_configure_target(cycles_houdini_rop INSTDIR "${CYCLES_HOUDINI_DSO_OUTPUT_DIR}")
install(TARGETS cycles_houdini_rop
  RUNTIME DESTINATION houdini/dso
  LIBRARY DESTINATION houdini/dso
)
if(CYCLES_STANDALONE_REPOSITORY AND NOT WITH_CYCLES_STANDALONE)
  # Plugin-only builds still need the precompiled Cycles runtime family staged
  # for cmake --install; the exact package tool then overlays and verifies the
  # ABI-sensitive OIIO family in its higher-priority bin directory.
  cycles_install_libraries(cycles_houdini_rop)
endif()
