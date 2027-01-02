# SPDX-License-Identifier: Apache-2.0
# Optional SDK-only build of the same public runtime runner, without rebuilding Cycles.
cmake_minimum_required(VERSION 3.22)
project(graph_recovery_public_runner LANGUAGES CXX)
find_package(Houdini CONFIG REQUIRED PATHS "${HOUDINI_ROOT}/toolkit/cmake" NO_DEFAULT_PATH)
add_executable(graph_error_recovery_runner ../graph_error_recovery_runner.cpp)
target_compile_features(graph_error_recovery_runner PRIVATE cxx_std_17)
find_library(_hdx NAMES libpxr_hdx pxr_hdx hdx
  PATHS "${HOUDINI_ROOT}/custom/houdini/dsolib" "${HOUDINI_ROOT}/dsolib" NO_DEFAULT_PATH REQUIRED)
target_link_libraries(graph_error_recovery_runner PRIVATE Houdini "${_hdx}"
  Houdini::Dep::pxr_hd Houdini::Dep::pxr_usdImaging Houdini::Dep::pxr_usd
  Houdini::Dep::pxr_usdGeom Houdini::Dep::pxr_usdShade Houdini::Dep::pxr_sdf Houdini::Dep::pxr_tf
  Houdini::Dep::pxr_vt Houdini::Dep::pxr_gf Houdini::Dep::pxr_plug
  Houdini::Dep::pxr_js Houdini::Dep::pxr_python)
foreach(_minor RANGE 9 15)
  if(TARGET Houdini::Dep::python3.${_minor})
    target_link_libraries(graph_error_recovery_runner PRIVATE Houdini::Dep::python3.${_minor})
  endif()
endforeach()
