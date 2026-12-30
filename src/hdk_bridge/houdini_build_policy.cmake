# SPDX-FileCopyrightText: 2011-2026 Blender Foundation
#
# SPDX-License-Identifier: Apache-2.0

function(cycles_houdini_validate_build_policy)
  if(NOT DEFINED Houdini_VERSION OR Houdini_VERSION STREQUAL "")
    message(FATAL_ERROR "Direct Houdini build policy requires Houdini_VERSION")
  endif()
  if(Houdini_VERSION VERSION_GREATER_EQUAL "21" AND WITH_CYCLES_EMBREE AND NOT HOUDINI_CYCLES_STATIC_EMBREE_NO_SYCL)
    message(FATAL_ERROR
      "Houdini 21 direct builds require WITH_CYCLES_EMBREE=OFF because the "
      "qualified Embree 4.4/SYCL8 dependency family crashes during process "
      "shutdown. The qualified direct single-GPU path uses BVH2. Do not "
      "re-enable Embree without a separately qualified non-SYCL dependency.")
  endif()
  if(Houdini_VERSION VERSION_GREATER_EQUAL "21" AND WITH_CYCLES_OPENIMAGEDENOISE AND NOT HOUDINI_CYCLES_ALLOW_OIDN_ABI)
    message(FATAL_ERROR
      "Houdini 21 direct builds require WITH_CYCLES_OPENIMAGEDENOISE=OFF because Houdini's "
      "ONNX Runtime ABI conflicts with this Cycles OIDN dependency. OptiX denoising remains available.")
  endif()
endfunction()
