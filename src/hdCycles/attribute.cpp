/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "attribute.h"
#include "scene/attribute.h"

#include <pxr/base/gf/vec2f.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/gf/vec4f.h>
#include <pxr/base/vt/array.h>
#include <pxr/imaging/hd/tokens.h>

HDCYCLES_NAMESPACE_OPEN_SCOPE

VtValue NormalizeConstantPrimvar(const VtValue &value)
{
  if (value.IsHolding<float>()) {
    return VtValue(VtFloatArray{value.UncheckedGet<float>()});
  }
  if (value.IsHolding<GfVec2f>()) {
    return VtValue(VtVec2fArray{value.UncheckedGet<GfVec2f>()});
  }
  if (value.IsHolding<GfVec3f>()) {
    return VtValue(VtVec3fArray{value.UncheckedGet<GfVec3f>()});
  }
  if (value.IsHolding<GfVec4f>()) {
    return VtValue(VtVec4fArray{value.UncheckedGet<GfVec4f>()});
  }
  // Cycles geometry attributes store numeric scalars as floats.
  if (value.IsHolding<int>()) {
    return VtValue(VtFloatArray{float(value.UncheckedGet<int>())});
  }
  return value;
}

void ApplyPrimvars(AttributeSet &attributes,
                   const ustring &name,
                   VtValue value,
                   AttributeElement elem,
                   AttributeStandard std)
{
  if (elem == ATTR_ELEMENT_OBJECT) {
    value = NormalizeConstantPrimvar(value);
  }
  if (!value.IsArrayValued()) {
    TF_WARN("Attribute %s requires an array or a supported constant scalar", name.c_str());
    return;
  }
  const void *data = HdGetValueData(value);
  size_t size = value.GetArraySize();
  if (size != Attribute::element_size(attributes.geometry, elem, attributes.prim)) {
    TF_WARN("Attribute %s has %zu values for an incompatible geometry interpolation",
            name.c_str(),
            size);
    return;
  }

  const HdType valueType = HdGetValueTupleType(value).type;

  TypeDesc attrType = CCL_NS::TypeUnknown;
  switch (valueType) {
    case HdTypeFloat:
      attrType = CCL_NS::TypeFloat;
      size *= sizeof(float);
      break;
    case HdTypeFloatVec2:
      attrType = CCL_NS::TypeFloat2;
      size *= sizeof(float2);
      static_assert(sizeof(GfVec2f) == sizeof(float2));
      break;
    case HdTypeFloatVec3: {
      const auto &valueData = value.Get<VtVec3fArray>();

      if (elem & ATTR_ELEMENT_IS_NORMAL) {
        attrType = CCL_NS::TypeNormal;
        size = valueData.size() * sizeof(packed_normal);

        VtArray<packed_normal> valueConverted;
        valueConverted.reserve(valueData.size());
        for (const GfVec3f &vec : valueData) {
          valueConverted.push_back(packed_normal(make_float3(vec[0], vec[1], vec[2])));
        }
        data = valueConverted.data();
        value = std::move(valueConverted);
      }
      else {
        attrType = CCL_NS::TypeVector;
        size = valueData.size() * sizeof(packed_float3);
        // Geometry attributes use tightly packed triples, unlike CPU SIMD float3.
        VtArray<packed_float3> valueConverted;
        valueConverted.reserve(valueData.size());
        for (const GfVec3f &vec : valueData) {
          valueConverted.push_back(packed_float3(make_float3(vec[0], vec[1], vec[2])));
        }
        data = valueConverted.data();
        value = std::move(valueConverted);
      }
      break;
    }
    case HdTypeFloatVec4:
      attrType = CCL_NS::TypeFloat4;
      size *= sizeof(float4);
      static_assert(sizeof(GfVec4f) == sizeof(float4));
      break;
    default:
      TF_WARN("Unsupported attribute type %d", static_cast<int>(valueType));
      return;
  }

  Attribute *const attr = attributes.add(name, attrType, elem);
  attr->std = std;

  if (size != size_t(attr->size) * attr->data_sizeof()) {
    TF_CODING_ERROR("Attribute %s has an incompatible packed buffer size", name.c_str());
    attributes.remove(attr);
    return;
  }
  std::memcpy(attr->data_for_write(), data, size);
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
