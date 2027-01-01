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

add_executable(render_checkpoint_tests render_checkpoint_tests.cpp)
target_link_libraries(render_checkpoint_tests PRIVATE cycles_common)
add_test(NAME render_checkpoint_tests COMMAND render_checkpoint_tests)

add_executable(deep_samples_tests deep_samples_tests.cpp)
target_include_directories(deep_samples_tests PRIVATE "${PROJECT_SOURCE_DIR}/src/hdCycles")
target_compile_features(deep_samples_tests PRIVATE cxx_std_20)
add_test(NAME deep_samples_tests COMMAND deep_samples_tests)
