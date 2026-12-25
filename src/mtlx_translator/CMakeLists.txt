# SPDX-License-Identifier: Apache-2.0

add_library(mtlx_translator STATIC
  src/mtlx_cycles_compiler.cpp
)

target_include_directories(mtlx_translator
  PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/include"
)

target_compile_features(mtlx_translator PUBLIC cxx_std_17)
target_link_libraries(mtlx_translator PUBLIC cycles_bridge)
