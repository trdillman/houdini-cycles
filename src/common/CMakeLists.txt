# SPDX-License-Identifier: Apache-2.0
add_library(cycles_common STATIC
  src/osl_cache.cpp
  src/tx_cache.cpp
  src/render_checkpoint.cpp
)

target_include_directories(cycles_common
  PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/include"
)

target_compile_features(cycles_common PUBLIC cxx_std_17)
set_target_properties(cycles_common PROPERTIES POSITION_INDEPENDENT_CODE ON)
