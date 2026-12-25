/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/houdini_abi.h"

#include <UT/UT_Version.h>

namespace ccl::houdini {

HoudiniAbi compiled_houdini_abi()
{
  return {UT_MAJOR_VERSION_INT, UT_MINOR_VERSION_INT, UT_BUILD_VERSION_INT};
}

}  // namespace ccl::houdini
