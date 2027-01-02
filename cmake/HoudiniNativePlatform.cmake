# SPDX-License-Identifier: Apache-2.0
# Native builds only: never imply that selecting a preset qualifies the SDK.
if(NOT UNIX)
  message(FATAL_ERROR "HoudiniNativePlatform requires a native Linux or macOS host")
endif()
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
set(CMAKE_BUILD_RPATH_USE_ORIGIN ON)
# Staging copies target files directly. Keep their loader paths relocatable at
# link time, rather than leaving absolute provider paths in the package.
set(CMAKE_BUILD_WITH_INSTALL_RPATH ON)
if(APPLE)
  set(CMAKE_MACOSX_RPATH ON)
  list(APPEND CMAKE_INSTALL_RPATH "@loader_path/../bin" "@loader_path/../../bin")
else()
  list(APPEND CMAKE_INSTALL_RPATH "$ORIGIN/../bin" "$ORIGIN/../../bin")
endif()
