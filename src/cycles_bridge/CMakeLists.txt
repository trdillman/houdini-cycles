# SPDX-License-Identifier: Apache-2.0

add_library(cycles_bridge STATIC
  src/aov_cryptomatte_registry.cpp
  src/device_session_manager.cpp
  src/shader_graph_builder.cpp
  src/tx_cache_manager.cpp
  src/volume_bridge.cpp
)

target_include_directories(cycles_bridge
  PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/include"
)

target_compile_features(cycles_bridge PUBLIC cxx_std_17)

if(TARGET cycles_scene)
  target_compile_definitions(cycles_bridge
    PUBLIC
      HOUDINI_CYCLES_WITH_CYCLES=1
      "CCL_NAMESPACE_BEGIN=namespace ccl {"
      "CCL_NAMESPACE_END=}"
      $<$<BOOL:${WITH_CYCLES_OPENVDB}>:WITH_OPENVDB>
      $<$<BOOL:${WITH_CYCLES_NANOVDB}>:WITH_NANOVDB>
      $<$<BOOL:${WITH_CYCLES_OPENCOLORIO}>:WITH_OCIO>
      $<$<BOOL:${WITH_CYCLES_DEVICE_CUDA}>:WITH_CUDA>
      $<$<BOOL:${WITH_CYCLES_DEVICE_OPTIX}>:WITH_OPTIX>
      $<$<BOOL:${WITH_CYCLES_USD}>:WITH_USD>
  )
  target_include_directories(cycles_bridge
    PUBLIC
      "${PROJECT_SOURCE_DIR}/third_party/cycles/src"
      "${PROJECT_SOURCE_DIR}/third_party/cycles/third_party/atomic"
  )
  target_link_libraries(cycles_bridge PUBLIC cycles_scene cycles_session cycles_device cycles_graph cycles_util)
  if(WIN32)
    target_link_libraries(cycles_bridge PUBLIC Version psapi Dbghelp Shlwapi)
  endif()
endif()

if(TARGET Houdini::Dep::openvdb_sesi)
  target_compile_definitions(cycles_bridge PUBLIC HOUDINI_CYCLES_WITH_OPENVDB=1)
  target_link_libraries(cycles_bridge PUBLIC Houdini::Dep::openvdb_sesi ${HOUDINI_CYCLES_TBB_TARGET})
endif()
