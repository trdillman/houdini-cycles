/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <pxr/base/vt/value.h>

namespace HdCycles {
/* Keep authored USD integers strict: booleans, floats and strings are not
 * priorities, even when their values could be converted to an integer. */
inline bool DecodeDielectricDefaultPriority(const PXR_NS::VtValue &value, int &priority)
{
  if (!value.IsHolding<int>() || value.UncheckedGet<int>() < 0) return false;
  priority = value.UncheckedGet<int>();
  return true;
}
} // namespace HdCycles
