# SPDX-License-Identifier: Apache-2.0
cmake_minimum_required(VERSION 3.25)
project(HoudiniCyclesDlssProbe LANGUAGES CXX)
if(NOT WIN32)
  message(FATAL_ERROR "This probe currently validates the supported Windows CUDA provider")
endif()
set(CYCLES_DLSS_ROOT_DIR "" CACHE PATH "Pinned official NVIDIA DLSS header provider")
find_path(DLSS_INCLUDE_DIR nvsdk_ngx_standalone_cuda.h
  HINTS "${CYCLES_DLSS_ROOT_DIR}/include" NO_DEFAULT_PATH REQUIRED)
find_package(CUDAToolkit REQUIRED)
add_executable(dlss_capability_probe ../dlss_capability_probe.cpp)
target_include_directories(dlss_capability_probe PRIVATE "${DLSS_INCLUDE_DIR}")
target_compile_features(dlss_capability_probe PRIVATE cxx_std_20)
if(MSVC)
  target_compile_options(dlss_capability_probe PRIVATE /Zc:preprocessor)
endif()
target_link_libraries(dlss_capability_probe PRIVATE CUDA::cuda_driver advapi32)
# Explicit operator-owned GPU execution only; no automatic CTest registration.
