/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include "uint_socket_value.h"
#include <pxr/base/gf/matrix4d.h>
#include <pxr/base/js/value.h>
#include <pxr/base/vt/value.h>
#include <string>

namespace hdcycles {
inline PXR_NS::VtValue CatalogUnsignedDefault(const char *json)
{
  return PXR_NS::VtValue(std::to_string(ParseUint32Socket(json)));
}

inline PXR_NS::VtValue CatalogTransformDefault(const PXR_NS::JsValue &value)
{
  if (!value.IsArray() || value.GetJsArray().size() != 3) return PXR_NS::VtValue();
  PXR_NS::GfMatrix4d matrix(1.0);
  const auto &rows = value.GetJsArray();
  for (size_t row = 0; row < 3; ++row) {
    if (!rows[row].IsArray() || rows[row].GetJsArray().size() != 4) return PXR_NS::VtValue();
    for (size_t column = 0; column < 4; ++column) {
      const auto &element = rows[row].GetJsArray()[column];
      double number;
      if (element.GetType() == PXR_NS::JsValue::IntType) number = double(element.GetInt64());
      else if (element.GetType() == PXR_NS::JsValue::RealType) number = element.GetReal();
      else return PXR_NS::VtValue();
      // Native reflection is column-vector 3x4; Gf/Houdini uses row-vector 4x4.
      matrix[column][row] = number;
    }
  }
  return PXR_NS::VtValue(matrix);
}
}  // namespace hdcycles
