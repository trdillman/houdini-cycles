/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

namespace ccl::houdini {

struct HoudiniAbi {
  int major;
  int minor;
  int build;
};

HoudiniAbi compiled_houdini_abi();

}  // namespace ccl::houdini
