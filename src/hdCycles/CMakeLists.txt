# SPDX-FileCopyrightText: 2022 Blender Foundation
#
# SPDX-License-Identifier: Apache-2.0

#####################################################################
# Cycles Hydra render delegate
#####################################################################

set(INC
  "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src"
  "${CMAKE_CURRENT_SOURCE_DIR}"
)
set(INC_SYS
)

set(LIB
  cycles_scene
  cycles_session
  cycles_graph
  PUBLIC bf::dependencies::openimageio
)
if(TARGET bf::dependencies::epoxy)
  list(APPEND LIB bf::dependencies::epoxy)
endif()
cycles_external_libraries_append(LIB)

set(SRC_HD_CYCLES_HEADERS
  attribute.h
  bake.h
  camera.h
  config.h
  curves.h
  deep.h
  deep_output.h
  deep_samples.h
  deep_products.h
  dielectric_priority_setting.h
  field.h
  file_reader.h
  geometry.h
  gaussian_splat.h
  houdini_image.h
  geometry.inl
  geometry_light.h
  geometry_light_scene_index.h
  instancer.h
  instancer_transform.h
  light.h
  light_controls.h
  light_filter.h
  light_color_space.h
  light_graph_support.h
  light_graph_util.h
  light_link_registry.h
  light_materialx.h
  light_normal_map.h
  light_triangulate.h
  material.h
  houdini_shader_builder.h
  material_override.h
  mesh.h
  mesh_face_values.h
  node_util.h
  output_driver.h
  graph_util.h
  outline.h
  parallax_occlusion.h
  pointcloud.h
  render_buffer.h
  viewport_resolution.h
  viewport_wireframe.h
  viewport_overlay.h
  render_delegate.h
  render_pass.h
  scene_index_filters.h
  session.h
  usd_texture_colorspace.h
  volume.h
  viewport_hud.h
)

set(SRC_HD_CYCLES
  attribute.cpp
  bake.cpp
  curves.cpp
  deep_output.cpp
  deep_products.cpp
  camera.cpp
  field.cpp
  file_reader.cpp
  geometry.cpp
  gaussian_splat.cpp
  houdini_image.cpp
  geometry_light.cpp
  geometry_light_scene_index.cpp
  instancer.cpp
  light.cpp
  light_filter.cpp
  light_color_space.cpp
  light_graph_support.cpp
  light_link_registry.cpp
  light_materialx.cpp
  light_normal_map.cpp
  material.cpp
  houdini_shader_builder.cpp
  material_override.cpp
  mesh.cpp
  mesh_face_values.cpp
  mesh_wireframe.cpp
  viewport_overlay.cpp
  node_util.cpp
  output_driver.cpp
  outline.cpp
  dome_texture.cpp
  dome_texture.h
  parallax_occlusion.cpp
  pointcloud.cpp
  render_buffer.cpp
  render_delegate.cpp
  render_pass.cpp
  session.cpp
  viewport_hud.cpp
  viewport_memory.cpp
  volume.cpp
)

# Enable HgiGL DisplayDriver when Houdini OpenUSD headers provide hgiGL.
if(EXISTS "${HOUDINI_USD_INCLUDE_DIR}/pxr/imaging/hgiGL" OR EXISTS "${USD_INCLUDE_DIR}/pxr/imaging/hgiGL")
  add_definitions(-DWITH_HYDRA_DISPLAY_DRIVER)
  list(APPEND SRC_HD_CYCLES display_driver.cpp)
  list(APPEND SRC_HD_CYCLES viewport_wireframe_gl.cpp)
  list(APPEND SRC_HD_CYCLES_HEADERS display_driver.h viewport_wireframe_gl.h)
  find_path(HDCYCLES_EPOXY_INCLUDE_DIR
    NAMES epoxy/gl.h
    PATHS
      "${CYCLES_PRECOMPILED_LIBRARIES_DIR}/epoxy/include"
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/lib/legacy/windows_x64/epoxy/include"
    NO_DEFAULT_PATH
  )
  find_library(HDCYCLES_EPOXY_LIBRARY
    NAMES epoxy libepoxy
    PATHS
      "${CYCLES_PRECOMPILED_LIBRARIES_DIR}/epoxy/lib"
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/lib/legacy/windows_x64/epoxy/lib"
    NO_DEFAULT_PATH
  )
  if(HDCYCLES_EPOXY_INCLUDE_DIR)
    list(APPEND INC_SYS "${HDCYCLES_EPOXY_INCLUDE_DIR}")
  endif()
endif()

# Silence warning from USD headers using deprecated TBB header.
add_definitions(
  -D__TBB_show_deprecation_message_atomic_H
  -D__TBB_show_deprecation_message_task_H
)

include_directories(${INC})
include_directories(SYSTEM ${INC_SYS})

find_library(HDCYCLES_USD_AR_LIBRARY
  NAMES pxr_ar ar
  HINTS
    ${USD_LIBRARY_DIR}
    ${HOUDINI_DSOLIB_DIR}
    ${HOUDINI_ROOT}/dsolib
    ${HOUDINI_ROOT}/Frameworks/Houdini.framework/Libraries
  NO_DEFAULT_PATH
)

set(HDCYCLES_USD_AR_LINK_LIBRARIES)
if(HDCYCLES_USD_AR_LIBRARY)
  list(APPEND HDCYCLES_USD_AR_LINK_LIBRARIES ${HDCYCLES_USD_AR_LIBRARY})
else()
  set(_hdcycles_usd_monolithic OFF)
  foreach(_hdcycles_usd_library ${USD_LIBRARIES} ${USD_LIBRARY})
    get_filename_component(_hdcycles_usd_library_name "${_hdcycles_usd_library}" NAME_WE)
    if(_hdcycles_usd_library_name MATCHES "^(lib)?usd_(usd_)?m?s?$")
      set(_hdcycles_usd_monolithic ON)
    endif()
  endforeach()
  if(NOT _hdcycles_usd_monolithic)
    message(FATAL_ERROR "USD Ar library is required for Hydra asset path resolution")
  endif()
endif()

find_library(HDCYCLES_USD_JS_LIBRARY
  NAMES pxr_js js
  HINTS
    ${USD_LIBRARY_DIR}
    ${HOUDINI_DSOLIB_DIR}
    ${HOUDINI_ROOT}/dsolib
    ${HOUDINI_ROOT}/Frameworks/Houdini.framework/Libraries
  NO_DEFAULT_PATH
)
if(NOT HDCYCLES_USD_JS_LIBRARY)
  message(FATAL_ERROR "USD Js library is required for catalog discovery metadata")
endif()

find_library(HDCYCLES_HOUDINI_FS_LIBRARY
  NAMES libFS FS
  HINTS
    ${HOUDINI_DSOLIB_DIR}
    ${HOUDINI_ROOT}/dsolib
    ${HOUDINI_ROOT}/Frameworks/Houdini.framework/Libraries
  NO_DEFAULT_PATH
)

set(HDCYCLES_HOUDINI_FS_LINK_LIBRARIES)
if(HDCYCLES_HOUDINI_FS_LIBRARY)
  list(APPEND HDCYCLES_HOUDINI_FS_LINK_LIBRARIES ${HDCYCLES_HOUDINI_FS_LIBRARY})
else()
  message(WARNING "Houdini FS library was not found; Houdini image resources will not be materialized")
endif()

find_library(HDCYCLES_HOUDINI_UT_LIBRARY
  NAMES libUT UT
  HINTS
    ${HOUDINI_DSOLIB_DIR}
    ${HOUDINI_ROOT}/dsolib
    ${HOUDINI_ROOT}/Frameworks/Houdini.framework/Libraries
  NO_DEFAULT_PATH
)

set(HDCYCLES_HOUDINI_UT_LINK_LIBRARIES)
if(HDCYCLES_HOUDINI_UT_LIBRARY)
  list(APPEND HDCYCLES_HOUDINI_UT_LINK_LIBRARIES ${HDCYCLES_HOUDINI_UT_LIBRARY})
else()
  message(WARNING "Houdini UT library was not found; Houdini image resources will not be materialized")
endif()

if(HDCYCLES_HOUDINI_FS_LIBRARY AND HDCYCLES_HOUDINI_UT_LIBRARY)
  add_definitions(-DHDCYCLES_WITH_HOUDINI_FS_TEXTURES)
endif()

find_library(HDCYCLES_HOUDINI_IMG_LIBRARY
  NAMES libIMG IMG
  HINTS
    ${HOUDINI_DSOLIB_DIR}
    ${HOUDINI_ROOT}/dsolib
    ${HOUDINI_ROOT}/Frameworks/Houdini.framework/Libraries
  NO_DEFAULT_PATH
)

find_library(HDCYCLES_HOUDINI_PXL_LIBRARY
  NAMES libPXL PXL
  HINTS
    ${HOUDINI_DSOLIB_DIR}
    ${HOUDINI_ROOT}/dsolib
    ${HOUDINI_ROOT}/Frameworks/Houdini.framework/Libraries
  NO_DEFAULT_PATH
)

find_library(HDCYCLES_HOUDINI_TIL_LIBRARY
  NAMES libTIL TIL
  HINTS
    ${HOUDINI_DSOLIB_DIR}
    ${HOUDINI_ROOT}/dsolib
    ${HOUDINI_ROOT}/Frameworks/Houdini.framework/Libraries
  NO_DEFAULT_PATH
)

set(HDCYCLES_HOUDINI_IMG_LINK_LIBRARIES)
if(HDCYCLES_HOUDINI_IMG_LIBRARY AND HDCYCLES_HOUDINI_PXL_LIBRARY AND HDCYCLES_HOUDINI_TIL_LIBRARY)
  list(APPEND HDCYCLES_HOUDINI_IMG_LINK_LIBRARIES
    ${HDCYCLES_HOUDINI_IMG_LIBRARY}
    ${HDCYCLES_HOUDINI_PXL_LIBRARY}
    ${HDCYCLES_HOUDINI_TIL_LIBRARY}
  )
  add_definitions(-DHDCYCLES_WITH_HOUDINI_IMG_TEXTURES)
else()
  message(WARNING "Houdini IMG/PXL/TIL libraries were not found; live op: Copernicus textures will not be materialized")
endif()

add_library(cycles_hydra STATIC
  ${SRC_HD_CYCLES}
  ${SRC_HD_CYCLES_HEADERS}
)
set(HDCYCLES_LIGHT_MATERIALX_LIBRARIES)
foreach(_light_mtlx_component pxr_hdMtlx MaterialXCore MaterialXFormat)
  find_library(HDCYCLES_LIGHT_${_light_mtlx_component}_LIBRARY
    NAMES ${_light_mtlx_component} lib${_light_mtlx_component}
    PATHS
      "${HOUDINI_ROOT}/custom/houdini/dsolib"
      "${HOUDINI_ROOT}/dsolib"
      "${HOUDINI_ROOT}/lib"
      "${HOUDINI_ROOT}/Frameworks/Houdini.framework/Libraries"
    NO_DEFAULT_PATH
  )
  if(NOT HDCYCLES_LIGHT_${_light_mtlx_component}_LIBRARY)
    message(FATAL_ERROR "Houdini SDK ${_light_mtlx_component} is required for connected light filters")
  endif()
  list(APPEND HDCYCLES_LIGHT_MATERIALX_LIBRARIES
    "${HDCYCLES_LIGHT_${_light_mtlx_component}_LIBRARY}")
endforeach()
target_compile_definitions(cycles_hydra PRIVATE WITH_HYDRA_MATERIALX)
target_link_libraries(cycles_hydra PUBLIC ${HDCYCLES_LIGHT_MATERIALX_LIBRARIES})
set_property(TARGET cycles_hydra PROPERTY CXX_STANDARD 20)

target_compile_options(cycles_hydra
  PRIVATE
  $<$<CXX_COMPILER_ID:MSVC>:/std:c++20 /wd4003 /wd4244 /wd4506>
  $<$<CXX_COMPILER_ID:GNU>:-Wno-float-conversion -Wno-double-promotion -Wno-deprecated>
)

target_compile_definitions(cycles_hydra
  PRIVATE
  GLOG_NO_ABBREVIATED_SEVERITIES=1
  $<$<BOOL:${WITH_CYCLES_OSL}>:WITH_OSL>
  $<$<BOOL:${WITH_CYCLES_OPENCOLORIO}>:WITH_OCIO>
  $<$<BOOL:${WITH_CYCLES_OPENIMAGEDENOISE}>:WITH_OPENIMAGEDENOISE>
  $<$<BOOL:${WITH_CYCLES_EMBREE}>:WITH_EMBREE>
  OSL_DEBUG=$<CONFIG:DEBUG>
  TBB_USE_DEBUG=$<CONFIG:DEBUG>
  $<$<CXX_COMPILER_ID:MSVC>:NOMINMAX=1>
)

target_compile_options(cycles_hydra
  PRIVATE
  ${BOOST_DEFINITIONS}
)

find_library(HOUDINI_PXR_HGI_LIBRARY
  NAMES libpxr_hgi pxr_hgi hgi
  PATHS "${HOUDINI_DSOLIB_DIR}"
  NO_DEFAULT_PATH
)
find_library(HOUDINI_PXR_HGIGL_LIBRARY
  NAMES libpxr_hgiGL pxr_hgiGL hgiGL
  PATHS "${HOUDINI_DSOLIB_DIR}"
  NO_DEFAULT_PATH
)
find_library(HOUDINI_PXR_HGIINTEROP_LIBRARY
  NAMES libpxr_hgiInterop pxr_hgiInterop hgiInterop
  PATHS "${HOUDINI_DSOLIB_DIR}"
  NO_DEFAULT_PATH
)

target_link_libraries(cycles_hydra
  PUBLIC
  cycles_common
  cycles_bridge
  mtlx_translator
  Houdini
  $<$<BOOL:${HOUDINI_PXR_HGI_LIBRARY}>:${HOUDINI_PXR_HGI_LIBRARY}>
  $<$<BOOL:${HOUDINI_PXR_HGIGL_LIBRARY}>:${HOUDINI_PXR_HGIGL_LIBRARY}>
  $<$<BOOL:${HOUDINI_PXR_HGIINTEROP_LIBRARY}>:${HOUDINI_PXR_HGIINTEROP_LIBRARY}>
  $<$<BOOL:${HDCYCLES_EPOXY_LIBRARY}>:${HDCYCLES_EPOXY_LIBRARY}>
  $<$<PLATFORM_ID:Windows>:opengl32>
  Houdini::Dep::pxr_hd
  Houdini::Dep::pxr_hdsi
  Houdini::Dep::pxr_hf
  Houdini::Dep::pxr_arch
  Houdini::Dep::pxr_plug
  Houdini::Dep::pxr_pxOsd
  Houdini::Dep::pxr_cameraUtil
  Houdini::Dep::pxr_ar
  Houdini::Dep::pxr_js
  Houdini::Dep::pxr_tf
  Houdini::Dep::pxr_vt
  Houdini::Dep::pxr_gf
  Houdini::Dep::pxr_sdf
  Houdini::Dep::pxr_usd
  Houdini::Dep::pxr_usdGeom
  Houdini::Dep::pxr_usdLux
  Houdini::Dep::pxr_usdShade
  Houdini::Dep::pxr_usdVol
  Houdini::Dep::pxr_usdMtlx
  Houdini::Dep::pxr_python
  ${HOUDINI_CYCLES_PYTHON_TARGET}
  ${HOUDINI_CYCLES_TBB_TARGET}
  ${HDCYCLES_USD_AR_LINK_LIBRARIES}
  ${HDCYCLES_HOUDINI_FS_LINK_LIBRARIES}
  ${HDCYCLES_HOUDINI_UT_LINK_LIBRARIES}
  ${HDCYCLES_HOUDINI_IMG_LINK_LIBRARIES}
  bf::dependencies::openimageio
  PRIVATE
  ${LIB}
)

if(HOUDINI_CYCLES_BUILD_HYDRA)
  set(SRC_HD_CYCLES_PLUGIN
    plugin.h
    plugin.cpp
    scene_index_filters.cpp
  )
  set(HdCyclesPluginName hdCycles)
  add_library(${HdCyclesPluginName} SHARED ${SRC_HD_CYCLES_PLUGIN})

  set_target_properties(${HdCyclesPluginName}
    PROPERTIES PREFIX ""
  )

  target_compile_definitions(${HdCyclesPluginName}
    PRIVATE
    MFB_PACKAGE_NAME=${HdCyclesPluginName}
    MFB_ALT_PACKAGE_NAME=${HdCyclesPluginName}
    GLOG_NO_ABBREVIATED_SEVERITIES=1
    OSL_DEBUG=$<CONFIG:DEBUG>
    TBB_USE_DEBUG=$<CONFIG:DEBUG>
    $<$<CXX_COMPILER_ID:MSVC>:NOMINMAX=1>
  )

  target_compile_options(${HdCyclesPluginName}
    PRIVATE
    ${BOOST_DEFINITIONS}
  )

  target_link_libraries(${HdCyclesPluginName}
    cycles_hydra
  )

  if(APPLE)
    set_property(
      TARGET
      ${HdCyclesPluginName}
      APPEND_STRING PROPERTY LINK_FLAGS
      " -Wl,-exported_symbols_list,'${CMAKE_CURRENT_SOURCE_DIR}/resources/apple_symbols.map'"
    )
  elseif(UNIX)
    set_property(
      TARGET
      ${HdCyclesPluginName}
      APPEND_STRING PROPERTY LINK_FLAGS
      " -Wl,--version-script='${CMAKE_CURRENT_SOURCE_DIR}/resources/linux_symbols.map'"
    )
  endif()


  if(NOT CYCLES_INSTALL_PATH)
    set(CYCLES_INSTALL_PATH "${CMAKE_INSTALL_PREFIX}")
  endif()
  if(WITH_CYCLES_BLENDER)
    # Install inside add-on
    set(CYCLES_HYDRA_INSTALL_PATH ${CYCLES_INSTALL_PATH}/hydra)
  else()
    # Install next to cycles executable
    set(CYCLES_HYDRA_INSTALL_PATH ${CMAKE_INSTALL_PREFIX}/hydra)
  endif()

  # Put the root `plugInfo.json` one level up.
  delayed_install("${CMAKE_CURRENT_SOURCE_DIR}" "plugInfo.json" ${CYCLES_HYDRA_INSTALL_PATH})
  delayed_install("" $<TARGET_FILE:${HdCyclesPluginName}> ${CYCLES_HYDRA_INSTALL_PATH})

  set_target_properties(${HdCyclesPluginName}
    PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY ${CMAKE_CURRENT_BINARY_DIR}
    LIBRARY_OUTPUT_DIRECTORY ${CMAKE_CURRENT_BINARY_DIR})

  set(PLUG_INFO_ROOT "..")

  if(WITH_CYCLES_BLENDER)
    # Full path not yet known at this point and RELATIVE_PATH requires
    # absolute path as input. So just set manually.
    set(PLUG_INFO_LIBRARY_PATH "../${HdCyclesPluginName}${CMAKE_SHARED_LIBRARY_SUFFIX}")
    set(PLUG_INFO_RESOURCE_PATH "../..")
  else()
    file(RELATIVE_PATH
      PLUG_INFO_LIBRARY_PATH
      "${CYCLES_HYDRA_INSTALL_PATH}/${HdCyclesPluginName}"
      "${CYCLES_HYDRA_INSTALL_PATH}/${HdCyclesPluginName}${CMAKE_SHARED_LIBRARY_SUFFIX}")
    file(RELATIVE_PATH PLUG_INFO_RESOURCE_PATH
      "${CYCLES_HYDRA_INSTALL_PATH}/${HdCyclesPluginName}"
      "${CYCLES_INSTALL_PATH}")
  endif()

  configure_file(resources/plugInfo.json
    ${CMAKE_CURRENT_BINARY_DIR}/resources/plugInfo.json
    @ONLY
  )

  set(HdCyclesDiscoveryPluginName hdCyclesDiscovery)
  add_library(${HdCyclesDiscoveryPluginName} SHARED displacement_discovery.cpp)

  set_target_properties(${HdCyclesDiscoveryPluginName}
    PROPERTIES PREFIX ""
  )

  target_compile_definitions(${HdCyclesDiscoveryPluginName}
    PRIVATE
    MFB_PACKAGE_NAME=${HdCyclesDiscoveryPluginName}
    MFB_ALT_PACKAGE_NAME=${HdCyclesDiscoveryPluginName}
    $<$<CXX_COMPILER_ID:MSVC>:NOMINMAX=1>
  )

  target_include_directories(${HdCyclesDiscoveryPluginName}
    SYSTEM PRIVATE
    ${USD_INCLUDE_DIR}
    ${USD_INCLUDE_DIRS}
  )

  target_compile_options(${HdCyclesDiscoveryPluginName}
    PRIVATE
    ${BOOST_DEFINITIONS}
  )

  target_link_libraries(${HdCyclesDiscoveryPluginName}
    PRIVATE
    Houdini
    Houdini::Dep::pxr_arch
    Houdini::Dep::pxr_gf
    Houdini::Dep::pxr_js
    $<$<TARGET_EXISTS:Houdini::Dep::pxr_ndr>:Houdini::Dep::pxr_ndr>
    Houdini::Dep::pxr_plug
    Houdini::Dep::pxr_sdr
    Houdini::Dep::pxr_tf
    Houdini::Dep::pxr_vt
    Houdini::Dep::pxr_python
    ${HOUDINI_CYCLES_PYTHON_TARGET}
  )

  set_target_properties(${HdCyclesDiscoveryPluginName}
    PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY ${CMAKE_CURRENT_BINARY_DIR}
    LIBRARY_OUTPUT_DIRECTORY ${CMAKE_CURRENT_BINARY_DIR})

  set(PLUG_INFO_DISCOVERY_ROOT "..")
  set(PLUG_INFO_DISCOVERY_LIBRARY_PATH "../${HdCyclesDiscoveryPluginName}${CMAKE_SHARED_LIBRARY_SUFFIX}")
  set(PLUG_INFO_DISCOVERY_RESOURCE_PATH "resources")

  configure_file(resources/discoveryPlugInfo.json
    ${CMAKE_CURRENT_BINARY_DIR}/discovery_resources/plugInfo.json
    @ONLY
  )
  file(MAKE_DIRECTORY ${CMAKE_CURRENT_BINARY_DIR}/discovery_resources/shaders)
  configure_file(resources/shaders/shaderDefs.usda
    ${CMAKE_CURRENT_BINARY_DIR}/discovery_resources/shaders/shaderDefs.usda
    COPYONLY
  )
  configure_file(resources/cycles_node_catalog.json
    ${CMAKE_CURRENT_BINARY_DIR}/discovery_resources/cycles_node_catalog.json
    COPYONLY
  )
  configure_file(resources/cycles_node_ui_annotations.json
    ${CMAKE_CURRENT_BINARY_DIR}/discovery_resources/cycles_node_ui_annotations.json
    COPYONLY
  )

  delayed_install("${CMAKE_CURRENT_BINARY_DIR}/resources" "plugInfo.json" "${CYCLES_HYDRA_INSTALL_PATH}/${HdCyclesPluginName}/resources")
  delayed_install("" $<TARGET_FILE:${HdCyclesDiscoveryPluginName}> ${CYCLES_HYDRA_INSTALL_PATH})
  delayed_install("${CMAKE_CURRENT_BINARY_DIR}/discovery_resources" "plugInfo.json" "${CYCLES_HYDRA_INSTALL_PATH}/${HdCyclesDiscoveryPluginName}/resources")
  delayed_install("${CMAKE_CURRENT_BINARY_DIR}/discovery_resources/shaders" "shaderDefs.usda" "${CYCLES_HYDRA_INSTALL_PATH}/${HdCyclesDiscoveryPluginName}/resources/shaders")
  delayed_install("${CMAKE_CURRENT_BINARY_DIR}/discovery_resources" "cycles_node_catalog.json" "${CYCLES_HYDRA_INSTALL_PATH}/${HdCyclesDiscoveryPluginName}/resources")
  delayed_install("${CMAKE_CURRENT_BINARY_DIR}/discovery_resources" "cycles_node_ui_annotations.json" "${CYCLES_HYDRA_INSTALL_PATH}/${HdCyclesDiscoveryPluginName}/resources")
endif()
