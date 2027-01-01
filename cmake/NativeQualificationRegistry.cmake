# SPDX-License-Identifier: Apache-2.0
# Defer until the root configure has finished: later native feature registrations
# must enter the qualification denominator without editing a Python allowlist.
include(NativeRuntimeEnvironment)
function(houdini_cycles_export_native_qualification_registry)
  get_property(_tests DIRECTORY "${PROJECT_SOURCE_DIR}/tests/cpp" PROPERTY TESTS)
  get_property(_candidates DIRECTORY "${PROJECT_SOURCE_DIR}/tests/cpp" PROPERTY BUILDSYSTEM_TARGETS)
  set(_targets)
  foreach(_candidate IN LISTS _candidates)
    get_target_property(_type "${_candidate}" TYPE)
    if(_type STREQUAL "EXECUTABLE" OR _type STREQUAL "UTILITY")
      list(APPEND _targets "${_candidate}")
    endif()
  endforeach()
  list(SORT _tests)
  list(SORT _targets)
  string(JOIN "\",\"" _test_json ${_tests})
  string(JOIN "\",\"" _target_json ${_targets})
  file(GENERATE OUTPUT "${CMAKE_BINARY_DIR}/generated/qualification/$<CONFIG>/native_tests.json"
    CONTENT "{\"schema\":1,\"tests\":[\"${_test_json}\"],\"targets\":[\"${_target_json}\"]}\n")
endfunction()
cmake_language(DEFER DIRECTORY "${PROJECT_SOURCE_DIR}" CALL houdini_cycles_export_native_qualification_registry)
