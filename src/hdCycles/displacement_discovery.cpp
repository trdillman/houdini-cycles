/* SPDX-FileCopyrightText: 2026 Blender Foundation
 * SPDX-License-Identifier: Apache-2.0 */
#include "usd_compat.h"
#include "cycles_node_catalog_generated.h"
#include "pxr/base/gf/vec3f.h"
#include "pxr/base/js/json.h"
#include "pxr/base/plug/plugin.h"
#include "pxr/base/plug/thisPlugin.h"
#include "pxr/base/tf/token.h"
#include "pxr/base/vt/array.h"
#include "pxr/base/vt/value.h"
#include "pxr/base/gf/matrix4d.h"
#include "pxr/usd/sdr/shaderNode.h"
#include "pxr/usd/sdr/shaderProperty.h"
#include <cstdlib>
#include <cstring>
#include <memory>
#include <string>
#include <vector>
PXR_NAMESPACE_OPEN_SCOPE
namespace {
const TfToken &Type(const char *t) {
  if (!std::strcmp(t,"boolean") || !std::strcmp(t,"int")) return SdrPropertyTypes->Int;
  if (!std::strcmp(t,"closure")) return SdrPropertyTypes->Terminal;
  if (!std::strcmp(t,"color")) return SdrPropertyTypes->Color;
  if (!std::strcmp(t,"point")) return SdrPropertyTypes->Point;
  if (!std::strcmp(t,"normal")) return SdrPropertyTypes->Normal;
  if (!std::strcmp(t,"vector")) return SdrPropertyTypes->Vector;
  if (!std::strcmp(t,"float")) return SdrPropertyTypes->Float;
  if (!std::strcmp(t,"transform")) return SdrPropertyTypes->Matrix;
  if (!std::strcmp(t,"float_array")) return SdrPropertyTypes->Float;
  if (!std::strcmp(t,"int_array")) return SdrPropertyTypes->Int;
  if (!std::strcmp(t,"color_array")) return SdrPropertyTypes->Color;
  if (!std::strcmp(t,"vector_array")) return SdrPropertyTypes->Vector;
  return SdrPropertyTypes->String;
}
bool Number(const JsValue &value, double *result) {
  if (value.GetType() == JsValue::IntType) {
    *result = value.GetInt();
    return true;
  }
  if (value.GetType() == JsValue::RealType) {
    *result = value.GetReal();
    return true;
  }
  return false;
}
bool Vec3(const JsValue &value, GfVec3f *result) {
  if (!value.IsArray() || value.GetJsArray().size() != 3) return false;
  double components[3];
  for (size_t i = 0; i < 3; ++i) if (!Number(value.GetJsArray()[i], &components[i])) return false;
  *result = GfVec3f(float(components[0]), float(components[1]), float(components[2]));
  return true;
}
VtValue ArrayDefault(const char *type, const JsValue &value) {
  if (!value.IsArray()) return VtValue();
  const JsArray &items = value.GetJsArray();
  if (!std::strcmp(type, "float_array")) {
    VtArray<float> result;
    for (const JsValue &item : items) { double x; if (!Number(item, &x)) return VtValue(); result.push_back(float(x)); }
    return VtValue(result);
  }
  if (!std::strcmp(type, "int_array")) {
    VtArray<int> result;
    for (const JsValue &item : items) { if (item.GetType() != JsValue::IntType) return VtValue(); result.push_back(item.GetInt()); }
    return VtValue(result);
  }
  if (!std::strcmp(type, "color_array") || !std::strcmp(type, "vector_array")) {
    VtArray<GfVec3f> result;
    for (const JsValue &item : items) { GfVec3f x; if (!Vec3(item, &x)) return VtValue(); result.push_back(x); }
    return VtValue(result);
  }
  return VtValue();
}
VtValue Default(const hdcycles_catalog::CatalogSocket &s) {
  if (!std::strcmp(s.direction,"output") || !std::strcmp(s.default_json,"null")) return VtValue();
  const JsValue value = JsParseString(s.default_json);
  if (!std::strcmp(s.type,"boolean") && value.GetType() == JsValue::BoolType) return VtValue(value.GetBool() ? 1 : 0);
  if (!std::strcmp(s.type,"float")) { double x; if (Number(value, &x)) return VtValue(float(x)); }
  if (!std::strcmp(s.type,"int") && value.GetType() == JsValue::IntType) return VtValue(value.GetInt());
  if ((!std::strcmp(s.type,"string") || !std::strcmp(s.type,"enum")) && value.GetType() == JsValue::StringType) return VtValue(value.GetString());
  if (!std::strcmp(s.type,"color") || !std::strcmp(s.type,"point") || !std::strcmp(s.type,"normal") || !std::strcmp(s.type,"vector")) {
    GfVec3f x; if (Vec3(value, &x)) return VtValue(x);
  }
  if (!std::strcmp(s.type,"transform") && value.IsArray()) {
    const JsArray &rows = value.GetJsArray();
    GfMatrix4d result(1.0);
    if (rows.size() != 3) return VtValue();
    for (size_t row = 0; row < 3; ++row) {
      if (!rows[row].IsArray() || rows[row].GetJsArray().size() != 4) return VtValue();
      for (size_t column = 0; column < 4; ++column) {
        double x; if (!Number(rows[row].GetJsArray()[column], &x)) return VtValue();
        result[row][column] = x;
      }
    }
    return VtValue(result);
  }
  if (std::strstr(s.type,"_array")) return ArrayDefault(s.type, value);
  return VtValue();
}
HdCyclesUsdCompat::OptionVec Options(const hdcycles_catalog::CatalogSocket &s) {
  HdCyclesUsdCompat::OptionVec result;
  if (std::strcmp(s.type, "enum")) return result;
  const JsValue value = JsParseString(s.enum_json);
  if (!value.IsArray()) return result;
  for (const JsValue &item : value.GetJsArray()) {
    if (!item.IsObject()) continue;
    const JsObject &object = item.GetJsObject();
    const auto name = object.find("name");
    if (name == object.end() || name->second.GetType() != JsValue::StringType) continue;
    const TfToken token(name->second.GetString());
    result.emplace_back(token, token);
  }
  return result;
}
HdCyclesUsdCompat::PropertyUniquePtr Property(const hdcycles_catalog::CatalogSocket &s, const bool volume_terminal) {
  HdCyclesUsdCompat::TokenMap m; m[TfToken("cycles:rawSocketName")]=s.raw_name; m[SdrPropertyMetadata->Label]=s.label;
  m[TfToken("cycles:defaultJson")]=s.default_json; m[TfToken("cycles:enumOptionsJson")]=s.enum_json;
  m[TfToken("cycles:socketFlags")]=s.flags; m[SdrPropertyMetadata->Connectable]=s.linkable ? "1" : "0";
  if (std::strstr(s.type,"_array")) m[SdrPropertyMetadata->IsDynamicArray]="1";
  if (std::strlen(s.widget)) m[TfToken("cycles:uiWidget")]=s.widget;
  if (!std::strcmp(s.widget,"asset")) m[SdrPropertyMetadata->IsAssetIdentifier]="1";
  if (!std::strcmp(s.type,"boolean")) m[SdrPropertyMetadata->Widget]="checkBox";
  if (!std::strcmp(s.type,"closure")) m[SdrPropertyMetadata->RenderType]=volume_terminal ? "terminal volume" : "terminal surface";
  return std::make_unique<SdrShaderProperty>(TfToken(s.authoring_name),Type(s.type),Default(s),!std::strcmp(s.direction,"output"),0,m,HdCyclesUsdCompat::TokenMap(),Options(s));
}
HdCyclesUsdCompat::NodeUniquePtr Node(const HdCyclesUsdCompat::NodeDiscoveryResult &r,const hdcycles_catalog::CatalogNode &n) {
  const bool volume_terminal=std::strstr(n.runtime_type,"volume")!=nullptr; HdCyclesUsdCompat::PropertyUniquePtrVec p; for(unsigned i=0;i<n.socket_count;++i) p.emplace_back(Property(hdcycles_catalog::kCatalogSockets[n.socket_offset+i],volume_terminal));
  HdCyclesUsdCompat::TokenMap m=r.metadata; m[TfToken("cycles:catalogSha256")]=hdcycles_catalog::kCatalogSha256; m[TfToken("cycles:commit")]=hdcycles_catalog::kCyclesCommit;
  return HdCyclesUsdCompat::NodeUniquePtr(new SdrShaderNode(r.identifier,r.version,r.name,r.family,TfToken("cycles"),r.sourceType,r.resolvedUri,r.resolvedUri,std::move(p),m,r.sourceCode));
}
const hdcycles_catalog::CatalogNode *Find(const TfToken &id) { const std::string x=id.GetString(); if(x.rfind("cycles_",0)) return nullptr; for(const auto &n:hdcycles_catalog::kCatalogNodes) if(x.substr(7)==n.runtime_type) return &n; return nullptr; }
const hdcycles_catalog::CatalogNode *FindRuntime(const char *runtime_type) {
  for (const auto &n : hdcycles_catalog::kCatalogNodes) if (!std::strcmp(n.runtime_type, runtime_type)) return &n;
  return nullptr;
}
HdCyclesUsdCompat::NodeUniquePtr MaterialOutput(const HdCyclesUsdCompat::NodeDiscoveryResult &r) {
  HdCyclesUsdCompat::PropertyUniquePtrVec p;
  auto add=[&](const char *name,const TfToken &type,const bool output,const char *render_type=nullptr) {
    HdCyclesUsdCompat::TokenMap m;
    if (render_type) m[SdrPropertyMetadata->RenderType]=render_type;
    p.emplace_back(std::make_unique<SdrShaderProperty>(TfToken(name),type,VtValue(),output,0,m,HdCyclesUsdCompat::TokenMap(),HdCyclesUsdCompat::OptionVec()));
  };
  add("fac",SdrPropertyTypes->Float,false);
  add("Closure1",SdrPropertyTypes->Terminal,false);
  add("Closure2",SdrPropertyTypes->Terminal,false);
  add("Closure",SdrPropertyTypes->Terminal,true,"terminal surface");
  HdCyclesUsdCompat::TokenMap m=r.metadata; m[TfToken("cycles:catalogSha256")]=hdcycles_catalog::kCatalogSha256; m[TfToken("cycles:commit")]=hdcycles_catalog::kCyclesCommit;
  return HdCyclesUsdCompat::NodeUniquePtr(new SdrShaderNode(r.identifier,r.version,r.name,r.family,SdrNodeContext->Surface,r.sourceType,r.resolvedUri,r.resolvedUri,std::move(p),m,r.sourceCode));
}
}
class HdCyclesDisplacementDiscoveryPlugin final : public HdCyclesUsdCompat::DiscoveryPlugin { public:
 HdCyclesUsdCompat::NodeDiscoveryResultVec HDCYCLES_DISCOVER_NODES(const Context &) override { HdCyclesUsdCompat::NodeDiscoveryResultVec out; PlugPluginPtr plug=PLUG_THIS_PLUGIN; if(!plug) return out; const std::string uri=plug->FindPluginResource("shaders/shaderDefs.usda"); if(uri.empty()) return out; _uris={uri}; const TfToken src("USD"); const TfToken discovery("cycles"); for(const auto &n:hdcycles_catalog::kCatalogNodes) { const std::string id=std::string("cycles_")+n.runtime_type; HdCyclesUsdCompat::TokenMap m; m[TfToken("cycles:catalogSha256")]=hdcycles_catalog::kCatalogSha256; m[TfToken("cycles:commit")]=hdcycles_catalog::kCyclesCommit; out.emplace_back(TfToken(id),HdCyclesUsdCompat::Version(1,0),id,TfToken(),discovery,src,uri,uri,std::string(),m,std::string(),TfToken(id)); } for(const char *id:{"cycles:displacement","cycles_material_output"}) out.emplace_back(TfToken(id),HdCyclesUsdCompat::Version(1,0),id,TfToken(),discovery,src,uri,uri,std::string(),HdCyclesUsdCompat::TokenMap(),std::string(),TfToken(id)); return out; }
 const HdCyclesUsdCompat::StringVec &GetSearchURIs() const override{return _uris;} private:HdCyclesUsdCompat::StringVec _uris; };
HDCYCLES_REGISTER_DISCOVERY_PLUGIN(HdCyclesDisplacementDiscoveryPlugin)
class HdCyclesDisplacementParserPlugin final : public HdCyclesUsdCompat::ParserPlugin { public:
 HdCyclesUsdCompat::NodeUniquePtr HDCYCLES_PARSE_NODE(const HdCyclesUsdCompat::NodeDiscoveryResult &r) override { if(const auto *n=Find(r.identifier)) return Node(r,*n); if(r.identifier==TfToken("cycles:displacement")) { if(const auto *n=FindRuntime("displacement")) return Node(r,*n); } if(r.identifier==TfToken("cycles_material_output")) return MaterialOutput(r); return nullptr; }
 const HdCyclesUsdCompat::TokenVec &GetDiscoveryTypes() const override { static const HdCyclesUsdCompat::TokenVec v={TfToken("cycles")}; return v; }
 const TfToken &GetSourceType() const override { static const TfToken v("USD"); return v; }};
HDCYCLES_REGISTER_PARSER_PLUGIN(HdCyclesDisplacementParserPlugin)
PXR_NAMESPACE_CLOSE_SCOPE
