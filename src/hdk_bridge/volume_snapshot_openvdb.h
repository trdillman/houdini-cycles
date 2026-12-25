/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/scene_snapshot.h"

#include <openvdb/openvdb.h>

namespace ccl::houdini {

void volume_snapshot_add_grid(VolumeSnapshot &volume,
                              VolumeGridSemantic semantic,
                              openvdb::GridBase::ConstPtr source_grid);
/* Adds a field under its own Houdini name, for shaders that read it by that name. */
void volume_snapshot_add_named_grid(VolumeSnapshot &volume,
                                    const std::string &name,
                                    openvdb::GridBase::ConstPtr source_grid);
/* Whether Cycles' VDB loader can read this grid's value type (directly or converted). */
bool volume_grid_type_is_renderable(const openvdb::GridBase &grid);
openvdb::GridBase::ConstPtr volume_snapshot_grid(const VolumeGridSnapshot &entry);
void volume_snapshot_replace_grid_for_testing(VolumeGridSnapshot &entry,
                                              openvdb::GridBase::Ptr replacement);

}  // namespace ccl::houdini
