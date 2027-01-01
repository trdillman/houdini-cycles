# SPDX-License-Identifier: Apache-2.0
# Non-pinned native presets use the same explicit isolated dependency provider
# as Windows. Let upstream Find modules validate each selected feature's ABI.
if(HOUDINI_CYCLES_SHADER_DEPS_DIR)
  set(IMATH_ROOT_DIR "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/imath")
  set(OPENEXR_ROOT_DIR "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/openexr")
  set(OPENIMAGEIO_ROOT_DIR "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/OpenImageIO")
  set(OSL_ROOT_DIR "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/osl")
  foreach(pair "Imath|imath" "OpenEXR|openexr" "OpenImageIO|OpenImageIO" "OSL|osl")
    string(REPLACE "|" ";" fields "${pair}")
    list(GET fields 0 package)
    list(GET fields 1 directory)
    list(APPEND CMAKE_PREFIX_PATH "${HOUDINI_CYCLES_SHADER_DEPS_DIR}/${directory}")
  endforeach()
endif()
if(HOUDINI_CYCLES_FMT_ROOT)
  list(APPEND CMAKE_PREFIX_PATH "${HOUDINI_CYCLES_FMT_ROOT}")
endif()
set(USD_ROOT_DIR "${HOUDINI_ROOT}/toolkit")
# OSL compilation stays out of process on every platform.
set(HOUDINI_CYCLES_EXTERNAL_OSLC TRUE)
set(HOUDINI_CYCLES_OSLC_RUNTIME_DIRS
  "${OSL_ROOT_DIR}/bin" "${OSL_ROOT_DIR}/lib"
  "${OPENIMAGEIO_ROOT_DIR}/bin" "${OPENIMAGEIO_ROOT_DIR}/lib"
  "${OPENEXR_ROOT_DIR}/bin" "${OPENEXR_ROOT_DIR}/lib"
  "${IMATH_ROOT_DIR}/bin" "${IMATH_ROOT_DIR}/lib"
  "${HOUDINI_ROOT}/bin" "${HOUDINI_DSOLIB_DIR}")
