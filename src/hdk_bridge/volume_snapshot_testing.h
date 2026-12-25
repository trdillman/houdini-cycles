/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/scene_snapshot.h"

namespace ccl::houdini {

/* Builds a fixture through the production deep-copy boundary without exposing
 * Houdini's versioned OpenVDB headers to ordinary test consumers. */
VolumeSnapshot volume_snapshot_density_fixture_for_testing();

}  // namespace ccl::houdini
