# SPDX-License-Identifier: Apache-2.0
# Explicit opt-in: these tests execute CUDA work and belong to the GPU owner.
function(houdini_cycles_add_ptex_cuda_tests)
  if(NOT TARGET ptex_image_loader_tests)
    message(FATAL_ERROR "Native Ptex CUDA checks require the native CPU Ptex fixture writer")
  endif()
  find_package(CUDAToolkit REQUIRED)
  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  if(NOT CUDAToolkit_NVCC_EXECUTABLE)
    message(FATAL_ERROR "Native Ptex CUDA checks require nvcc")
  endif()
  set(_ptex_archs ${CYCLES_CUDA_BINARIES_ARCH})
  if(_ptex_archs)
    list(GET _ptex_archs 0 _ptex_default_arch)
  else()
    set(_ptex_default_arch sm_86)
  endif()
  set(HOUDINI_CYCLES_GPU_TEST_CUDA_ARCH "${_ptex_default_arch}" CACHE STRING
    "CUDA architecture for native GPU tests; choose one supported by the authorized test device")
  if(NOT HOUDINI_CYCLES_GPU_TEST_CUDA_ARCH MATCHES "^sm_[0-9]+[a-z]?$")
    message(FATAL_ERROR "HOUDINI_CYCLES_GPU_TEST_CUDA_ARCH must be one sm_XX architecture")
  endif()
  set(_ptex_cuda_executable "${CMAKE_CURRENT_BINARY_DIR}/native_gpu/ptex_cuda_filter_tests${CMAKE_EXECUTABLE_SUFFIX}")
  add_custom_command(OUTPUT "${_ptex_cuda_executable}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${CMAKE_CURRENT_BINARY_DIR}/native_gpu"
    COMMAND "${CUDAToolkit_NVCC_EXECUTABLE}" --std=c++20 -O2
      "-arch=${HOUDINI_CYCLES_GPU_TEST_CUDA_ARCH}" --compiler-bindir "${CMAKE_CXX_COMPILER}"
      "-I${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src"
      "${PROJECT_SOURCE_DIR}/tests/cpp/ptex_cuda_filter_tests.cu" -o "${_ptex_cuda_executable}"
    DEPENDS "${PROJECT_SOURCE_DIR}/tests/cpp/ptex_cuda_filter_tests.cu"
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src/util/ptex_filter.h"
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src/util/ptex_filter_types.h"
    VERBATIM COMMENT "Compiling native CUDA Ptex reference checks")
  add_custom_target(ptex_cuda_filter_tests ALL DEPENDS "${_ptex_cuda_executable}")
  add_test(NAME ptex_cuda_filter_tests COMMAND "${_ptex_cuda_executable}" "${CMAKE_CURRENT_BINARY_DIR}/ptex_images")
  set(_ptex_gpu_tests ptex_cuda_filter_tests)
  foreach(_ablation footprint topology triangle)
    set(_test ptex_cuda_ablate_${_ablation})
    add_test(NAME ${_test} COMMAND "${Python3_EXECUTABLE}"
      "${PROJECT_SOURCE_DIR}/tests/harness/expect_native_ptex_ablation.py"
      "${_ptex_cuda_executable}" "${CMAKE_CURRENT_BINARY_DIR}/ptex_images" "${_ablation}")
    set_tests_properties(${_test} PROPERTIES FIXTURES_REQUIRED "native_ptex_files;native_ptex_cuda_baseline")
    list(APPEND _ptex_gpu_tests ${_test})
  endforeach()
  set_tests_properties(ptex_image_loader_tests PROPERTIES FIXTURES_SETUP native_ptex_files)
  set_tests_properties(ptex_cuda_filter_tests PROPERTIES FIXTURES_REQUIRED native_ptex_files
    FIXTURES_SETUP native_ptex_cuda_baseline)
  set_tests_properties(${_ptex_gpu_tests} PROPERTIES RUN_SERIAL TRUE LABELS "native;gpu;ptex")
  if(WIN32)
    set_tests_properties(${_ptex_gpu_tests} PROPERTIES ENVIRONMENT_MODIFICATION
      "PATH=path_list_prepend:${CUDAToolkit_BIN_DIR}")
  endif()
endfunction()
