# SPDX-License-Identifier: Apache-2.0

add_executable(cycles_bridge_tests
  cycles_bridge_tests.cpp
)
target_link_libraries(cycles_bridge_tests PRIVATE cycles_bridge)
add_test(NAME cycles_bridge_tests COMMAND cycles_bridge_tests)

add_executable(common_tx_cache_tests
  common_tx_cache_tests.cpp
)
target_link_libraries(common_tx_cache_tests PRIVATE cycles_common)
add_test(NAME common_tx_cache_tests COMMAND common_tx_cache_tests)

add_executable(osl_cache_tests osl_cache_tests.cpp)
target_link_libraries(osl_cache_tests PRIVATE cycles_common)
add_test(NAME osl_cache_tests COMMAND osl_cache_tests)

add_executable(mtlx_translator_tests
  mtlx_translator_tests.cpp
)
target_link_libraries(mtlx_translator_tests PRIVATE mtlx_translator)
add_test(NAME mtlx_translator_tests COMMAND mtlx_translator_tests)

add_executable(device_selection_tests device_selection_tests.cpp)
target_include_directories(device_selection_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
target_compile_features(device_selection_tests PRIVATE cxx_std_17)
add_test(NAME device_selection_tests COMMAND device_selection_tests)

add_executable(scene_sync_errors_tests scene_sync_errors_tests.cpp)
target_include_directories(scene_sync_errors_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
add_test(NAME scene_sync_errors_tests COMMAND scene_sync_errors_tests)

add_executable(render_checkpoint_tests render_checkpoint_tests.cpp)
target_link_libraries(render_checkpoint_tests PRIVATE cycles_common)
add_test(NAME render_checkpoint_tests COMMAND render_checkpoint_tests)

add_executable(deep_samples_tests deep_samples_tests.cpp)
target_include_directories(deep_samples_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
target_compile_features(deep_samples_tests PRIVATE cxx_std_20)
add_test(NAME deep_samples_tests COMMAND deep_samples_tests)
add_executable(lpe_output_tests lpe_output_tests.cpp)
target_include_directories(lpe_output_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
add_test(NAME lpe_output_tests COMMAND lpe_output_tests)

add_executable(aov_pass_cache_tests aov_pass_cache_tests.cpp)
target_include_directories(aov_pass_cache_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
add_test(NAME aov_pass_cache_tests COMMAND aov_pass_cache_tests)

if(TARGET Houdini::Dep::pxr_hd AND TARGET Houdini::Dep::pxr_js)
  add_executable(aov_denoise_tests aov_denoise_tests.cpp)
  target_include_directories(aov_denoise_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
  target_link_libraries(aov_denoise_tests PRIVATE Houdini Houdini::Dep::pxr_hd Houdini::Dep::pxr_js
                                               Houdini::Dep::pxr_tf Houdini::Dep::pxr_vt
                                               Houdini::Dep::pxr_sdf Houdini::Dep::pxr_python
                                               ${HOUDINI_CYCLES_PYTHON_TARGET})
  add_test(NAME aov_denoise_tests COMMAND aov_denoise_tests)
endif()

if(TARGET cycles_hydra)
  find_library(HDCYCLES_TEST_MATERIALX_CORE NAMES MaterialXCore libMaterialXCore
    PATHS "${HOUDINI_ROOT}/custom/houdini/dsolib" "${HOUDINI_ROOT}/dsolib"
      "${HOUDINI_ROOT}/lib" "${HOUDINI_ROOT}/Frameworks/Houdini.framework/Libraries"
    NO_DEFAULT_PATH REQUIRED)
  add_executable(materialx_network_validation_tests materialx_network_validation_tests.cpp)
  target_include_directories(materialx_network_validation_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
  target_compile_features(materialx_network_validation_tests PRIVATE cxx_std_20)
  target_link_libraries(materialx_network_validation_tests PRIVATE Houdini
    Houdini::Dep::pxr_hd Houdini::Dep::pxr_sdf Houdini::Dep::pxr_tf Houdini::Dep::pxr_vt
    Houdini::Dep::pxr_python ${HOUDINI_CYCLES_PYTHON_TARGET} "${HDCYCLES_TEST_MATERIALX_CORE}")
  add_test(NAME materialx_network_validation_tests COMMAND materialx_network_validation_tests)
  if(WIN32)
    set_tests_properties(materialx_network_validation_tests PROPERTIES
      ENVIRONMENT_MODIFICATION "PATH=path_list_prepend:${HOUDINI_ROOT}/bin")
  endif()
endif()

if(TARGET cycles_scene AND WITH_CYCLES_OSL)
  add_executable(lpe_engine_contract_tests lpe_engine_contract_tests.cpp)
  target_include_directories(lpe_engine_contract_tests PRIVATE "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src")
  target_compile_features(lpe_engine_contract_tests PRIVATE cxx_std_20)
  target_compile_definitions(lpe_engine_contract_tests PRIVATE "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
  target_link_libraries(lpe_engine_contract_tests PRIVATE cycles_scene)
  add_test(NAME lpe_engine_contract_tests COMMAND lpe_engine_contract_tests)
endif()
add_executable(gpu_memory_tests gpu_memory_tests.cpp)
target_link_libraries(gpu_memory_tests PRIVATE cycles_common)
add_test(NAME gpu_memory_tests COMMAND gpu_memory_tests)

add_executable(viewport_hud_tests viewport_hud_tests.cpp "${PROJECT_SOURCE_DIR}/src/hdCycles/viewport_hud.cpp")
target_include_directories(viewport_hud_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
add_test(NAME viewport_hud_tests COMMAND viewport_hud_tests)

add_executable(viewport_resolution_tests viewport_resolution_tests.cpp)
target_include_directories(viewport_resolution_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
add_test(NAME viewport_resolution_tests COMMAND viewport_resolution_tests)

add_executable(viewport_aov_presentation_tests viewport_aov_presentation_tests.cpp)
target_include_directories(viewport_aov_presentation_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
add_test(NAME viewport_aov_presentation_tests COMMAND viewport_aov_presentation_tests)

add_executable(viewport_wireframe_tests viewport_wireframe_tests.cpp)
target_include_directories(viewport_wireframe_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
add_test(NAME viewport_wireframe_tests COMMAND viewport_wireframe_tests)
add_executable(uint_socket_tests uint_socket_tests.cpp)
target_include_directories(uint_socket_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
target_compile_features(uint_socket_tests PRIVATE cxx_std_20)
add_test(NAME uint_socket_tests COMMAND uint_socket_tests)
include(NativeQualificationRegistry)

# SDK/engine tests use real files and native libraries. They are absent from the
# host-only preset and remain ordinary failing CTests when enabled.
if(HOUDINI_CYCLES_BUILD_CYCLES_ENGINE AND HOUDINI_CYCLES_HAS_HDK)
  add_executable(subd_face_value_tests subd_face_value_tests.cpp)
  target_include_directories(subd_face_value_tests PRIVATE "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src")
  target_compile_definitions(subd_face_value_tests PRIVATE
    "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
  target_compile_features(subd_face_value_tests PRIVATE cxx_std_20)
  add_test(NAME subd_face_value_tests COMMAND subd_face_value_tests)
  set(_native_image_libraries cycles_scene cycles_util cycles_bridge)
  cycles_external_libraries_append(_native_image_libraries)
  add_executable(dlss_selection_tests dlss_selection_tests.cpp)
  target_include_directories(dlss_selection_tests PRIVATE "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src")
  target_compile_features(dlss_selection_tests PRIVATE cxx_std_20)
  target_compile_definitions(dlss_selection_tests PRIVATE
    "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
  target_link_libraries(dlss_selection_tests PRIVATE cycles_integrator ${_native_image_libraries})
  add_test(NAME dlss_selection_tests COMMAND dlss_selection_tests)
  set_tests_properties(dlss_selection_tests PROPERTIES LABELS "native;cpu")
  if(WIN32)
    set_tests_properties(dlss_selection_tests PROPERTIES ENVIRONMENT_MODIFICATION
      "PATH=path_list_prepend:${HOUDINI_ROOT}/bin;PATH=path_list_prepend:${HOUDINI_CYCLES_RUNTIME_BIN_DIR}")
  endif()
  if(WITH_DLSS AND WIN32)
    add_executable(dlss_capability_probe "${PROJECT_SOURCE_DIR}/tools/dlss_capability_probe.cpp")
    target_include_directories(dlss_capability_probe PRIVATE "${DLSS_INCLUDE_DIR}" "${CUDA_TOOLKIT_INCLUDE}")
    target_compile_features(dlss_capability_probe PRIVATE cxx_std_20)
    target_compile_options(dlss_capability_probe PRIVATE /Zc:preprocessor)
    target_link_libraries(dlss_capability_probe PRIVATE "${CUDA_CUDA_LIBRARY}" advapi32)
    # This performs real GPU/NGX discovery and is deliberately not an automatic CTest.
  endif()

  add_executable(checkpoint_film_layout_tests checkpoint_film_layout_tests.cpp)
  target_include_directories(checkpoint_film_layout_tests PRIVATE
    "${PROJECT_SOURCE_DIR}/src/hdCycles" "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src")
  target_compile_features(checkpoint_film_layout_tests PRIVATE cxx_std_20)
  target_compile_definitions(checkpoint_film_layout_tests PRIVATE
    "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
  target_link_libraries(checkpoint_film_layout_tests PRIVATE cycles_session cycles_common ${_native_image_libraries})
  add_test(NAME checkpoint_film_layout_tests COMMAND checkpoint_film_layout_tests
    "${CMAKE_CURRENT_BINARY_DIR}/checkpoint_native_names.bin")

  if(TARGET cycles_hydra)
    add_executable(dielectric_setting_tests dielectric_setting_tests.cpp)
    target_include_directories(dielectric_setting_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(dielectric_setting_tests PRIVATE Houdini
      Houdini::Dep::pxr_usd Houdini::Dep::pxr_vt Houdini::Dep::pxr_sdf
      Houdini::Dep::pxr_tf Houdini::Dep::pxr_gf Houdini::Dep::pxr_arch
      Houdini::Dep::pxr_python ${HOUDINI_CYCLES_PYTHON_TARGET})
    add_test(NAME dielectric_setting_tests COMMAND dielectric_setting_tests)
    add_executable(deep_products_tests deep_products_tests.cpp
      "${PROJECT_SOURCE_DIR}/src/hdCycles/deep_products.cpp")
    target_include_directories(deep_products_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(deep_products_tests PRIVATE Houdini
      Houdini::Dep::pxr_hd Houdini::Dep::pxr_cameraUtil Houdini::Dep::pxr_gf
      Houdini::Dep::pxr_tf Houdini::Dep::pxr_vt Houdini::Dep::pxr_sdf
      Houdini::Dep::pxr_arch Houdini::Dep::pxr_work Houdini::Dep::pxr_trace
      Houdini::Dep::pxr_hf Houdini::Dep::pxr_python ${HOUDINI_CYCLES_PYTHON_TARGET}
      $<$<BOOL:${HOUDINI_PXR_HGI_LIBRARY}>:${HOUDINI_PXR_HGI_LIBRARY}>)
    add_test(NAME deep_products_tests COMMAND deep_products_tests)

    add_executable(constant_primvar_tests constant_primvar_tests.cpp
      "${PROJECT_SOURCE_DIR}/src/hdCycles/attribute.cpp")
    target_include_directories(constant_primvar_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles"
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src" "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/third_party/atomic")
    target_compile_definitions(constant_primvar_tests PRIVATE
      "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
    target_link_libraries(constant_primvar_tests PRIVATE ${_native_image_libraries} Houdini
      Houdini::Dep::pxr_hd Houdini::Dep::pxr_vt Houdini::Dep::pxr_gf
      Houdini::Dep::pxr_tf Houdini::Dep::pxr_sdf Houdini::Dep::pxr_arch
      Houdini::Dep::pxr_python ${HOUDINI_CYCLES_PYTHON_TARGET})
    add_test(NAME constant_primvar_tests COMMAND constant_primvar_tests)
    add_executable(mesh_face_values_tests mesh_face_values_tests.cpp
      "${PROJECT_SOURCE_DIR}/src/hdCycles/attribute.cpp" "${PROJECT_SOURCE_DIR}/src/hdCycles/mesh_face_values.cpp")
    target_include_directories(mesh_face_values_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles"
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src" "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/third_party/atomic")
    target_compile_definitions(mesh_face_values_tests PRIVATE
      "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
    target_link_libraries(mesh_face_values_tests PRIVATE ${_native_image_libraries} Houdini
      Houdini::Dep::pxr_hd Houdini::Dep::pxr_pxOsd Houdini::Dep::pxr_vt Houdini::Dep::pxr_gf
      Houdini::Dep::pxr_tf Houdini::Dep::pxr_sdf Houdini::Dep::pxr_arch
      Houdini::Dep::pxr_python ${HOUDINI_CYCLES_PYTHON_TARGET})
    add_test(NAME mesh_face_values_tests COMMAND mesh_face_values_tests)

    if(WITH_CYCLES_OPENSUBDIV)
      add_executable(subd_mesh_domain_tests subd_mesh_domain_tests.cpp)
      target_include_directories(subd_mesh_domain_tests PRIVATE
        "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src")
      target_compile_definitions(subd_mesh_domain_tests PRIVATE WITH_OPENSUBDIV
        "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
      target_compile_features(subd_mesh_domain_tests PRIVATE cxx_std_20)
      target_link_libraries(subd_mesh_domain_tests PRIVATE cycles_hydra Houdini)
      add_test(NAME subd_mesh_domain_tests COMMAND subd_mesh_domain_tests)
      set_tests_properties(subd_mesh_domain_tests PROPERTIES LABELS "native;cpu;subdivision")
    endif()

    if(HOUDINI_CYCLES_BUILD_GPU_TESTS)
      include(NativeViewportGlTests)
      houdini_cycles_add_viewport_gl_tests()
    endif()

    add_executable(deep_writer_tests deep_writer_tests.cpp)
    target_include_directories(deep_writer_tests PRIVATE "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src")
    target_link_libraries(deep_writer_tests PRIVATE cycles_hydra)
    add_test(NAME deep_writer_tests COMMAND deep_writer_tests "${CMAKE_CURRENT_BINARY_DIR}/deep_writer")

    add_executable(deep_exr_verify ../e2e_husk/deep_exr_verify.cpp)
    target_link_libraries(deep_exr_verify PRIVATE bf::dependencies::openimageio)
    add_test(NAME deep_exr_verify COMMAND deep_exr_verify
      "${CMAKE_CURRENT_BINARY_DIR}/deep_writer/native_slots.exr"
      "${CMAKE_CURRENT_BINARY_DIR}/deep_writer/native_beauty.exr")
    set_tests_properties(deep_writer_tests PROPERTIES FIXTURES_SETUP native_deep_files)
    set_tests_properties(deep_exr_verify PROPERTIES FIXTURES_REQUIRED native_deep_files)

    add_executable(houdini_rat_image_tests houdini_rat_image_tests.cpp
      "${PROJECT_SOURCE_DIR}/src/hdCycles/houdini_image.cpp")
    target_include_directories(houdini_rat_image_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_compile_definitions(houdini_rat_image_tests PRIVATE HDCYCLES_WITH_HOUDINI_IMG_TEXTURES)
    target_link_libraries(houdini_rat_image_tests PRIVATE cycles_common Houdini)
    add_test(NAME houdini_rat_image_tests COMMAND houdini_rat_image_tests
      "${CMAKE_CURRENT_BINARY_DIR}/rat_images")
    add_executable(shader_expansion_tests shader_expansion_tests.cpp)
    target_include_directories(shader_expansion_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(shader_expansion_tests PRIVATE cycles_hydra)
    add_test(NAME shader_expansion_tests COMMAND shader_expansion_tests)
    add_executable(materialx_struct_tests materialx_struct_tests.cpp)
    target_include_directories(materialx_struct_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(materialx_struct_tests PRIVATE cycles_hydra)
    add_test(NAME materialx_struct_tests COMMAND materialx_struct_tests)
    add_executable(materialx_translation_evidence_tests materialx_translation_evidence_tests.cpp)
    target_include_directories(materialx_translation_evidence_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(materialx_translation_evidence_tests PRIVATE cycles_hydra)
    add_test(NAME materialx_translation_evidence_tests COMMAND materialx_translation_evidence_tests)
    add_executable(materialx_colorspace_tests materialx_colorspace_tests.cpp)
    target_include_directories(materialx_colorspace_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(materialx_colorspace_tests PRIVATE cycles_hydra)
    add_test(NAME materialx_colorspace_tests COMMAND materialx_colorspace_tests
      "${CMAKE_CURRENT_BINARY_DIR}/materialx_colorspace_input.ppm")
    foreach(_scope IN ITEMS a b)
      set(_collision_dir "${PROJECT_SOURCE_DIR}/tests/fixtures/materialx_collision/${_scope}")
      if(_scope STREQUAL "a")
        set(_collision_value 0.05)
      else()
        set(_collision_value 0.6)
      endif()
      add_test(NAME materialx_definition_scope_${_scope} COMMAND materialx_translation_evidence_tests
        --collision "${_collision_dir}/definition.mtlx" ${_collision_value})
      set_tests_properties(materialx_definition_scope_${_scope} PROPERTIES ENVIRONMENT
        "PXR_MTLX_STDLIB_SEARCH_PATHS=${HOUDINI_ROOT}/houdini/materialx/libraries;PXR_MTLX_PLUGIN_SEARCH_PATHS=${_collision_dir}")
      set_tests_properties(materialx_definition_scope_${_scope} PROPERTIES LABELS "native;files")
      if(WIN32)
        set_tests_properties(materialx_definition_scope_${_scope} PROPERTIES ENVIRONMENT_MODIFICATION
          "PATH=path_list_prepend:${HOUDINI_ROOT}/bin;PATH=path_list_prepend:${HOUDINI_CYCLES_RUNTIME_BIN_DIR}")
      endif()
    endforeach()
    add_test(NAME materialx_definition_scope_rejection COMMAND materialx_translation_evidence_tests
      --reject-collision "${PROJECT_SOURCE_DIR}/tests/fixtures/materialx_collision/b/definition.mtlx" 0.6)
    set_tests_properties(materialx_definition_scope_rejection PROPERTIES
      LABELS "native;files"
      ENVIRONMENT "PXR_MTLX_STDLIB_SEARCH_PATHS=${HOUDINI_ROOT}/houdini/materialx/libraries;PXR_MTLX_PLUGIN_SEARCH_PATHS=${PROJECT_SOURCE_DIR}/tests/fixtures/materialx_collision/a")
    if(WIN32)
      set_tests_properties(materialx_definition_scope_rejection PROPERTIES ENVIRONMENT_MODIFICATION
        "PATH=path_list_prepend:${HOUDINI_ROOT}/bin;PATH=path_list_prepend:${HOUDINI_CYCLES_RUNTIME_BIN_DIR}")
    endif()
    if(EXISTS "${HOUDINI_ROOT}/houdini/materialx/libraries")
      set_tests_properties(materialx_translation_evidence_tests materialx_struct_tests materialx_colorspace_tests PROPERTIES ENVIRONMENT
        "PXR_MTLX_STDLIB_SEARCH_PATHS=${HOUDINI_ROOT}/houdini/materialx/libraries;PXR_MTLX_PLUGIN_SEARCH_PATHS=${PROJECT_SOURCE_DIR}/tests/fixtures/materialx_trace")
    endif()
    add_executable(houdini_shader_builder_tests houdini_shader_builder_tests.cpp)
    target_include_directories(houdini_shader_builder_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(houdini_shader_builder_tests PRIVATE cycles_hydra)
    add_test(NAME houdini_shader_builder_tests COMMAND houdini_shader_builder_tests)
    add_executable(houdini_shader_connections_tests houdini_shader_connections_tests.cpp)
    target_include_directories(houdini_shader_connections_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(houdini_shader_connections_tests PRIVATE cycles_hydra)
    add_test(NAME houdini_shader_connections_tests COMMAND houdini_shader_connections_tests)
    if(EXISTS "${HOUDINI_ROOT}/houdini/materialx/libraries")
      set_tests_properties(houdini_shader_connections_tests PROPERTIES ENVIRONMENT
        "PXR_MTLX_STDLIB_SEARCH_PATHS=${HOUDINI_ROOT}/houdini/materialx/libraries")
    endif()

    add_executable(gsplat_peeling_policy_tests gsplat_peeling_policy_tests.cpp)
    target_include_directories(gsplat_peeling_policy_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(gsplat_peeling_policy_tests PRIVATE cycles_hydra)
    add_test(NAME gsplat_peeling_policy_tests COMMAND gsplat_peeling_policy_tests)

    add_executable(denoiser_setting_tests denoiser_setting_tests.cpp)
    target_include_directories(denoiser_setting_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(denoiser_setting_tests PRIVATE cycles_hydra)
    add_test(NAME denoiser_setting_tests COMMAND denoiser_setting_tests)

    add_executable(lightgroup_aov_tests lightgroup_aov_tests.cpp)
    target_include_directories(lightgroup_aov_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(lightgroup_aov_tests PRIVATE cycles_hydra)
    add_test(NAME lightgroup_aov_tests COMMAND lightgroup_aov_tests)
    set(_houdini_ramp_fixtures "${CMAKE_CURRENT_BINARY_DIR}/houdini_ramp_fixtures")
    add_test(NAME houdini_ramp_authoring_fixture COMMAND "${Python3_EXECUTABLE}"
      "${PROJECT_SOURCE_DIR}/tests/e2e_husk/houdini_ramp_authoring_fixture.py"
      --hython "${HOUDINI_ROOT}/bin/hython${CMAKE_EXECUTABLE_SUFFIX}"
      --python-version "${HOUDINI_CYCLES_PYTHON_VERSION}"
      --out-dir "${_houdini_ramp_fixtures}")
    set_tests_properties(houdini_ramp_authoring_fixture PROPERTIES
      FIXTURES_SETUP native_houdini_ramps LABELS "native;houdini;authoring" TIMEOUT 110)
    add_executable(houdini_ramp_parameter_tests houdini_ramp_parameter_tests.cpp)
    target_include_directories(houdini_ramp_parameter_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(houdini_ramp_parameter_tests PRIVATE cycles_hydra Houdini::Dep::pxr_usd
      Houdini::Dep::pxr_usdShade Houdini::Dep::pxr_js)
    add_test(NAME houdini_ramp_parameter_tests COMMAND houdini_ramp_parameter_tests "${_houdini_ramp_fixtures}")
    set_tests_properties(houdini_ramp_parameter_tests PROPERTIES FIXTURES_REQUIRED native_houdini_ramps)
    list(APPEND _native_image_tests houdini_ramp_parameter_tests)
    if(TARGET cycles_houdini_runtime)
      add_executable(uint_socket_native_tests uint_socket_native_tests.cpp)
      target_include_directories(uint_socket_native_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
      target_link_libraries(uint_socket_native_tests PRIVATE cycles_hydra cycles_houdini_runtime Houdini::Dep::pxr_js)
      add_test(NAME uint_socket_native_tests COMMAND uint_socket_native_tests)
      list(APPEND _native_image_tests uint_socket_native_tests)
      add_executable(material_array_native_tests material_array_native_tests.cpp)
      target_link_libraries(material_array_native_tests PRIVATE cycles_hydra cycles_houdini_runtime)
      add_test(NAME material_array_native_tests COMMAND material_array_native_tests)
      list(APPEND _native_image_tests material_array_native_tests)
      add_executable(material_transform_native_tests material_transform_native_tests.cpp)
      target_include_directories(material_transform_native_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
      target_link_libraries(material_transform_native_tests PRIVATE cycles_hydra cycles_houdini_runtime Houdini::Dep::pxr_js)
      add_test(NAME material_transform_native_tests COMMAND material_transform_native_tests)
      list(APPEND _native_image_tests material_transform_native_tests)
    endif()

    add_executable(export_cycles_node_catalog "${PROJECT_SOURCE_DIR}/tools/export_cycles_node_catalog.cpp")
    target_include_directories(export_cycles_node_catalog PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
    target_link_libraries(export_cycles_node_catalog PRIVATE cycles_hydra)
    target_compile_features(export_cycles_node_catalog PRIVATE cxx_std_20)
    file(GENERATE OUTPUT "${CMAKE_BINARY_DIR}/generated/qualification/$<CONFIG>/export_cycles_node_catalog.path"
      CONTENT "$<TARGET_FILE:export_cycles_node_catalog>\n")

    foreach(_kernel_test glint_kernel_tests openpbr_kernel_tests layered_kernel_tests dielectric_kernel_tests
        hair_kernel_tests principled_transmission_kernel_tests mx_pattern_kernel_tests)
      add_executable(${_kernel_test} ${_kernel_test}.cpp)
      target_include_directories(${_kernel_test} PRIVATE
        "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src" "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/third_party/atomic")
      target_compile_definitions(${_kernel_test} PRIVATE
        "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
      target_link_libraries(${_kernel_test} PRIVATE Houdini bf::dependencies::openimageio)
      add_test(NAME ${_kernel_test} COMMAND ${_kernel_test})
    endforeach()

    target_sources(dielectric_kernel_tests PRIVATE
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src/kernel/device/cpu/globals.cpp")
    target_link_libraries(dielectric_kernel_tests PRIVATE cycles_util)
    target_sources(hair_kernel_tests PRIVATE
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src/kernel/device/cpu/globals.cpp")
    target_link_libraries(hair_kernel_tests PRIVATE cycles_util)
    target_sources(principled_transmission_kernel_tests PRIVATE
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src/kernel/device/cpu/globals.cpp")
    # Cycles discovers non-GLOBAL imported targets in its child directory;
    # sibling test targets must use the same explicitly selected providers.
    find_path(_transmission_osl_headers OSL/oslexec.h
      PATHS "${OSL_ROOT_DIR}/include" NO_DEFAULT_PATH REQUIRED)
    find_path(_transmission_imath_headers Imath/ImathVec.h
      PATHS "${IMATH_ROOT_DIR}/include" NO_DEFAULT_PATH REQUIRED)
    target_include_directories(principled_transmission_kernel_tests SYSTEM PRIVATE
      "${_transmission_osl_headers}" "${_transmission_imath_headers}"
      "${_transmission_imath_headers}/Imath")
    target_link_libraries(principled_transmission_kernel_tests PRIVATE cycles_util)
    target_sources(mx_pattern_kernel_tests PRIVATE
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src/kernel/device/cpu/globals.cpp")
    target_include_directories(mx_pattern_kernel_tests SYSTEM PRIVATE
      "${_transmission_osl_headers}" "${_transmission_imath_headers}" "${_transmission_imath_headers}/Imath")
    target_link_libraries(mx_pattern_kernel_tests PRIVATE cycles_util)

    if(WITH_CYCLES_OSL)
      find_program(_mx_pattern_oslc NAMES oslc oslc.exe PATHS "${OSL_ROOT_DIR}/bin" NO_DEFAULT_PATH REQUIRED)
      find_library(_mx_pattern_oslexec NAMES oslexec PATHS "${OSL_ROOT_DIR}/lib" NO_DEFAULT_PATH REQUIRED)
      find_library(_mx_pattern_oiio_util NAMES OpenImageIO_Util PATHS "${OPENIMAGEIO_ROOT_DIR}/lib" NO_DEFAULT_PATH REQUIRED)
      add_executable(mx_pattern_osl_tests mx_pattern_kernel_tests.cpp
        "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src/kernel/device/cpu/globals.cpp")
      target_include_directories(mx_pattern_osl_tests PRIVATE "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src"
        "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/third_party/atomic")
      target_include_directories(mx_pattern_osl_tests SYSTEM PRIVATE
        "${_transmission_osl_headers}" "${_transmission_imath_headers}" "${_transmission_imath_headers}/Imath")
      target_compile_definitions(mx_pattern_osl_tests PRIVATE HDCYCLES_TEST_OSL_RUNTIME
        "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
      target_link_libraries(mx_pattern_osl_tests PRIVATE cycles_util Houdini bf::dependencies::openimageio
        "${_mx_pattern_oslexec}" "${_mx_pattern_oiio_util}")
      set(_mx_shader_directory "${CMAKE_CURRENT_BINARY_DIR}/mx_pattern_shaders")
      set(_mx_shader_command "${Python3_EXECUTABLE}" "${PROJECT_SOURCE_DIR}/tools/run_native_mx_pattern_contracts.py"
        --compile-only --engine-src "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src" --oslc "${_mx_pattern_oslc}"
        --out-dir "${_mx_shader_directory}" --timeout 180)
      foreach(_runtime_dir IN LISTS HOUDINI_CYCLES_OSLC_RUNTIME_DIRS)
        if(IS_DIRECTORY "${_runtime_dir}")
          list(APPEND _mx_shader_command --dependency-dir "${_runtime_dir}")
        endif()
      endforeach()
      add_test(NAME mx_pattern_shader_compile COMMAND ${_mx_shader_command})
      set_tests_properties(mx_pattern_shader_compile PROPERTIES FIXTURES_SETUP native_mx_shaders
        LABELS "native;osl;shader-fixtures" TIMEOUT 1000)
      add_test(NAME mx_pattern_osl_tests COMMAND mx_pattern_osl_tests "${_mx_shader_directory}")
      set_tests_properties(mx_pattern_osl_tests PROPERTIES FIXTURES_REQUIRED native_mx_shaders)
      list(APPEND _native_image_tests mx_pattern_osl_tests)
    endif()

    list(APPEND _native_image_tests dielectric_setting_tests deep_products_tests constant_primvar_tests mesh_face_values_tests
      deep_writer_tests deep_exr_verify houdini_rat_image_tests
      shader_expansion_tests houdini_shader_builder_tests houdini_shader_connections_tests materialx_translation_evidence_tests materialx_struct_tests materialx_colorspace_tests gsplat_peeling_policy_tests denoiser_setting_tests lightgroup_aov_tests
      glint_kernel_tests openpbr_kernel_tests layered_kernel_tests dielectric_kernel_tests
      hair_kernel_tests principled_transmission_kernel_tests mx_pattern_kernel_tests)
  endif()
  if(WITH_CYCLES_PTEX)
    add_executable(texture_runtime_fixtures texture_runtime_fixtures.cpp)
    target_include_directories(texture_runtime_fixtures PRIVATE "${PTEX_INCLUDE_DIR}")
    target_link_libraries(texture_runtime_fixtures PRIVATE Houdini "${PTEX_LIBRARY}")
    target_compile_features(texture_runtime_fixtures PRIVATE cxx_std_20)
    target_compile_definitions(texture_runtime_fixtures PRIVATE $<$<CXX_COMPILER_ID:MSVC>:NOMINMAX>)
    file(GENERATE OUTPUT "${CMAKE_BINARY_DIR}/generated/qualification/$<CONFIG>/texture_runtime_fixtures.path"
      CONTENT "$<TARGET_FILE:texture_runtime_fixtures>\n")
    add_executable(ptex_image_loader_tests ptex_image_loader_tests.cpp)
    target_compile_definitions(ptex_image_loader_tests PRIVATE WITH_PTEX)
    target_include_directories(ptex_image_loader_tests PRIVATE
      "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src" "${PTEX_INCLUDE_DIR}")
    target_link_libraries(ptex_image_loader_tests PRIVATE ${_native_image_libraries} "${PTEX_LIBRARY}" Houdini)
    add_test(NAME ptex_image_loader_tests COMMAND ptex_image_loader_tests
      "${CMAKE_CURRENT_BINARY_DIR}/ptex_images")
    list(APPEND _native_image_tests ptex_image_loader_tests)
    if(HOUDINI_CYCLES_BUILD_GPU_TESTS AND (WITH_CYCLES_DEVICE_CUDA OR WITH_CYCLES_DEVICE_OPTIX))
      include(NativePtexCudaTests)
      houdini_cycles_add_ptex_cuda_tests()
    endif()
  endif()
  if(WITH_CYCLES_PATH_GUIDING)
    # Imported targets from the engine subdirectory are not visible in this
    # sibling directory. Resolve the same configured SDK for the native tests.
    find_package(openpgl 0.6 REQUIRED CONFIG)
    add_executable(openpgl_runtime_tests openpgl_runtime_tests.cpp)
    target_link_libraries(openpgl_runtime_tests PRIVATE openpgl::openpgl)
    add_test(NAME openpgl_runtime_tests COMMAND openpgl_runtime_tests)
    add_executable(openpgl_checkpoint_tests openpgl_checkpoint_tests.cpp)
    target_link_libraries(openpgl_checkpoint_tests PRIVATE openpgl::openpgl)
    add_test(NAME openpgl_checkpoint_tests COMMAND openpgl_checkpoint_tests
      "${CMAKE_CURRENT_BINARY_DIR}/openpgl_checkpoint")
    list(APPEND _native_image_tests openpgl_runtime_tests)
    list(APPEND _native_image_tests openpgl_checkpoint_tests)
  endif()
  foreach(_native_test IN LISTS _native_image_tests)
    target_compile_features(${_native_test} PRIVATE cxx_std_20)
    target_compile_definitions(${_native_test} PRIVATE $<$<CXX_COMPILER_ID:MSVC>:NOMINMAX>)
    target_compile_options(${_native_test} PRIVATE $<$<CXX_COMPILER_ID:MSVC>:/utf-8>)
    if(WIN32)
      set_tests_properties(${_native_test} PROPERTIES ENVIRONMENT_MODIFICATION
        "PATH=path_list_prepend:${HOUDINI_ROOT}/bin;PATH=path_list_prepend:${HOUDINI_CYCLES_RUNTIME_BIN_DIR}")
    endif()
    set_tests_properties(${_native_test} PROPERTIES LABELS "native;files")
  endforeach()
endif()

if(HOUDINI_CYCLES_HAS_HDK AND TARGET cycles_hydra)
  # Public API runtime harness, deliberately not linked to cycles_hydra or any
  # private renderer helper. Execution requires a staged candidate and fixture;
  # run_parity_gates owns it rather than claiming a no-render CTest pass.
  add_executable(graph_error_recovery_runner ../e2e_husk/graph_error_recovery_runner.cpp)
  find_library(_graph_recovery_hdx NAMES libpxr_hdx pxr_hdx hdx
    PATHS "${HOUDINI_DSOLIB_DIR}" "${HOUDINI_ROOT}/custom/houdini/dsolib" "${HOUDINI_ROOT}/dsolib"
    NO_DEFAULT_PATH REQUIRED)
  target_compile_features(graph_error_recovery_runner PRIVATE cxx_std_20)
  target_link_libraries(graph_error_recovery_runner PRIVATE Houdini
    Houdini::Dep::pxr_hd "${_graph_recovery_hdx}" Houdini::Dep::pxr_usdImaging
    Houdini::Dep::pxr_usd Houdini::Dep::pxr_usdGeom Houdini::Dep::pxr_usdShade Houdini::Dep::pxr_sdf
    Houdini::Dep::pxr_tf Houdini::Dep::pxr_vt Houdini::Dep::pxr_gf
    Houdini::Dep::pxr_plug Houdini::Dep::pxr_js Houdini::Dep::pxr_python
    ${HOUDINI_CYCLES_PYTHON_TARGET})
  file(GENERATE OUTPUT "${CMAKE_BINARY_DIR}/generated/qualification/$<CONFIG>/graph_error_recovery_runner.path"
    CONTENT "$<TARGET_FILE:graph_error_recovery_runner>\n")
  add_executable(light_emitter_weights_tests light_emitter_weights_tests.cpp)
  get_target_property(emitter_kernel_source cycles_kernel SOURCE_DIR)
  target_include_directories(light_emitter_weights_tests PRIVATE "${emitter_kernel_source}/..")
  target_compile_features(light_emitter_weights_tests PRIVATE cxx_std_20)
  target_compile_definitions(light_emitter_weights_tests PRIVATE
    "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
  add_test(NAME light_emitter_weights_tests COMMAND light_emitter_weights_tests)
  add_executable(geometry_light_scene_index_tests
    geometry_light_scene_index_tests.cpp
    ../../src/hdCycles/geometry_light_scene_index.cpp
  )
  target_include_directories(geometry_light_scene_index_tests PRIVATE ../../src/hdCycles)
  target_compile_features(geometry_light_scene_index_tests PRIVATE cxx_std_20)
  target_link_libraries(geometry_light_scene_index_tests PRIVATE
    Houdini Houdini::Dep::pxr_hd Houdini::Dep::pxr_sdf Houdini::Dep::pxr_tf
    Houdini::Dep::pxr_vt Houdini::Dep::pxr_gf Houdini::Dep::pxr_arch
    Houdini::Dep::pxr_python Houdini::Dep::python3.11
  )
  add_test(NAME geometry_light_scene_index_tests COMMAND geometry_light_scene_index_tests)
  if(WIN32)
    set_tests_properties(geometry_light_scene_index_tests PROPERTIES
      ENVIRONMENT_MODIFICATION "PATH=path_list_prepend:${HOUDINI_ROOT}/bin")
  endif()
endif()

if(TARGET cycles_session AND TARGET cycles_scene)
  add_executable(scene_sync_recovery_tests scene_sync_recovery_tests.cpp)
  target_include_directories(scene_sync_recovery_tests PRIVATE
    "${PROJECT_SOURCE_DIR}/src/hdCycles" "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src")
  target_compile_features(scene_sync_recovery_tests PRIVATE cxx_std_20)
  target_compile_definitions(scene_sync_recovery_tests PRIVATE "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
  target_link_libraries(scene_sync_recovery_tests PRIVATE cycles_util)
  add_test(NAME scene_sync_recovery_tests COMMAND scene_sync_recovery_tests)
  add_executable(aov_engine_contract_tests aov_engine_contract_tests.cpp)
  target_include_directories(aov_engine_contract_tests PRIVATE "${HOUDINI_CYCLES_ENGINE_SOURCE_DIR}/src")
  target_compile_features(aov_engine_contract_tests PRIVATE cxx_std_20)
  target_compile_definitions(aov_engine_contract_tests PRIVATE "CCL_NAMESPACE_BEGIN=namespace ccl {" "CCL_NAMESPACE_END=}")
  target_link_libraries(aov_engine_contract_tests PRIVATE cycles_session cycles_scene cycles_graph)
  add_test(NAME aov_engine_contract_tests COMMAND aov_engine_contract_tests)
endif()

add_executable(direct_device_policy_tests
  direct_device_policy_tests.cpp
  ../../src/hdk_bridge/device_policy.cpp
)
target_include_directories(direct_device_policy_tests PRIVATE ../../src/hdk_bridge)
add_test(NAME direct_device_policy_tests COMMAND direct_device_policy_tests)
