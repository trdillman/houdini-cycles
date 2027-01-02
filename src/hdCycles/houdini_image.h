/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-FileCopyrightText: 2026 hdCycles contributors
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <string>

namespace HdCycles {

/* Decode Houdini RAT files with IMG and expose an immutable EXR to Cycles.
 * UDIM patterns resolve each tile and retain their pattern. Other paths,
 * including live op: sources, are returned unchanged. Throws on RAT decode
 * failure so callers can reject the resource instead of claiming support. */
std::string ResolveHoudiniRatImage(const std::string &filename);

/* RAT wrap metadata is not carried by the EXR pixel cache. */
std::string HoudiniRatImageWrap(const std::string &filename);

}  // namespace HdCycles
