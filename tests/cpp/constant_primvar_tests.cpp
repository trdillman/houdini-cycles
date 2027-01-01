// SPDX-License-Identifier: Apache-2.0
#include "attribute.h"
#include "scene/mesh.h"

#include <pxr/base/gf/vec2f.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/gf/vec4f.h>
#include <pxr/base/vt/array.h>

#include <cmath>
#include <iostream>
#include <stdexcept>

using namespace ccl;
PXR_NAMESPACE_USING_DIRECTIVE

void Require(bool value, const char *message)
{
  if (!value)
    throw std::runtime_error(message);
}

const Attribute &Write(AttributeSet &attributes, const char *name, const VtValue &value)
{
  const auto normalized = HdCycles::NormalizeConstantPrimvar(value);
  Require(normalized.GetArraySize() == 1, "constant survives the mesh array-size gate");
  HdCycles::ApplyPrimvars(attributes, ustring(name), value, ATTR_ELEMENT_OBJECT, ATTR_STD_NONE);
  const Attribute *attribute = attributes.find(ustring(name));
  Require(attribute && attribute->size == 1, "constant reaches native Cycles attribute storage");
  return *attribute;
}

int main()
{
  try {
    AttributeSet attributes(nullptr, ATTR_PRIM_GEOMETRY);
    const auto &foam = Write(attributes, "cusp", VtValue(1.0f));
    Require(foam.type == TypeFloat && foam.data<float>()[0] == 1.0f,
            "scalar foam cusp retains its authored value");
    Write(attributes, "cusp", VtValue(0.0f));
    Require(foam.data<float>()[0] == 0.0f, "scalar foam OFF changes native storage");
    const auto &integer = Write(attributes, "integer", VtValue(7));
    Require(integer.type == TypeFloat && integer.data<float>()[0] == 7.0f,
            "integer constants convert to Cycles numeric float storage");
    const auto &uv = Write(attributes, "uv", VtValue(GfVec2f(0.25f, 0.75f)));
    Require(uv.type == TypeFloat2 && uv.data_sizeof() == 8 && uv.data<float2>()[0].x == 0.25f &&
                uv.data<float2>()[0].y == 0.75f,
            "Float2 constant retains both packed components");
    const auto &color = Write(attributes, "color", VtValue(GfVec3f(0.125f, 2.0f, -3.0f)));
    const packed_float3 c = color.data<packed_float3>()[0];
    Require(color.type == TypeVector && color.data_sizeof() == 12 && c.x == 0.125f &&
                c.y == 2.0f && c.z == -3.0f,
            "Float3/color constants use the actual 12-byte Cycles layout");
    const auto &rgba = Write(attributes, "rgba", VtValue(GfVec4f(1, 2, 3, 0.5f)));
    const float4 a = rgba.data<float4>()[0];
    Require(rgba.type == TypeFloat4 && rgba.data_sizeof() == 16 && a.x == 1 && a.y == 2 &&
                a.z == 3 && a.w == 0.5f,
            "Float4 constants retain alpha and all packed components");
    const VtValue array(VtVec3fArray{GfVec3f(0.25f, 0.5f, 0.75f)});
    Require(HdCycles::NormalizeConstantPrimvar(array) == array,
            "authored arrays remain unchanged");
    const auto &arrayColor = Write(attributes, "array", array);
    const packed_float3 p = arrayColor.data<packed_float3>()[0];
    Require(p.x == 0.25f && p.y == 0.5f && p.z == 0.75f, "array vectors also use packed storage");
    Mesh mesh;
    mesh.resize_mesh(3, 1);
    const VtVec3fArray vertices{GfVec3f(1, 2, 3), GfVec3f(4, 5, 6), GfVec3f(7, 8, 9)};
    HdCycles::ApplyPrimvars(mesh.attributes,
                            ustring("vertices"),
                            VtValue(vertices),
                            ATTR_ELEMENT_VERTEX,
                            ATTR_STD_NONE);
    const Attribute *vertexAttribute = mesh.attributes.find(ustring("vertices"));
    Require(vertexAttribute && vertexAttribute->size == 3 && vertexAttribute->data_sizeof() == 12,
            "multiple vertex vectors allocate exactly three packed triples");
    const packed_float3 *packed = vertexAttribute->data<packed_float3>();
    for (int i = 0; i < 3; ++i) {
      Require(packed[i].x == vertices[i][0] && packed[i].y == vertices[i][1] &&
                  packed[i].z == vertices[i][2],
              "vector array stride preserves every native value");
    }
    Require(HdCycles::NormalizeConstantPrimvar(VtValue()).IsEmpty(),
            "missing primvars remain missing");
    std::cout << "constant_primvar_tests: scalar foam ON/OFF and Float/Float2/Float3/Float4/int "
                 "native packed values passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
