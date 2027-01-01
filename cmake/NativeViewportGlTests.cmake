# SPDX-License-Identifier: Apache-2.0
function(houdini_cycles_add_viewport_gl_tests)
  if(NOT WIN32)
    message(STATUS "Native viewport GL test currently needs an authorized Windows/WGL worker")
    return()
  endif()
  if(NOT HDCYCLES_EPOXY_INCLUDE_DIR OR NOT HDCYCLES_EPOXY_LIBRARY)
    message(FATAL_ERROR "Native viewport GL checks require the production epoxy provider")
  endif()
  add_executable(viewport_wireframe_gl_tests
    "${PROJECT_SOURCE_DIR}/tests/cpp/viewport_wireframe_gl_tests.cpp"
    "${PROJECT_SOURCE_DIR}/src/hdCycles/viewport_wireframe_gl.cpp")
  target_include_directories(viewport_wireframe_gl_tests PRIVATE
    "${PROJECT_SOURCE_DIR}/src/hdCycles" "${HDCYCLES_EPOXY_INCLUDE_DIR}")
  target_compile_definitions(viewport_wireframe_gl_tests PRIVATE NOMINMAX)
  target_compile_features(viewport_wireframe_gl_tests PRIVATE cxx_std_20)
  target_link_libraries(viewport_wireframe_gl_tests PRIVATE "${HDCYCLES_EPOXY_LIBRARY}" opengl32 gdi32 user32)
  add_test(NAME viewport_wireframe_gl_tests COMMAND viewport_wireframe_gl_tests)
  get_filename_component(_epoxy_libdir "${HDCYCLES_EPOXY_LIBRARY}" DIRECTORY)
  find_file(HDCYCLES_EPOXY_TEST_RUNTIME NAMES epoxy-0.dll epoxy.dll libepoxy-0.dll libepoxy.dll
    PATHS "${_epoxy_libdir}/../bin" "${HOUDINI_CYCLES_RUNTIME_BIN_DIR}" "${HOUDINI_ROOT}/bin"
    NO_DEFAULT_PATH)
  if(NOT HDCYCLES_EPOXY_TEST_RUNTIME)
    message(FATAL_ERROR "Native viewport GL checks require the production epoxy runtime DLL")
  endif()
  get_filename_component(_epoxy_bindir "${HDCYCLES_EPOXY_TEST_RUNTIME}" DIRECTORY)
  set_tests_properties(viewport_wireframe_gl_tests PROPERTIES LABELS "native;gpu;viewport"
    RUN_SERIAL TRUE RESOURCE_LOCK "houdini_cycles_native_gpu"
    ENVIRONMENT_MODIFICATION "PATH=path_list_prepend:${_epoxy_bindir}")
endfunction()
