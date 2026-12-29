# SPDX-License-Identifier: Apache-2.0

if(NOT WIN32 OR NOT CMAKE_CXX_COMPILER_ARCHITECTURE_ID STREQUAL "x64" OR NOT MSVC_VERSION EQUAL 1939)
  message(FATAL_ERROR "win-h21-optix requires an x64 MSVC 14.39 developer shell (vcvars64.bat -vcvars_ver=14.39).")
endif()

function(houdini_cycles_require_file root relative_path environment_name)
  if(NOT ${root} OR NOT EXISTS "${${root}}/${relative_path}")
    message(FATAL_ERROR
      "Set ${environment_name} before configuring win-h21-optix or pass -D${root}=<path>. "
      "The directory must contain ${relative_path}. Current ${root}='${${root}}'.")
  endif()
endfunction()

houdini_cycles_require_file(HOUDINI_ROOT "toolkit/cmake/HoudiniConfig.cmake" HOUDINI_ROOT)
houdini_cycles_require_file(CUDA_TOOLKIT_ROOT_DIR "version.json" CUDA_PATH)
houdini_cycles_require_file(CUDA_TOOLKIT_ROOT_DIR "bin/nvcc.exe" CUDA_PATH)
houdini_cycles_require_file(OPTIX_ROOT_DIR "include/optix.h" OPTIX_ROOT_DIR)
houdini_cycles_require_file(CYCLES_PRECOMPILED_LIBRARIES_DIR "epoxy/include/epoxy/gl.h" CYCLES_PRECOMPILED_LIBRARIES_DIR)
houdini_cycles_require_file(HOUDINI_CYCLES_FMT_ROOT "lib/cmake/fmt/fmt-config.cmake" HOUDINI_CYCLES_FMT_ROOT)
houdini_cycles_require_file(HOUDINI_CYCLES_SHADER_DEPS_DIR "osl/bin/oslc.exe" HOUDINI_CYCLES_SHADER_DEPS_DIR)

file(READ "${CUDA_TOOLKIT_ROOT_DIR}/version.json" _cuda_version_json)
string(JSON _cuda_version GET "${_cuda_version_json}" cuda version)
if(NOT _cuda_version MATCHES "^12[.]9([.]|$)")
  message(FATAL_ERROR "win-h21-optix requires CUDA 12.9. Found CUDA ${_cuda_version}.")
endif()

file(STRINGS "${OPTIX_ROOT_DIR}/include/optix.h" _optix_version REGEX "^#define +OPTIX_VERSION +90000 *$")
if(NOT _optix_version)
  message(FATAL_ERROR "win-h21-optix requires the OptiX 9.0 SDK in OPTIX_ROOT_DIR.")
endif()

set(fmt_DIR "${HOUDINI_CYCLES_FMT_ROOT}/lib/cmake/fmt")
set(IMATH_ROOT_DIR "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/imath")
set(Imath_DIR "${IMATH_ROOT_DIR}/lib/cmake/Imath")
set(OPENEXR_ROOT_DIR "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/openexr")
set(OpenEXR_DIR "${OPENEXR_ROOT_DIR}/lib/cmake/OpenEXR")
set(OPENIMAGEIO_ROOT_DIR "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/OpenImageIO")
set(OpenImageIO_DIR "${OPENIMAGEIO_ROOT_DIR}/lib/cmake/OpenImageIO")
set(OSL_ROOT_DIR "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/osl")
set(OSL_DIR "${OSL_ROOT_DIR}/lib/cmake/OSL")
set(openjph_DIR "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/openjph/lib/cmake/openjph")

houdini_cycles_require_file(HOUDINI_CYCLES_SHADER_DEPS_DIR "imath/lib/cmake/Imath/ImathConfig.cmake" HOUDINI_CYCLES_SHADER_DEPS_DIR)
houdini_cycles_require_file(HOUDINI_CYCLES_SHADER_DEPS_DIR "openexr/lib/cmake/OpenEXR/OpenEXRConfig.cmake" HOUDINI_CYCLES_SHADER_DEPS_DIR)
houdini_cycles_require_file(HOUDINI_CYCLES_SHADER_DEPS_DIR "OpenImageIO/lib/cmake/OpenImageIO/OpenImageIOConfig.cmake" HOUDINI_CYCLES_SHADER_DEPS_DIR)
houdini_cycles_require_file(HOUDINI_CYCLES_SHADER_DEPS_DIR "osl/lib/cmake/OSL/OSLConfig.cmake" HOUDINI_CYCLES_SHADER_DEPS_DIR)
houdini_cycles_require_file(HOUDINI_CYCLES_SHADER_DEPS_DIR "openjph/lib/cmake/openjph/openjph-config.cmake" HOUDINI_CYCLES_SHADER_DEPS_DIR)

set(USD_ROOT_DIR "${HOUDINI_ROOT}/toolkit")
set(OPENIMAGEDENOISE_INCLUDE_DIR "${HOUDINI_ROOT}/toolkit/include")
set(OPENIMAGEDENOISE_OPENIMAGEDENOISE_LIBRARY "${HOUDINI_ROOT}/custom/houdini/dsolib/OpenImageDenoise.lib")
set(OPENIMAGEDENOISE_LIBRARY "${OPENIMAGEDENOISE_OPENIMAGEDENOISE_LIBRARY}")
houdini_cycles_require_file(HOUDINI_ROOT "toolkit/include/OpenImageDenoise/oidn.h" HOUDINI_ROOT)
houdini_cycles_require_file(HOUDINI_ROOT "custom/houdini/dsolib/OpenImageDenoise.lib" HOUDINI_ROOT)

# The Houdini bridges compile .osl sources in an isolated oslc child process.
set(HOUDINI_CYCLES_EXTERNAL_OSLC TRUE)
set(HOUDINI_CYCLES_OSLC_RUNTIME_DIRS
  "${OSL_ROOT_DIR}/bin"
  "${OPENIMAGEIO_ROOT_DIR}/bin"
  "${OPENEXR_ROOT_DIR}/bin"
  "${IMATH_ROOT_DIR}/bin"
  "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/openjph/bin"
  "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/aom/bin"
  "${HOUDINI_ROOT}/bin"
)
