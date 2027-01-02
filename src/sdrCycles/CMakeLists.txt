# SPDX-License-Identifier: Apache-2.0

add_library(sdrCycles SHARED
  src/sdr_cycles_plugin.cpp
)

set_target_properties(sdrCycles PROPERTIES PREFIX "")

target_include_directories(sdrCycles
  PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/include"
  PRIVATE
    "${PROJECT_SOURCE_DIR}/src/hdCycles"
    "${HOUDINI_USD_INCLUDE_DIR}"
)

target_compile_definitions(sdrCycles
  PRIVATE
    MFB_PACKAGE_NAME=sdrCycles
    MFB_ALT_PACKAGE_NAME=sdrCycles
    $<$<CXX_COMPILER_ID:MSVC>:NOMINMAX=1>
)

target_link_libraries(sdrCycles
  PRIVATE
    cycles_bridge
    Houdini
    Houdini::Dep::pxr_arch
    Houdini::Dep::pxr_sdr
    $<$<TARGET_EXISTS:Houdini::Dep::pxr_ndr>:Houdini::Dep::pxr_ndr>
    Houdini::Dep::pxr_tf
    Houdini::Dep::pxr_vt
    Houdini::Dep::pxr_gf
    Houdini::Dep::pxr_python
    ${HOUDINI_CYCLES_PYTHON_TARGET}
)
