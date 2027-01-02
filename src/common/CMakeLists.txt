# SPDX-License-Identifier: Apache-2.0
add_library(cycles_common STATIC
  src/osl_cache.cpp
  src/tx_cache.cpp
  src/render_checkpoint.cpp
  src/gpu_memory.cpp
)

target_include_directories(cycles_common
  PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/include"
)

target_compile_features(cycles_common PUBLIC cxx_std_17)
set_target_properties(cycles_common PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_link_libraries(cycles_common PRIVATE $<$<PLATFORM_ID:Windows>:pdh>)
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
  find_path(HOUDINI_CYCLES_NVML_INCLUDE_DIR nvml.h
    HINTS "${CUDA_TOOLKIT_ROOT_DIR}/include" ${CUDA_INCLUDE_DIRS} "/usr/local/cuda/include")
  if(HOUDINI_CYCLES_NVML_INCLUDE_DIR)
    target_include_directories(cycles_common PRIVATE "${HOUDINI_CYCLES_NVML_INCLUDE_DIR}")
    target_compile_definitions(cycles_common PRIVATE HDCYCLES_WITH_NVML)
    target_link_libraries(cycles_common PRIVATE ${CMAKE_DL_LIBS})
  endif()
endif()
