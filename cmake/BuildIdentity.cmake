# SPDX-License-Identifier: Apache-2.0

function(houdini_cycles_add_build_identity)
  set(plugins hdCycles hdCyclesDiscovery sdrCycles cycles_houdini_rop)
  foreach(plugin IN LISTS plugins)
    if(NOT TARGET "${plugin}")
      return()
    endif()
  endforeach()

  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  set(provenance_script "${PROJECT_SOURCE_DIR}/tools/package/package_provenance.py")
  set(cpp_stamp "${PROJECT_BINARY_DIR}/generated/houdini_cycles_build_identity.cpp")
  set(provenance_receipt "${PROJECT_BINARY_DIR}/package_build_provenance.json")

  # Snapshot the SDK object boundary before compiling. The final recorder
  # rehashes these exact inputs; staging cannot create evidence retrospectively.
  if(WIN32)
    set(_sdk_abi_script "${PROJECT_SOURCE_DIR}/tools/package/sdk_abi_contract.py")
    set(_sdk_abi_contract "${PROJECT_BINARY_DIR}/generated/houdini_sdk_abi.json")
    set(_sdk_abi_args --hfs "${HOUDINI_ROOT}" --houdini-version "${Houdini_VERSION}"
      --materialx-core "${HDCYCLES_LIGHT_MaterialXCore_LIBRARY}"
      --materialx-format "${HDCYCLES_LIGHT_MaterialXFormat_LIBRARY}"
      --hdmtlx "${HDCYCLES_LIGHT_pxr_hdMtlx_LIBRARY}" --output "${_sdk_abi_contract}")
    if(WITH_CYCLES_PTEX)
      list(APPEND _sdk_abi_args --ptex-library "${PTEX_LIBRARY}" --ptex-include "${PTEX_INCLUDE_DIR}")
    endif()
    execute_process(COMMAND "${Python3_EXECUTABLE}" "${_sdk_abi_script}" ${_sdk_abi_args}
      RESULT_VARIABLE _sdk_abi_result OUTPUT_VARIABLE _sdk_abi_stdout ERROR_VARIABLE _sdk_abi_stderr)
    if(NOT _sdk_abi_result EQUAL 0)
      message(FATAL_ERROR "Selected Houdini SDK ABI contract failed: ${_sdk_abi_stdout}${_sdk_abi_stderr}")
    endif()
    list(APPEND artifact_args --sdk-abi-contract "${_sdk_abi_contract}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${_sdk_abi_script}")
  endif()

  # The Git input check runs even when Ninja would otherwise have no work.
  # The script preserves the source file timestamp when the identity is unchanged.
  add_custom_target(houdini_cycles_source_identity
    BYPRODUCTS "${cpp_stamp}"
    COMMAND "${Python3_EXECUTABLE}" "${provenance_script}" stamp
      --repo-root "${PROJECT_SOURCE_DIR}" --cpp "${cpp_stamp}"
      --engine-source-dir "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}"
    VERBATIM
  )
  # Session's checkpoint identity is also used by native executables linking
  # the static renderer. Keep its real generated definition with the owner so
  # every current and future cycles_hydra consumer gets the same source stamp.
  if(TARGET cycles_hydra)
    target_sources(cycles_hydra PRIVATE "${cpp_stamp}")
    add_dependencies(cycles_hydra houdini_cycles_source_identity)
  endif()
  foreach(plugin IN LISTS plugins)
    target_sources("${plugin}" PRIVATE "${cpp_stamp}")
    add_dependencies("${plugin}" houdini_cycles_source_identity)
    list(APPEND artifact_args --plugin "${plugin}" "$<TARGET_FILE:${plugin}>")
  endforeach()

  get_target_property(hydra_build_dir hdCycles BINARY_DIR)
  list(APPEND artifact_args --discovery-dir "${hydra_build_dir}/discovery_resources")
  set(artifact_targets ${plugins})
  if(WITH_CYCLES_PATH_GUIDING AND openpgl_DIR)
    get_filename_component(_pgl_prefix "${openpgl_DIR}/../../.." ABSOLUTE)
    if(EXISTS "${_pgl_prefix}/openpgl_build_provenance.json")
      list(APPEND artifact_args --dependency-receipt "${_pgl_prefix}/openpgl_build_provenance.json")
    endif()
  endif()
  if(TARGET cycles_kernel_cuda)
    list(APPEND artifact_targets cycles_kernel_cuda)
    foreach(arch IN LISTS CYCLES_CUDA_BINARIES_ARCH)
      list(APPEND artifact_args --cuda-arch "${arch}")
    endforeach()
  endif()
  if(TARGET cycles_kernel_optix)
    list(APPEND artifact_targets cycles_kernel_optix)
    list(APPEND artifact_args --optix)
  endif()
  if(TARGET cycles_kernel_hip)
    list(APPEND artifact_targets cycles_kernel_hip)
    foreach(arch IN LISTS CYCLES_HIP_BINARIES_ARCH)
      list(APPEND artifact_args --hip-arch "${arch}")
    endforeach()
  endif()
  if(WITH_CYCLES_DEVICE_METAL)
    list(APPEND artifact_args --runtime-kernel-source)
  endif()
  if(TARGET cycles_osl_shaders)
    list(APPEND artifact_targets cycles_osl_shaders)
    get_target_property(osl_sources cycles_osl_shaders SOURCES)
    foreach(shader IN LISTS osl_sources)
      if(shader MATCHES "\\.osl$")
        list(APPEND artifact_args --osl-shader "${shader}")
      endif()
    endforeach()
  endif()

  add_custom_target(houdini_cycles_package_provenance ALL
    BYPRODUCTS "${provenance_receipt}"
    COMMAND "${Python3_EXECUTABLE}" "${provenance_script}" record
      --repo-root "${PROJECT_SOURCE_DIR}" --build-dir "${PROJECT_BINARY_DIR}"
      --engine-source-dir "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}"
      --config "$<CONFIG>" --project-version "${PROJECT_VERSION}"
      --houdini-version "${Houdini_VERSION}"
      --platform "${HOUDINI_CYCLES_PACKAGE_PLATFORM}"
      --python-version "${HOUDINI_CYCLES_PYTHON_VERSION}"
      --usd-version "${HOUDINI_CYCLES_USD_VERSION}" ${artifact_args}
    DEPENDS ${artifact_targets}
    VERBATIM
  )
endfunction()
