/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-License-Identifier: Apache-2.0 */
/* Ported from hcycles-cycles 8f2b049e38bd703d75c3b214f71c2d7c955f6026
 * src/hydra/material.cpp. Changes: standalone scene-schema builder, Cycles 5.3 API,
 * explicit connection rejection and shared Houdini texture finalization. */
#include "houdini_shader_builder.h"
#include "light_materialx.h"
#include "light_color_space.h"
#include "light_graph_support.h"
#include "light_graph_util.h"
#include "light_normal_map.h"
#include "node_util.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "util/string.h"
#include <pxr/base/tf/stringUtils.h>
#include <pxr/imaging/hd/dataSourceMaterialNetworkInterface.h>
#include <pxr/imaging/hd/materialNodeParameterSchema.h>
#include <pxr/imaging/hd/materialNodeSchema.h>
#include <pxr/imaging/hd/materialConnectionSchema.h>
#include <pxr/imaging/hd/tokens.h>
#include <pxr/usd/sdf/assetPath.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <stdexcept>
#include <type_traits>
#include <unordered_map>
#include <map>
#include <set>

HDCYCLES_NAMESPACE_OPEN_SCOPE
namespace {
using ConnectedInputs = std::map<std::string, ShaderOutput *>;

// Retain connected expressions as native graph values through the VOP's
// arithmetic, instead of baking an authored default over an upstream result.
class VexExpressions {
 public:
  VexExpressions(ShaderGraph *graph, const HdMaterialNodeParameterContainerSchema &params,
                 const ConnectedInputs &connected) : graph(graph), params(params), connected(connected) {}
  Value scalar(const char *name, float fallback) const;
  Value color(const char *name, float fallback) const;
  Value op(NodeMathType type, Value a, Value b = 0.0f, Value c = 0.0f) const
  { return math(graph, type, a, b, c); }
  Value vec(NodeVectorMathType type, Value a, Value b = 0.0f) const
  { return vector_math(graph, type, a, b); }
  Value add(Value a, Value b) const { return op(NODE_MATH_ADD, a, b); }
  Value sub(Value a, Value b) const { return op(NODE_MATH_SUBTRACT, a, b); }
  Value mul(Value a, Value b) const { return op(NODE_MATH_MULTIPLY, a, b); }
  Value div(Value a, Value b) const { return op(NODE_MATH_DIVIDE, a, b); }
  Value clamp(Value a, float lo = 0.0f, float hi = 1.0f) const
  { return op(NODE_MATH_MINIMUM, op(NODE_MATH_MAXIMUM, a, lo), hi); }
  Value mix(Value a, Value b, Value t) const { return add(mul(a, sub(1.0f, t)), mul(b, t)); }
  Value tint(Value a, Value b) const { return vec(NODE_VECTOR_MATH_MULTIPLY, a, b); }
  Value blend(Value a, Value b, Value t) const
  { return vec(NODE_VECTOR_MATH_ADD, tint(a, sub(1.0f, t)), tint(b, t)); }
  Value luminance(Value c) const
  { return vector_math(graph, NODE_VECTOR_MATH_DOT_PRODUCT, vec(NODE_VECTOR_MATH_MAXIMUM, c, 0.0f), make_float3(0.2126f, 0.7152f, 0.0722f), 0.0f, 1.0f, "Value"); }
  void set(ShaderNode *node, const char *socket, Value value) const
  {
    auto *input = node->input(socket);
    graph->disconnect(input);
    set_input(graph, input, value);
  }
  bool has(const char *name) const { return connected.count(name) != 0; }
 private:
  ShaderGraph *graph;
  const HdMaterialNodeParameterContainerSchema &params;
  const ConnectedInputs &connected;
};
TF_DEFINE_PRIVATE_TOKENS(HoudiniShaderTokens,
    (base)
    (diffuse)
    (diffuseColor)
    (roughnessAnisotropic)
    (roughnessAzimuthal)
    (roughness_advanced)
    (shift)
    (thicknessScale)
    (tint)
);

template<typename T>
T GetParameter(const HdMaterialNodeParameterContainerSchema &params,
               const TfToken &name, const T &fallback)
{
  const auto value = params.Get(name).GetValue();
  if (!value) return fallback;
  const auto authored = value->GetValue(0.0f);
  if constexpr (std::is_same_v<T, std::string>) {
    if (authored.IsHolding<TfToken>()) return authored.UncheckedGet<TfToken>().GetString();
  }
  const auto converted = VtValue::Cast<T>(authored);
  if (!converted.IsHolding<T>())
    throw std::runtime_error("Invalid authored Houdini shader parameter " + name.GetString() +
                             " (" + authored.GetTypeName() + ")");
  return converted.UncheckedGet<T>();
}
Value VexExpressions::scalar(const char *name, float fallback) const
{
  const auto found = connected.find(name);
  return found == connected.end() ? Value(GetParameter(params, TfToken(name), fallback)) : Value(found->second);
}
Value VexExpressions::color(const char *name, float fallback) const
{
  const auto found = connected.find(name);
  if (found != connected.end()) return found->second;
  const auto value = GetParameter(params, TfToken(name), GfVec3f(fallback));
  return make_float3(value[0], value[1], value[2]);
}
std::string GetFilepath(const VtValue &value)
{
  if (value.IsHolding<SdfAssetPath>()) {
    const auto &asset = value.UncheckedGet<SdfAssetPath>();
    return asset.GetResolvedPath().empty() ? asset.GetAssetPath() : asset.GetResolvedPath();
  }
  return VtValue::Cast<std::string>(value).GetWithDefault(std::string());
}
class HoudiniShaderMapping {
 public:
  using ParamMap = std::unordered_map<TfToken, ustring, TfToken::HashFunctor>;
  HoudiniShaderMapping(const char *type, ParamMap map) : type_(type), map_(std::move(map)) {}
  virtual ~HoudiniShaderMapping() = default;
  ustring nodeType() const { return type_; }
  bool hasParameterMapping(const TfToken &name) const { return map_.count(name) != 0; }
  virtual void initialize(ShaderNode *) const {}
  virtual bool isInputUsed(const TfToken &, const HdMaterialNodeParameterContainerSchema &) const { return true; }
  virtual bool symbolicInputs() const { return false; }
  virtual bool connectionUsed(const TfToken &name, const HdMaterialNodeParameterContainerSchema &params) const
  { return isInputUsed(name, params); }
  virtual bool vectorConnection(const TfToken &) const { return false; }
  virtual void finalize(ShaderGraph *, ShaderNode *&, const HdMaterialNodeParameterContainerSchema &,
                        const ConnectedInputs &) const {}
  virtual std::string parameterName(const TfToken &name, const ShaderInput *, VtValue * = nullptr) const
  {
    const auto it = map_.find(name);
    return it == map_.end() ? name.GetString() : it->second.string();
  }
 private:
  ustring type_;
  ParamMap map_;
};
/* Karma Hair (kma_hair, Chiang et al.) as the Chiang Principled Hair BSDF with melanin, with
 * Karma's defaults. Base Color is a dye like the Principled Hair Tint, Base darkens it, Thickness
 * Scale scales the absorption, Diffuse mixes in a Diffuse BSDF and Tint weights the result.
 * Advanced TT/TRT variance and colored surface weighting use native Chiang extensions.
 * Hair identity and seed feed the real white-noise node, retaining the default curve random. */
class UsdToCyclesKarmaHair : public HoudiniShaderMapping {
 public:
  using HoudiniShaderMapping::HoudiniShaderMapping;

  void initialize(ShaderNode *node) const override
  {
    PrincipledHairBsdfNode *hair = static_cast<PrincipledHairBsdfNode *>(node);
    hair->set_model(NODE_PRINCIPLED_HAIR_CHIANG);
    hair->set_parametrization(NODE_PRINCIPLED_HAIR_PIGMENT_CONCENTRATION);
    hair->set_melanin(0.4f);
    hair->set_melanin_redness(0.1f);
    hair->set_offset(0.03f * M_PI_2_F);
  }

  bool isInputUsed(const TfToken &name,
                   const HdMaterialNodeParameterContainerSchema &params) const override
  {
    if (name == HoudiniShaderTokens->roughnessAzimuthal) {
      return GetParameter(params, HoudiniShaderTokens->roughnessAnisotropic, 0) != 0;
    }
    if (name == TfToken("roughness_ttscale") || name == TfToken("roughness_trtscale"))
      return GetParameter(params, HoudiniShaderTokens->roughness_advanced, 0) != 0;
    if (name == TfToken("hairID")) return GetParameter(params, TfToken("customHairID"), 0) != 0;
    return hasParameterMapping(name);
  }

  std::string parameterName(const TfToken &name,
                            const ShaderInput *inputConnection,
                            VtValue *value) const override
  {
    /* Shift -1..1 is the cuticle angle -90..90 degrees, Offset is in radians. */
    if (value && name == HoudiniShaderTokens->shift) {
      *value = VtValue(VtValue::Cast<float>(*value).GetWithDefault(0.03f) * M_PI_2_F);
    }
    return HoudiniShaderMapping::parameterName(name, inputConnection, value);
  }

  void finalize(ShaderGraph *graph,
                ShaderNode *&node,
                const HdMaterialNodeParameterContainerSchema &params,
                const ConnectedInputs &) const override
  {
    PrincipledHairBsdfNode *hair = static_cast<PrincipledHairBsdfNode *>(node);
    /* Without Roughness Anisotropic, Roughness is also the azimuthal roughness. */
    if (GetParameter(params, HoudiniShaderTokens->roughnessAnisotropic, 0) == 0) {
      hair->set_radial_roughness(hair->get_roughness());
      if (ShaderOutput *link = hair->input("Roughness")->link) {
        graph->connect(link, hair->input("Radial Roughness"));
      }
    }
    /* Lit from behind, Karma's TT lobe covers more of the fiber width than Cycles' at low
     * azimuthal roughness: azimuthal^1.25 fits Karma CPU (session 57 kmahair probe), front
     * lighting moves by about 1 %. */
    ShaderInput *radial = hair->input("Radial Roughness");
    if (ShaderOutput *link = radial->link) {
      MathNode *power = graph->create_node<MathNode>();
      power->set_math_type(NODE_MATH_POWER);
      power->set_value2(1.25f);
      graph->disconnect(radial);
      graph->connect(link, power->input("Value1"));
      graph->connect(power->output("Value"), radial);
    }
    else {
      const float azimuthal = std::clamp(hair->get_radial_roughness(), 0.0f, 1.0f);
      hair->set_radial_roughness(powf(azimuthal, 1.25f));
    }
    /* Keep native default identity when neither override is requested. A custom ID or seed
     * changes the actual curve-random input used by both melanin and roughness randomization. */
    const bool customId = GetParameter(params, TfToken("customHairID"), 0) != 0;
    const int seed = GetParameter(params, TfToken("randSeed"), 0);
    if (customId || seed != 0) {
      auto *identity = graph->create_node<CombineXYZNode>();
      if (customId) {
        if (auto *source = hair->input("Random")->link) graph->connect(source, identity->input("X"));
        else {
          // Each half is exactly representable in a float, preserving every signed
          // 32-bit artist ID before the native noise hash (including adjacent large IDs).
          const auto id = static_cast<std::uint32_t>(GetParameter(params, TfToken("hairID"), 0));
          identity->set_x(float(id & 0xffffu));
          identity->set_y(float(id >> 16u));
        }
      }
      else {
        graph->connect(graph->create_node<HairInfoNode>()->output("Random"), identity->input("X"));
      }
      auto *random = graph->create_node<WhiteNoiseTextureNode>();
      random->set_dimensions(4);
      const auto seedBits = static_cast<std::uint32_t>(seed);
      identity->set_z(float(seedBits & 0xffffu));
      random->set_w(float(seedBits >> 16u));
      graph->connect(identity->output("Vector"), random->input("Vector"));
      graph->disconnect(hair->input("Random"));
      graph->connect(random->output("Value"), hair->input("Random"));
    }
    const GfVec3f tint = GetParameter(params, HoudiniShaderTokens->tint, GfVec3f(1.0f));
    const float3 surfaceTint = make_float3(tint[0], tint[1], tint[2]);
    hair->set_closure_weight(surfaceTint);

    /* Base scales the dye towards black. Thickness Scale k scales the absorption, which is
     * -log(1 - melanin) for the melanin and log(dye)^2 / f(roughness) for the dye: melanin
     * becomes 1 - (1 - melanin)^k, the dye dye^sqrt(k).
     * shortcut: authored values only, Base and Thickness Scale leave a linked Base Color or
     * Melanin as is; add math nodes when an asset needs it. */
    const float base = GetParameter(params, HoudiniShaderTokens->base, 1.0f);
    const float thickness = std::max(
        GetParameter(params, HoudiniShaderTokens->thicknessScale, 1.0f), 0.0f);
    if (!hair->input("Tint")->link) {
      const float3 dye = max(hair->get_tint() * base, zero_float3());
      const float e = sqrtf(thickness);
      hair->set_tint(make_float3(powf(dye.x, e), powf(dye.y, e), powf(dye.z, e)));
    }
    if (!hair->input("Melanin")->link) {
      const float melanin = std::clamp(hair->get_melanin(), 0.0f, 1.0f);
      hair->set_melanin(1.0f - powf(1.0f - melanin, thickness));
    }

    /* Diffuse moves the hair towards a Diffuse BSDF of Diffuse Color.
     * shortcut: authored values only for Diffuse, Diffuse Color and Tint, like Base. */
    ShaderOutput *closure = medulla(graph, hair, params, hair->output("BSDF"));
    const float diffuse = std::clamp(
        GetParameter(params, HoudiniShaderTokens->diffuse, 0.0f), 0.0f, 1.0f);
    if (diffuse > 0.0f) {
      const GfVec3f color = GetParameter(
          params, HoudiniShaderTokens->diffuseColor, GfVec3f(1.0f));
      DiffuseBsdfNode *bsdf = graph->create_node<DiffuseBsdfNode>();
      bsdf->set_color(make_float3(color[0], color[1], color[2]) * surfaceTint);
      MixClosureNode *mix = graph->create_node<MixClosureNode>();
      mix->set_fac(diffuse);
      graph->connect(closure, mix->input("Closure1"));
      graph->connect(bsdf->output("BSDF"), mix->input("Closure2"));
      closure = mix->output("Closure");
    }
    closure = wetness(graph, params, closure);

    node = closure->parent;
  }

 protected:
  /* Karma Fur's layers: under the diffuse and over it. */
  virtual ShaderOutput *medulla(ShaderGraph * /*graph*/,
                                PrincipledHairBsdfNode * /*hair*/,
                                const HdMaterialNodeParameterContainerSchema & /*params*/,
                                ShaderOutput *closure) const
  {
    return closure;
  }
  virtual ShaderOutput *wetness(ShaderGraph * /*graph*/,
                                const HdMaterialNodeParameterContainerSchema & /*params*/,
                                ShaderOutput *closure) const
  {
    return closure;
  }
};

/* The VEX code a Houdini VOP's shader prim compiles from (its info:sourceAsset, e.g.
 * "opdef:/Vop/principledshader::2.0?SurfaceVexCode"), or empty for other nodes. */
static std::string GetVexSourceAsset(const HdContainerDataSourceHandle &typeInfo)
{
  if (!typeInfo) {
    return std::string();
  }
  for (const TfToken &name : typeInfo->GetNames()) {
    if (!TfStringEndsWith(name.GetString(), "sourceAsset")) {
      continue;
    }
    const auto ds = HdSampledDataSource::Cast(typeInfo->Get(name));
    const VtValue value = ds ? ds->GetValue(0.0f) : VtValue();
    const std::string asset = value.IsHolding<SdfAssetPath>() ?
                                  value.UncheckedGet<SdfAssetPath>().GetAssetPath() :
                                  VtValue::Cast<std::string>(value).GetWithDefault(std::string());
    if (TfStringStartsWith(asset, "opdef:")) {
      return asset;
    }
  }
  return std::string();
}

static const char *const kVexPrincipledDisplacement =
    "opdef:/Vop/principledshader::2.0?DisplacementVexCode";
static const char *const kVexClassicDisplacement = "opdef:/Vop/classicshader?DisplacementVexCode";

static bool IsVexPrincipledShader(const std::string &sourceAsset)
{
  return TfStringStartsWith(sourceAsset, "opdef:/Vop/principledshader::2.0?SurfaceVexCode");
}

static bool IsVexClassicShader(const std::string &sourceAsset)
{
  return TfStringStartsWith(sourceAsset, "opdef:/Vop/classicshader?SurfaceVexCode");
}

/* Houdini's Principled Shader VOP 2.0 as a Principled BSDF. It is a VEX shader on the "vex"
 * render context; the UsdPreviewSurface Houdini also authors for it has no subsurface,
 * transmission, sheen or anisotropy. All inputs are read in finalize(), unauthored ones with the
 * VOP's defaults. A texture multiplies its parameter (Houdini's docs). Karma's lobes are not
 * Cycles', so the inputs map to the closest Principled ones. */
class UsdToCyclesVexPrincipled : public HoudiniShaderMapping {
 public:
  using HoudiniShaderMapping::HoudiniShaderMapping;
  bool symbolicInputs() const override { return true; }
  bool vectorConnection(const TfToken &name) const override
  {
    static const std::set<std::string> names = {"basecolor", "ssscolor", "emitcolor", "opaccolor", "baseN", "coatN", "uv"};
    return names.count(name.GetString()) != 0;
  }
  bool connectionUsed(const TfToken &name, const HdMaterialNodeParameterContainerSchema &) const override
  {
    static const std::set<std::string> names = {"basecolor", "albedomult", "rough", "metallic", "sss", "transparency",
        "ior", "reflect", "reflecttint", "aniso", "anisodir", "coat", "coatrough", "dispersion", "ssscolor",
        "sssdist", "sssphase", "sheen", "sheentint", "emitcolor", "emitint", "opaccolor", "opac", "baseN", "coatN", "uv"};
    return names.count(name.GetString()) != 0;
  }

  bool isInputUsed(const TfToken & /*name*/,
                   const HdMaterialNodeParameterContainerSchema & /*params*/) const override
  {
    return false;
  }

  void finalize(ShaderGraph *graph,
                ShaderNode *&node,
                const HdMaterialNodeParameterContainerSchema &params,
                const ConnectedInputs &connected) const override
  {
    PrincipledBsdfNode *bsdf = static_cast<PrincipledBsdfNode *>(node);
    const auto value = [&](const char *name, const float fallback) {
      return GetParameter(params, TfToken(name), fallback);
    };
    const auto color = [&](const char *name, const float fallback) {
      const GfVec3f c = GetParameter(params, TfToken(name), GfVec3f(fallback));
      return make_float3(c[0], c[1], c[2]);
    };
    const auto flag = [&](const string &name, const int fallback) {
      return GetParameter(params, TfToken(name), fallback) != 0;
    };

    const float3 base = color("basecolor", 0.2f) * value("albedomult", 1.0f);
    const float metallic = value("metallic", 0.0f);
    const float sss = value("sss", 0.0f);
    const float transparency = value("transparency", 0.0f);
    /* Karma's diffuse is rough too, and loses more light with it than Cycles' energy preserving
     * Oren-Nayar: Karma CPU / Cycles 1 / (1 + 0.345 Roughness) on spheres without reflection
     * (Roughness 0, 0.5, 1). */
    const float rough = value("rough", 0.3f);
    const float diffuse = 1.0f / (1.0f + 0.345f * std::clamp(rough, 0.0f, 1.0f));
    /* Diffuse, subsurface and transmission share Cycles' Base Color: the diffuse part is darkened
     * as above, the subsurface albedo is the base color (a thick slab with and without
     * subsurface looks the same in Karma CPU), the transmission is untinted (its color is the
     * absorption below).
     * shortcut: a metallic part keeps the base color, mixed by metallic; a roughness texture
     * does not change the darkening. */
    const float3 surface = interp(base * interp(diffuse, 1.0f, sss), one_float3(), transparency);
    bsdf->set_base_color(interp(surface, base, metallic));
    bsdf->set_metallic(metallic);
    bsdf->set_roughness(rough);
    bsdf->set_diffuse_roughness(rough);
    bsdf->set_ior(value("ior", 1.5f));
    /* Reflectivity scales the reflectance at normal incidence, as the IOR Level does from 0.5. */
    bsdf->set_specular_ior_level(0.5f * value("reflect", 1.0f));
    /* Karma's reflect and sheen tints are the hue of the base color: divided by its luminance.
     * shortcut: the hue of the Base Color value, not of its texture or point color. */
    const float luminance = dot(max(base, zero_float3()), make_float3(0.2126f, 0.7152f, 0.0722f));
    const float3 hue = luminance > 0.0f ? max(base, zero_float3()) / luminance : one_float3();
    bsdf->set_specular_tint(interp(one_float3(), hue, value("reflecttint", 0.0f)));
    /* Direction 1 is 180 degrees; a negative anisotropy swaps the tangents (below). */
    const float aniso = value("aniso", 0.0f);
    bsdf->set_anisotropic(fabsf(aniso));
    bsdf->set_anisotropic_rotation(0.5f * value("anisodir", 0.0f));
    /* Karma's coat is a GGX reflection weighted 0.25 x Coat, with a roughness of
     * 0.1 + 0.45 x Coat Roughness (remapped after its texture below). */
    bsdf->set_coat_weight(0.25f * value("coat", 0.0f));
    bsdf->set_coat_roughness(value("coatrough", 0.0f));
    bsdf->set_transmission_weight(transparency);
    dispersion(bsdf, value("dispersion", 0.0f));
    bsdf->set_subsurface_weight(sss);
    /* The Subsurface Color scales the distance per channel: in Karma a red one gives a bluish
     * surface, the red light travelling further. */
    bsdf->set_subsurface_radius(color("ssscolor", 1.0f));
    bsdf->set_subsurface_scale(value("sssdist", 0.1f));
    bsdf->set_subsurface_anisotropy(value("sssphase", 0.0f));
    bsdf->set_sheen_weight(value("sheen", 0.0f));
    bsdf->set_sheen_tint(interp(one_float3(), hue, value("sheentint", 0.0f)));
    bsdf->set_emission_color(color("emitcolor", 1.0f));
    bsdf->set_emission_strength(value("emitint", 0.0f));
    const float3 opacity = color("opaccolor", 1.0f) * value("opac", 1.0f);
    const std::string alphaMode = GetParameter(params, TfToken("alphablendmode"), string("blend"));
    bsdf->set_alpha(alphaMode == "opaque" ? 1.0f : average(opacity));
    if (!connected.empty()) connectedSurface(graph, bsdf, params, connected);
    uvTangent(graph, bsdf);

    /* The point color Cd (displayColor) tints a color when its Use Point Color is on, 1 without
     * it. */
    static const std::tuple<const char *, const char *, int> pointColors[] = {
        {"basecolor", "Base Color", 1},
        {"ssscolor", "Subsurface Radius", 0},
        {"emitcolor", "Emission Color", 0},
    };
    for (const auto &[name, socket, fallback] : pointColors) {
      if (flag(string(name) + "_usePointColor", fallback)) {
        AttributeNode *cd = graph->create_node<AttributeNode>();
        cd->set_attribute(ustring(HdTokens->displayColor.GetString()));
        cd->set_missing(one_float3());
        multiply(graph, cd->output("Color"), bsdf->input(socket));
      }
    }
    /* Use Point Alpha: displayOpacity scales the opacity, 1 without it. */
    if (alphaMode != "opaque" && flag("opacpointalpha", 1)) {
      AttributeNode *alpha = graph->create_node<AttributeNode>();
      alpha->set_attribute(ustring(HdTokens->displayOpacity.GetString()));
      alpha->set_missing(one_float3());
      multiply(graph, alpha->output("Fac"), bsdf->input("Alpha"));
    }

    ShaderOutput *uv = uvTransform(graph, params, connected.count("uv") ? connected.at("uv") : nullptr);

    static const std::pair<const char *, const char *> maps[] = {
        {"basecolor", "Base Color"},
        {"rough", "Roughness"},
        {"metallic", "Metallic"},
        {"ior", "IOR"},
        {"reflect", "Specular IOR Level"},
        {"aniso", "Anisotropic"},
        {"anisodir", "Anisotropic Rotation"},
        {"coat", "Coat Weight"},
        {"coatrough", "Coat Roughness"},
        {"transparency", "Transmission Weight"},
        {"dispersion", "Transmission Dispersion Scale"},
        {"sss", "Subsurface Weight"},
        {"sssdist", "Subsurface Scale"},
        {"ssscolor", "Subsurface Radius"},
        {"sheen", "Sheen Weight"},
        {"emitcolor", "Emission Color"},
        {"opaccolor", "Alpha"},
    };
    for (const auto &[name, socket] : maps) {
      const string parm(name);
      if (!flag(parm + "_useTexture", 0) || (parm == "opaccolor" && alphaMode == "opaque")) {
        continue;
      }
      ShaderInput *input = bsdf->input(socket);
      const bool isColor = input->type() == SocketType::COLOR;
      ShaderOutput *map = image(graph,
                                params,
                                parm + "_texture",
                                parm + "_textureColorSpace",
                                parm + "_textureWrap",
                                isColor ? "auto" : "linear",
                                uv);
      if (!map) {
        continue;
      }
      if (parm == "basecolor" && alphaMode != "opaque" && flag("basecolor_useTextureAlpha", 0)) {
        multiply(graph, map->parent->output("Alpha"), bsdf->input("Alpha"));
      }
      if (isColor) {
        map = intensity(graph, map, value((parm + "_textureIntensity").c_str(), 1.0f));
      }
      else if (input->type() == SocketType::FLOAT) {
        map = channel(graph, map, GetParameter(params, TfToken(parm + "_monoChannel"), 0));
      }
      multiply(graph, map, input);
    }

    /* Mask cuts the finished opacity out below the cutoff and keeps it above. */
    if (alphaMode == "mask") {
      const float cutoff = value("alphacutoff", 0.5f);
      if (ShaderOutput *link = bsdf->input("Alpha")->link) {
        MathNode *below = graph->create_node<MathNode>();
        below->set_math_type(NODE_MATH_LESS_THAN);
        below->set_value2(cutoff);
        MathNode *keep = graph->create_node<MathNode>();
        keep->set_math_type(NODE_MATH_SUBTRACT);
        keep->set_value1(1.0f);
        graph->connect(link, below->input("Value1"));
        graph->connect(below->output("Value"), keep->input("Value2"));
        multiply(graph, keep->output("Value"), bsdf->input("Alpha"));
      }
      else if (bsdf->get_alpha() < cutoff) {
        bsdf->set_alpha(0.0f);
      }
    }

    /* A negative anisotropy turns the direction (after its texture) by 90 degrees. */
    if (aniso < 0.0f) {
      ShaderInput *rotation = bsdf->input("Anisotropic Rotation");
      if (ShaderOutput *link = rotation->link) {
        MathNode *turn = graph->create_node<MathNode>();
        turn->set_math_type(NODE_MATH_ADD);
        turn->set_value2(0.25f);
        graph->disconnect(rotation);
        graph->connect(link, turn->input("Value1"));
        graph->connect(turn->output("Value"), rotation);
      }
      else {
        bsdf->set_anisotropic_rotation(bsdf->get_anisotropic_rotation() + 0.25f);
      }
    }

    ShaderInput *coatRough = bsdf->input("Coat Roughness");
    if (coatRough->link) {
      MathNode *remap = graph->create_node<MathNode>();
      remap->set_math_type(NODE_MATH_MULTIPLY_ADD);
      remap->set_value2(0.45f);
      remap->set_value3(0.1f);
      ShaderOutput *link = coatRough->link;
      graph->disconnect(coatRough);
      graph->connect(link, remap->input("Value1"));
      graph->connect(remap->output("Value"), coatRough);
    }
    else {
      bsdf->set_coat_roughness(0.1f + 0.45f * bsdf->get_coat_roughness());
    }

    /* A texture scales the Reflect / Sheen Tint: the tint goes from white to the hue by it. */
    static const std::pair<const char *, const char *> tints[] = {
        {"reflecttint", "Specular Tint"},
        {"sheentint", "Sheen Tint"},
    };
    for (const auto &[name, socket] : tints) {
      const string parm(name);
      ShaderOutput *map = flag(parm + "_useTexture", 0) ? image(graph,
                                                                params,
                                                                parm + "_texture",
                                                                parm + "_textureColorSpace",
                                                                parm + "_textureWrap",
                                                                "linear",
                                                                uv) :
                                                          nullptr;
      if (map) {
        VectorMathNode *tint = graph->create_node<VectorMathNode>();
        tint->set_math_type(NODE_VECTOR_MATH_MULTIPLY_ADD);
        ShaderInput *destination = bsdf->input(socket);
        if (destination->link) {
          graph->connect(vector_math(graph, NODE_VECTOR_MATH_SUBTRACT, destination->link, one_float3()),
                         tint->input("Vector1"));
          graph->disconnect(destination);
        }
        else tint->set_vector1(bsdf->get_float3(destination->socket_type) - one_float3());
        tint->set_vector3(one_float3());
        graph->connect(
            channel(graph, map, GetParameter(params, TfToken(parm + "_monoChannel"), 0)),
            tint->input("Vector2"));
        graph->connect(tint->output("Vector"), bsdf->input(socket));
      }
    }

    /* The base normal or bump map, also of the coat unless it has its own. */
    ShaderOutput *baseNormal = bumpOrNormal(graph, params, "base", false, uv,
        "Bump_bumpTexture", "Bump_bumpScale", connected.count("baseN") ? connected.at("baseN") : nullptr);
    ShaderOutput *coatNormal = flag("separateCoatNormals", 0) ?
                                   bumpOrNormal(graph, params, "coat", true, uv,
                                       "Bump_bumpTexture", "Bump_bumpScale", connected.count("coatN") ? connected.at("coatN") : nullptr) :
                                   baseNormal;
    if (connected.count("coatN") && !flag("separateCoatNormals", 0))
      coatNormal = vector_math(graph, NODE_VECTOR_MATH_NORMALIZE, connected.at("coatN"), 0.0f);
    if (baseNormal) {
      graph->connect(baseNormal, bsdf->input("Normal"));
    }
    if (coatNormal) {
      graph->connect(coatNormal, bsdf->input("Coat Normal"));
    }

    /* Without Emission Illuminates Objects only camera rays see the emission. */
    if (!flag("emitillum", 1)) {
      multiply(graph,
               graph->create_node<LightPathNode>()->output("Is Camera Ray"),
               bsdf->input("Emission Strength"));
    }

    if ((transparency > 0.0f || connected.count("transparency")) &&
        !transmissionTextures(graph, bsdf, params, transparency, uv)) {
      absorption(graph, color("transcolor", 1.0f), value("transdist", 0.1f));
    }
  }

 protected:
  static void connectedSurface(ShaderGraph *graph, PrincipledBsdfNode *bsdf,
      const HdMaterialNodeParameterContainerSchema &params, const ConnectedInputs &connected)
  {
    VexExpressions e(graph, params, connected);
    const Value base = e.tint(e.color("basecolor", 0.2f), e.scalar("albedomult", 1.0f));
    const Value rough = e.scalar("rough", 0.3f), metallic = e.scalar("metallic", 0.0f);
    const Value sss = e.scalar("sss", 0.0f), transmission = e.scalar("transparency", 0.0f);
    const Value diffuse = e.div(1.0f, e.add(1.0f, e.mul(0.345f, e.clamp(rough))));
    const Value surface = e.blend(e.tint(base, e.mix(diffuse, 1.0f, sss)), 1.0f, transmission);
    e.set(bsdf, "Base Color", e.blend(surface, base, metallic));
    e.set(bsdf, "Metallic", metallic); e.set(bsdf, "Roughness", rough);
    e.set(bsdf, "Diffuse Roughness", rough); e.set(bsdf, "IOR", e.scalar("ior", 1.5f));
    e.set(bsdf, "Specular IOR Level", e.mul(0.5f, e.scalar("reflect", 1.0f)));
    const Value positive = e.vec(NODE_VECTOR_MATH_MAXIMUM, base, 0.0f);
    const Value luminance = e.luminance(positive);
    const Value hue = e.blend(1.0f, e.vec(NODE_VECTOR_MATH_DIVIDE, positive, luminance),
                              e.op(NODE_MATH_GREATER_THAN, luminance, 0.0f));
    e.set(bsdf, "Specular Tint", e.blend(1.0f, hue, e.scalar("reflecttint", 0.0f)));
    const Value aniso = e.scalar("aniso", 0.0f);
    e.set(bsdf, "Anisotropic", e.op(NODE_MATH_ABSOLUTE, aniso));
    // The common finalizer applies the authored negative-anisotropy turn later.
    const float authoredAniso = GetParameter(params, TfToken("aniso"), 0.0f);
    const Value turn = e.mul(0.25f, e.op(NODE_MATH_LESS_THAN, aniso, 0.0f));
    e.set(bsdf, "Anisotropic Rotation", e.sub(e.add(e.mul(0.5f, e.scalar("anisodir", 0.0f)), turn),
                                              authoredAniso < 0.0f ? 0.25f : 0.0f));
    e.set(bsdf, "Coat Weight", e.mul(0.25f, e.scalar("coat", 0.0f)));
    e.set(bsdf, "Coat Roughness", e.scalar("coatrough", 0.0f));
    e.set(bsdf, "Transmission Weight", transmission);
    e.set(bsdf, "Transmission Dispersion Scale", e.scalar("dispersion", 0.0f));
    e.set(bsdf, "Transmission Dispersion Abbe Number", e.mul(2.1f, e.sub(e.scalar("ior", 1.5f), 1.0f)));
    e.set(bsdf, "Subsurface Weight", sss); e.set(bsdf, "Subsurface Radius", e.color("ssscolor", 1.0f));
    e.set(bsdf, "Subsurface Scale", e.scalar("sssdist", 0.1f));
    e.set(bsdf, "Subsurface Anisotropy", e.scalar("sssphase", 0.0f));
    e.set(bsdf, "Sheen Weight", e.scalar("sheen", 0.0f));
    e.set(bsdf, "Sheen Tint", e.blend(1.0f, hue, e.scalar("sheentint", 0.0f)));
    e.set(bsdf, "Emission Color", e.color("emitcolor", 1.0f));
    e.set(bsdf, "Emission Strength", e.scalar("emitint", 0.0f));
    if (GetParameter(params, TfToken("alphablendmode"), string("blend")) != "opaque") {
      const Value opacity = e.tint(e.color("opaccolor", 1.0f), e.scalar("opac", 1.0f));
      const Value sum = vector_math(graph, NODE_VECTOR_MATH_DOT_PRODUCT, opacity, make_float3(1.0f / 3.0f),
                                   0.0f, 1.0f, "Value");
      e.set(bsdf, "Alpha", sum);
    }
  }
  /* Karma's anisotropy follows the UV tangent (dP/du), not Cycles' default radial tangent around
   * the object's Z axis. Without UVs (a zero UV tangent) the default tangent stays. */
  static void uvTangent(ShaderGraph *graph, PrincipledBsdfNode *bsdf)
  {
    if (bsdf->get_anisotropic() == 0.0f && !bsdf->input("Anisotropic")->link) {
      return;
    }
    TangentNode *tangent = graph->create_node<TangentNode>();
    tangent->set_direction_type(NODE_TANGENT_UVMAP);
    VectorMathNode *length = graph->create_node<VectorMathNode>();
    length->set_math_type(NODE_VECTOR_MATH_LENGTH);
    graph->connect(tangent->output("Tangent"), length->input("Vector1"));
    MathNode *found = graph->create_node<MathNode>();
    found->set_math_type(NODE_MATH_GREATER_THAN);
    found->set_value2(1e-6f);
    graph->connect(length->output("Value"), found->input("Value1"));
    MixNode *mix = graph->create_node<MixNode>();
    graph->connect(found->output("Value"), mix->input("Fac"));
    graph->connect(graph->create_node<GeometryNode>()->output("Tangent"), mix->input("Color1"));
    graph->connect(tangent->output("Tangent"), mix->input("Color2"));
    graph->connect(mix->output("Color"), bsdf->input("Tangent"));
  }

  /* Karma's ggx() Dispersion d spreads the IOR over the wavelengths by ((1 - f)^2 - 0.2348) x d
   * (dispersion.h), so n_F - n_C = 0.444 x d whatever the IOR, and Cycles' n_F - n_C is
   * (IOR - 1) x Dispersion Scale / Abbe number. Dispersion Scale = d, Abbe number = 2.1 x (IOR - 1):
   * 2.1 is fitted to Karma prism renders (red - blue spread within 3 % at IOR 1.5 and 1.8, test
   * s67_prism; 1 / 0.444 = 2.25 matches the Fraunhofer lines only). IOR <= 1: no dispersion.
   * shortcut: an IOR texture does not change the Abbe number. */
  static void dispersion(PrincipledBsdfNode *bsdf, const float amount)
  {
    bsdf->set_transmission_dispersion_scale(amount);
    bsdf->set_transmission_dispersion_abbe_number(2.1f * (bsdf->get_ior() - 1.0f));
  }

  /* Transmission Color is the color after At Distance inside the surface: an absorption. */
  static void absorption(ShaderGraph *graph, const float3 transColor, const float distance)
  {
    if (isequal(transColor, one_float3())) {
      return;
    }
    const float3 absorption = -log(max(transColor, make_float3(1e-4f))) /
                              std::max(distance, 1e-4f);
    const float density = reduce_max(absorption);
    AbsorptionVolumeNode *volume = graph->create_node<AbsorptionVolumeNode>();
    volume->set_density(density);
    volume->set_color(one_float3() - absorption / density);
    graph->connect(volume->output("Volume"), graph->output()->input("Volume"));
  }

  /* Textures of the Transmission Color and At Distance. Karma absorbs inside the object with
   * -log(color x texture) / (distance x distance texture). Cycles' absorption volume has no UVs, so
   * the surface absorbs instead where the ray enters the object, with the textures read there as
   * Karma does: front faces transmit (color x texture) ^ (L / (distance x distance texture)), L the
   * object's depth along the refracted view direction (a local Raycast), i.e. Base Color times its
   * square (Cycles' glass tints by the square root of the Base Color), mixed in by Transparency.
   * Returns false without textures (the absorption volume does it).
   * shortcut: the depth of the straight refracted ray (no rough or internally reflected paths);
   * upgrade when volumes can read UVs. */
  static bool transmissionTextures(ShaderGraph *graph,
                                   PrincipledBsdfNode *bsdf,
                                   const HdMaterialNodeParameterContainerSchema &params,
                                   const float transparency,
                                   ShaderOutput *uv)
  {
    const auto texture = [&](const string &name, const char *colorspace) {
      return GetParameter(params, TfToken(name + "_useTexture"), 0) != 0 ?
                 image(graph,
                       params,
                       name + "_texture",
                       name + "_textureColorSpace",
                       name + "_textureWrap",
                       colorspace,
                       uv) :
                 nullptr;
    };
    ShaderOutput *colorMap = texture("transcolor", "auto");
    ShaderOutput *distanceMap = texture("transdist", "linear");
    if (!colorMap && !distanceMap) {
      return false;
    }
    const GfVec3f c = GetParameter(params, TfToken("transcolor"), GfVec3f(1.0f));
    VectorMathNode *transColor = graph->create_node<VectorMathNode>();
    transColor->set_math_type(NODE_VECTOR_MATH_MAXIMUM);
    transColor->set_vector1(make_float3(c[0], c[1], c[2]));
    transColor->set_vector2(make_float3(1e-4f));
    if (colorMap) {
      multiply(graph,
               intensity(graph,
                         colorMap,
                         GetParameter(params, TfToken("transcolor_textureIntensity"), 1.0f)),
               transColor->input("Vector1"));
    }
    /* Exponent 2 x L / (distance x distance texture), the 2 for the square. */
    MathNode *distance = graph->create_node<MathNode>();
    distance->set_math_type(NODE_MATH_MAXIMUM);
    distance->set_value1(GetParameter(params, TfToken("transdist"), 0.1f));
    distance->set_value2(1e-4f);
    if (distanceMap) {
      multiply(graph,
               channel(graph, distanceMap, GetParameter(params, TfToken("transdist_monoChannel"), 0)),
               distance->input("Value1"));
    }
    MathNode *exponent = graph->create_node<MathNode>();
    exponent->set_math_type(NODE_MATH_DIVIDE);
    GeometryNode *geometry = graph->create_node<GeometryNode>();
    VectorMathNode *view = graph->create_node<VectorMathNode>();
    view->set_math_type(NODE_VECTOR_MATH_SCALE);
    view->set_scale(-1.0f);
    graph->connect(geometry->output("Incoming"), view->input("Vector1"));
    VectorMathNode *refracted = graph->create_node<VectorMathNode>();
    refracted->set_math_type(NODE_VECTOR_MATH_REFRACT);
    refracted->set_scale(1.0f / std::max(bsdf->get_ior(), 1e-4f));
    if (bsdf->input("IOR")->link) graph->connect(math(graph, NODE_MATH_DIVIDE, 1.0f,
        math(graph, NODE_MATH_MAXIMUM, bsdf->input("IOR")->link, 1e-4f)), refracted->input("Scale"));
    graph->connect(view->output("Vector"), refracted->input("Vector1"));
    graph->connect(geometry->output("Normal"), refracted->input("Vector2"));
    RaycastNode *depth = graph->create_node<RaycastNode>();
    depth->set_only_local(true);
    depth->set_length(1e6f);
    graph->connect(refracted->output("Vector"), depth->input("Direction"));
    graph->connect(depth->output("Hit Distance"), exponent->input("Value1"));
    graph->connect(distance->output("Value"), exponent->input("Value2"));
    VectorMathNode *power = graph->create_node<VectorMathNode>();
    power->set_math_type(NODE_VECTOR_MATH_POWER);
    graph->connect(transColor->output("Vector"), power->input("Vector1"));
    MathNode *twice = graph->create_node<MathNode>();
    twice->set_math_type(NODE_MATH_MULTIPLY);
    twice->set_value2(2.0f);
    graph->connect(exponent->output("Value"), twice->input("Value1"));
    graph->connect(twice->output("Value"), power->input("Vector2"));
    /* Only where the ray enters (front faces), mixed in by Transparency. */
    MathNode *fac = graph->create_node<MathNode>();
    fac->set_math_type(NODE_MATH_MULTIPLY_ADD);
    fac->set_value2(-transparency);
    fac->set_value3(transparency);
    graph->connect(geometry->output("Backfacing"), fac->input("Value1"));
    if (bsdf->input("Transmission Weight")->link) {
      fac->set_value2(-1.0f); fac->set_value3(1.0f);
      multiply(graph, bsdf->input("Transmission Weight")->link, fac->input("Value2"));
      graph->connect(bsdf->input("Transmission Weight")->link, fac->input("Value3"));
    }
    MixNode *mix = graph->create_node<MixNode>();
    mix->set_color1(one_float3());
    graph->connect(fac->output("Value"), mix->input("Fac"));
    graph->connect(power->output("Vector"), mix->input("Color2"));
    multiply(graph, mix->output("Color"), bsdf->input("Base Color"));
    return true;
  }

  /* The image of a texture parameter, or nullptr without a file. `uv` is the texture
   * coordinate, nullptr for the default UV map. */
  static ShaderOutput *image(ShaderGraph *graph,
                             const HdMaterialNodeParameterContainerSchema &params,
                             const string &file,
                             const string &colorspace,
                             const string &wrap,
                             const char *defaultColorspace,
                             ShaderOutput *uv)
  {
    const HdSampledDataSourceHandle ds = params.Get(TfToken(file)).GetValue();
    const string filename = ds ? GetFilepath(ds->GetValue(0.0f)) : string();
    if (filename.empty()) {
      return nullptr;
    }
    ImageTextureNode *image = graph->create_node<ImageTextureNode>();
    image->set_filename(ustring(filename));
    /* Houdini's "linear" reads the values as they are. */
    const string space = GetParameter(params, TfToken(colorspace), string(defaultColorspace));
    image->set_colorspace(UsdImageColorSpace(space == "linear" ? "raw" :
                                             space == "repeat" ? "auto" :
                                                                 space));
    const string mode = GetParameter(params, TfToken(wrap), string("repeat"));
    image->set_extension(mode == "clamp" || mode == "streak" ? EXTENSION_EXTEND :
                         mode == "decal" || mode == "black"  ? EXTENSION_CLIP :
                                                               EXTENSION_REPEAT);
    if (uv) {
      graph->connect(uv, image->input("Vector"));
    }
    return image->output("Color");
  }

  /* The UV Transform of every texture (Translate, Rotate in degrees, Scale): the VOP looks the
   * textures up at uv x inverse(scale x rotate x translate). nullptr when it is the identity. */
  static ShaderOutput *uvTransform(ShaderGraph *graph,
                                   const HdMaterialNodeParameterContainerSchema &params,
                                   ShaderOutput *source = nullptr)
  {
    const GfVec2f translate = GetParameter(params, TfToken("uvtrans"), GfVec2f(0.0f));
    const float rotate = GetParameter(params, TfToken("uvrot"), 0.0f);
    const GfVec2f scale = GetParameter(params, TfToken("uvscale"), GfVec2f(1.0f));
    if (translate == GfVec2f(0.0f) && rotate == 0.0f && scale == GfVec2f(1.0f)) {
      return source;
    }
    MappingNode *mapping = graph->create_node<MappingNode>();
    mapping->set_mapping_type(NODE_MAPPING_TYPE_TEXTURE);
    mapping->set_location(make_float3(translate[0], translate[1], 0.0f));
    mapping->set_rotation(make_float3(0.0f, 0.0f, rotate * (M_PI_F / 180.0f)));
    mapping->set_scale(make_float3(scale[0], scale[1], 1.0f));
    graph->connect(source ? source : graph->create_node<TextureCoordinateNode>()->output("UV"),
                   mapping->input("Vector"));
    return mapping->output("Vector");
  }

  /* A color texture's Tint Intensity: 1 + (texture - 1) x intensity up to 1, texture x intensity
   * above. */
  static ShaderOutput *intensity(ShaderGraph *graph, ShaderOutput *map, float scale)
  {
    scale = std::max(scale, 0.0f);
    if (scale == 1.0f) {
      return map;
    }
    VectorMathNode *math = graph->create_node<VectorMathNode>();
    math->set_math_type(NODE_VECTOR_MATH_MULTIPLY_ADD);
    math->set_vector2(make_float3(scale));
    math->set_vector3(make_float3(std::max(1.0f - scale, 0.0f)));
    graph->connect(map, math->input("Vector1"));
    return math->output("Vector");
  }

  /* One channel of a color: the mono texture's Channel (0 = luminance, else 1-based). */
  static ShaderOutput *channel(ShaderGraph *graph, ShaderOutput *color, const int index)
  {
    if (index < 1 || index > 3) {
      RGBToBWNode *luminance = graph->create_node<RGBToBWNode>();
      graph->connect(color, luminance->input("Color"));
      return luminance->output("Val");
    }
    SeparateColorNode *separate = graph->create_node<SeparateColorNode>();
    graph->connect(color, separate->input("Color"));
    return separate->output(index == 1 ? "Red" : index == 2 ? "Green" : "Blue");
  }

  /* The normal of the base or coat (`layer`) normal or bump map, nullptr without one.
   * shortcut: tangent space normal maps only (Normal Space and Vector Space are ignored). */
  static ShaderOutput *bumpOrNormal(ShaderGraph *graph,
                                    const HdMaterialNodeParameterContainerSchema &params,
                                    const string &layer,
                                    const bool enabled,
                                    ShaderOutput *uv,
                                    const char *bumpTexture = "Bump_bumpTexture",
                                    const char *bumpScale = "Bump_bumpScale",
                                    ShaderOutput *sourceNormal = nullptr)
  {
    if (sourceNormal) sourceNormal = vector_math(graph, NODE_VECTOR_MATH_NORMALIZE, sourceNormal, 0.0f);
    if (GetParameter(params, TfToken(layer + "BumpAndNormal_enable"), int(enabled)) == 0) {
      return sourceNormal;
    }
    if (GetParameter(params, TfToken(layer + "BumpAndNormal_type"), string("normal")) == "normal")
    {
      ShaderOutput *map = image(graph,
                                params,
                                layer + "Normal_texture",
                                layer + "Normal_colorspace",
                                layer + "Normal_wrap",
                                "linear",
                                uv);
      if (!map) {
        return sourceNormal;
      }
      /* A missing file is black, which leaves the normal, instead of Cycles' pink. */
      static_cast<ImageTextureNode *>(map->parent)->set_missing(zero_float3());
      /* The VEX tangent changes side with mirrored UVs and on mirrored objects, the bitangent does
       * not (vop_computeTangents() in voplib.h). */
      const TangentFrame frame = uv_tangent_frame(graph, sourceNormal);
      ShaderOutput *const tangent = vector_math(
          graph,
          NODE_VECTOR_MATH_SCALE,
          frame.tangent,
          0.0f,
          0.0f,
          math(graph, NODE_MATH_MULTIPLY, frame.uv_sign, frame.object_sign));
      /* Effect Scale blends with the smooth normal, above 1 it scales the slope. */
      const float scale = GetParameter(params, TfToken(layer + "Normal_scale"), 1.0f);
      const float slope = max(scale, 1.0f);
      const bool flipX = GetParameter(params, TfToken(layer + "Normal_flipX"), 0) != 0;
      const bool flipY = GetParameter(params, TfToken(layer + "Normal_flipY"), 0) != 0;
      ShaderOutput *normal = tangent_normal_map(
          graph,
          map,
          make_float3(flipX ? -slope : slope, flipY ? -slope : slope, 1.0f),
          tangent,
          frame.bitangent,
          frame.normal);
      if (scale < 1.0f) {
        ShaderOutput *smooth = vector_math(
            graph, NODE_VECTOR_MATH_SCALE, frame.normal, 0.0f, 0.0f, 1.0f - scale);
        normal = vector_math(
            graph,
            NODE_VECTOR_MATH_NORMALIZE,
            vector_math(graph, NODE_VECTOR_MATH_MULTIPLY_ADD, normal, scale, smooth),
            0.0f);
      }
      return normal;
    }
    ShaderOutput *map = image(graph,
                              params,
                              layer + bumpTexture,
                              layer + "Bump_colorSpace",
                              layer + "Bump_wrap",
                              "linear",
                              uv);
    if (!map) {
      return sourceNormal;
    }
    BumpNode *bump = graph->create_node<BumpNode>();
    bump->set_distance(GetParameter(params, TfToken(layer + bumpScale), 0.05f));
    if (sourceNormal) graph->connect(sourceNormal, bump->input("Normal"));
    graph->connect(channel(graph, map, GetParameter(params, TfToken(layer + "Bump_channel"), 0)),
                   bump->input("Height"));
    return bump->output("Normal");
  }

  /* Multiplies an input (its link or value) by `factor`. */
  static void multiply(ShaderGraph *graph, ShaderOutput *factor, ShaderInput *input)
  {
    ShaderOutput *link = input->link;
    ShaderNode *node = input->parent;
    if (input->type() == SocketType::FLOAT) {
      MathNode *math = graph->create_node<MathNode>();
      math->set_math_type(NODE_MATH_MULTIPLY);
      math->set_value1(node->get_float(input->socket_type));
      if (link) {
        graph->disconnect(input);
        graph->connect(link, math->input("Value1"));
      }
      graph->connect(factor, math->input("Value2"));
      graph->connect(math->output("Value"), input);
      return;
    }
    VectorMathNode *math = graph->create_node<VectorMathNode>();
    math->set_math_type(NODE_VECTOR_MATH_MULTIPLY);
    math->set_vector1(node->get_float3(input->socket_type));
    if (link) {
      graph->disconnect(input);
      graph->connect(link, math->input("Vector1"));
    }
    graph->connect(factor, math->input("Vector2"));
    graph->connect(math->output("Vector"), input);
  }
};

/* The Principled and Classic Shader's displacement, a VEX shader on the "vex" context's
 * displacement terminal. The VOP adds the offsets of its enabled displacements: the texture (along
 * the normal, (channel + Offset) x Effect Scale in object units, or a vector displacement), the
 * noise along the normal and the input displacement (the Principled Shader's disp / vdisp
 * values). Without any the Displacement node stays unlinked. */
class UsdToCyclesVexPrincipledDisplacement : public UsdToCyclesVexPrincipled {
 public:
  using UsdToCyclesVexPrincipled::UsdToCyclesVexPrincipled;
  bool connectionUsed(const TfToken &name, const HdMaterialNodeParameterContainerSchema &) const override
  { return name == "disp" || name == "vdisp"; }
  bool vectorConnection(const TfToken &name) const override { return name == "vdisp"; }

  void finalize(ShaderGraph *graph,
                ShaderNode *&node,
                const HdMaterialNodeParameterContainerSchema &params,
                const ConnectedInputs &connected) const override
  {
    vector<ShaderNode *> offsets;
    if (GetParameter(params, TfToken("dispTex_enable"), 0) != 0) {
      if (ShaderNode *texture = textureDisplacement(graph, params)) {
        offsets.push_back(texture);
      }
    }
    if (GetParameter(params, TfToken("dispNoise_enable"), 0) != 0) {
      if (ShaderNode *noise = noiseDisplacement(graph, params)) {
        offsets.push_back(noise);
      }
    }
    if (GetParameter(params, TfToken("dispInput_enable"), 0) != 0) {
      /* Preserve authored offsets and the supported connected scalar/vector expressions. */
      const float disp = GetParameter(params, TfToken("disp"), 0.0f);
      const GfVec3f vdisp = GetParameter(params, TfToken("vdisp"), GfVec3f(0.0f));
      if (disp != 0.0f || connected.count("disp")) {
        DisplacementNode *along = alongNormal(graph);
        along->set_height(disp);
        if (connected.count("disp")) graph->connect(connected.at("disp"), along->input("Height"));
        offsets.push_back(along);
      }
      if (vdisp != GfVec3f(0.0f) || connected.count("vdisp")) {
        CombineXYZNode *value = graph->create_node<CombineXYZNode>();
        value->set_x(vdisp[0]);
        value->set_y(vdisp[1]);
        value->set_z(vdisp[2]);
        offsets.push_back(vectorDisplacement(
            graph,
            GetParameter(params, TfToken("dispInput_vectorspace"), string("uvtangent")),
            "xyz",
            connected.count("vdisp") ? connected.at("vdisp") : value->output("Vector")));
      }
    }
    if (offsets.empty()) {
      return;
    }
    if (offsets.size() == 1) {
      node = offsets[0];
      return;
    }
    ShaderOutput *sum = offsets[0]->output("Displacement");
    for (size_t i = 1; i < offsets.size(); i++) {
      VectorMathNode *add = graph->create_node<VectorMathNode>();
      add->set_math_type(NODE_VECTOR_MATH_ADD);
      graph->connect(sum, add->input("Vector1"));
      graph->connect(offsets[i]->output("Displacement"), add->input("Vector2"));
      sum = add->output("Vector");
    }
    /* World space, midlevel 0 and scale 1 pass the sum through to the terminal. */
    VectorDisplacementNode *total = vectorDisplacement(graph, "world", "xyz");
    graph->connect(sum, total->input("Vector"));
    node = total;
  }

 private:
  /* An object space Displacement node with midlevel 0 and scale 1, like the VOP's
   * vop_displaceAlongNormal(): Karma 22 displaces in object space, so the offset scales with the
   * object (a box scaled 3x, disp 0.2: 0.6 world units in Karma 22.0.429). */
  static DisplacementNode *alongNormal(ShaderGraph *graph)
  {
    DisplacementNode *displacement = graph->create_node<DisplacementNode>();
    displacement->set_space(NODE_NORMAL_MAP_OBJECT);
    displacement->set_midlevel(0.0f);
    displacement->set_scale(1.0f);
    return displacement;
  }

  /* A Vector Displacement node in the VOP's Vector Space (uvtangent, object, world) with midlevel
   * 0 and scale 1. In UV tangent space the VOP's X, Y, Z run along the U tangent, the V tangent
   * and the normal, Cycles' X, Y, Z along the tangent, the normal and the bitangent: Y and Z swap,
   * and X is flipped. Channel Order XZY swaps Y and Z first. shortcut: X flip as tested on
   * mirrored UVs, normal maps flip only there; in tangent space Cycles scales the offset with the
   * object, the VOP does not. */
  static VectorDisplacementNode *vectorDisplacement(ShaderGraph *graph,
                                                    const string &space,
                                                    const string &order,
                                                    ShaderOutput *value = nullptr)
  {
    VectorDisplacementNode *displacement = graph->create_node<VectorDisplacementNode>();
    const bool tangent = space != "object" && space != "world";
    displacement->set_space(tangent           ? NODE_NORMAL_MAP_TANGENT :
                            space == "object" ? NODE_NORMAL_MAP_OBJECT :
                                                NODE_NORMAL_MAP_WORLD);
    displacement->set_midlevel(0.0f);
    displacement->set_scale(1.0f);
    if (!value) {
      return displacement;
    }
    const bool swap = tangent != (order == "xzy");
    if (swap || tangent) {
      SeparateXYZNode *separate = graph->create_node<SeparateXYZNode>();
      graph->connect(value, separate->input("Vector"));
      CombineXYZNode *combine = graph->create_node<CombineXYZNode>();
      if (tangent) {
        MathNode *flip = graph->create_node<MathNode>();
        flip->set_math_type(NODE_MATH_MULTIPLY);
        flip->set_value2(-1.0f);
        graph->connect(separate->output("X"), flip->input("Value1"));
        graph->connect(flip->output("Value"), combine->input("X"));
      }
      else {
        graph->connect(separate->output("X"), combine->input("X"));
      }
      graph->connect(separate->output(swap ? "Z" : "Y"), combine->input("Y"));
      graph->connect(separate->output(swap ? "Y" : "Z"), combine->input("Z"));
      value = combine->output("Vector");
    }
    graph->connect(value, displacement->input("Vector"));
    return displacement;
  }

  /* Texture displacement: along the normal or a Vector Displacement (no Offset). */
  static ShaderNode *textureDisplacement(ShaderGraph *graph,
                                         const HdMaterialNodeParameterContainerSchema &params)
  {
    const string type = GetParameter(params, TfToken("dispTex_type"), string("disp"));
    if (type != "disp" && type != "vectordisp") {
      throw std::runtime_error("Unsupported VEX shader texture displacement type '" + type + "'");
    }
    ShaderOutput *map = image(graph,
                              params,
                              "dispTex_texture",
                              "dispTex_colorSpace",
                              "dispTex_wrap",
                              "linear",
                              uvTransform(graph, params));
    if (!map) {
      return nullptr;
    }
    const float scale = GetParameter(params, TfToken("dispTex_scale"), 0.05f);
    if (type == "vectordisp") {
      VectorDisplacementNode *displacement = vectorDisplacement(
          graph,
          GetParameter(params, TfToken("dispTex_vectorSpace"), string("uvtangent")),
          GetParameter(params, TfToken("dispTex_channelOrder"), string("xyz")),
          map);
      displacement->set_scale(scale);
      return displacement;
    }
    DisplacementNode *displacement = alongNormal(graph);
    displacement->set_midlevel(-GetParameter(params, TfToken("dispTex_offset"), -0.5f));
    displacement->set_scale(scale);
    graph->connect(channel(graph, map, GetParameter(params, TfToken("dispTex_channel"), 0)),
                   displacement->input("Height"));
    return displacement;
  }

  /* Noise displacement along the normal: Type at the object space position x Frequency - Offset
   * (the VOP's rest position), Turbulence octaves of halving size whose amplitude falls by
   * Roughness, times Amplitude, to the power of Attenuation. Perlin and Simplex (the VOP's sums
   * of noise() / xnoise() octaves), Original Perlin and Sparse Convolution (VEX's onoise() and
   * snoise(), octaves averaged) become Cycles' fBM Noise Texture (signed, not normalized:
   * S = sum of Roughness^i x noise_i); Alligator (anoise(), sparse bumps, octaves averaged)
   * becomes a fractal Voronoi F1 distance, high near the cell points. Each is mapped linearly to
   * the mean and standard deviation of the VEX noise per octave (sampled at 200k points in
   * hython, Cycles' from its noise code, s69 vexnoise). VEX's octaves correlate (about 0.5 between
   * neighbours), Cycles' do not: the deviation of the sum is scaled up to match.
   * shortcut: the object space position, not the rest primvar; Cycles' Perlin and Voronoi are
   * not VEX's noises, only their statistics match (VEX's builtins weight octaves differently at
   * Roughness far from 0.5). */
  static ShaderNode *noiseDisplacement(ShaderGraph *graph,
                                       const HdMaterialNodeParameterContainerSchema &params)
  {
    const string type = GetParameter(params, TfToken("dispNoise_type"), string("xnoise"));
    const GfVec3f freq = GetParameter(params, TfToken("dispNoise_freq"), GfVec3f(10.0f));
    const GfVec3f offset = GetParameter(params, TfToken("dispNoise_offset"), GfVec3f(0.0f));
    const float amp = GetParameter(params, TfToken("dispNoise_amp"), 1.0f);
    const float rough = GetParameter(params, TfToken("dispNoise_rough"), 0.5f);
    const float atten = GetParameter(params, TfToken("dispNoise_atten"), 1.0f);
    const int turb = GetParameter(params, TfToken("dispNoise_turb"), 5);
    if (turb < 1 || amp == 0.0f) {
      return nullptr;
    }

    VectorMathNode *position = graph->create_node<VectorMathNode>();
    position->set_math_type(NODE_VECTOR_MATH_MULTIPLY_ADD);
    graph->connect(graph->create_node<TextureCoordinateNode>()->output("Object"),
                   position->input("Vector1"));
    position->set_vector2(make_float3(freq[0], freq[1], freq[2]));
    position->set_vector3(-make_float3(offset[0], offset[1], offset[2]));

    /* The sum of the octave amplitudes M (the offset of the 0..1 noises, the builtins' average)
     * and the deviation of a sum of octaves correlated by 0.5^distance relative to independent
     * ones. */
    float octaves = 0.0f;
    float independent = 0.0f;
    float correlated = 0.0f;
    for (int i = 0; i < turb; i++) {
      octaves += powf(rough, float(i));
      independent += powf(rough, 2.0f * i);
      for (int j = 0; j < turb; j++) {
        correlated += powf(rough, float(i + j)) * powf(0.5f, float(std::abs(i - j)));
      }
    }
    const float spread = sqrtf(correlated / std::max(independent, 1e-12f));
    /* Per octave: Cycles' signed Perlin has a deviation of 0.2655 around 0, its Voronoi F1
     * distance 0.1727 around 0.5203; VEX's noise() 0.1001 around 0.5, xnoise() 0.126 around 0.5,
     * onoise() 0.2044 around 0, snoise() 0.2561 around 0.029, anoise() 0.1167 around 0.133. */
    const float perlin = 0.2655f;
    /* noise = scale x S + bias. VEX's own onoise(), snoise() and anoise() attenuate before the
     * VOP multiplies by Amplitude, the VOP's Perlin and Simplex functions after. */
    const bool builtin = type == "onoise" || type == "snoise" || type == "anoise";
    const float gain = builtin ? 1.0f / octaves : amp;
    float scale = gain;
    float bias = 0.0f;
    ShaderOutput *sum;
    if (type == "anoise") {
      VoronoiTextureNode *voronoi = graph->create_node<VoronoiTextureNode>();
      voronoi->set_dimensions(3);
      voronoi->set_feature(NODE_VORONOI_F1);
      voronoi->set_metric(NODE_VORONOI_EUCLIDEAN);
      voronoi->set_use_normalize(false);
      voronoi->set_scale(1.0f);
      voronoi->set_detail(float(turb - 1));
      voronoi->set_roughness(rough);
      voronoi->set_lacunarity(2.0f);
      graph->connect(position->output("Vector"), voronoi->input("Vector"));
      sum = voronoi->output("Distance");
      /* 0.133 + 0.1167 / 0.1727 x (0.5203 - distance) per octave, averaged. */
      const float slope = 0.1167f / 0.1727f * spread;
      scale = -slope * gain;
      bias = 0.133f + slope * 0.5203f;
    }
    else {
      NoiseTextureNode *noise = graph->create_node<NoiseTextureNode>();
      noise->set_dimensions(3);
      noise->set_type(NODE_NOISE_FBM);
      noise->set_use_normalize(false);
      noise->set_scale(1.0f);
      noise->set_detail(float(turb - 1));
      noise->set_roughness(rough);
      noise->set_lacunarity(2.0f);
      noise->set_distortion(0.0f);
      graph->connect(position->output("Vector"), noise->input("Vector"));
      sum = noise->output("Fac");
      if (type == "xnoise" || type == "correctnoise") {
        /* amp x sum of Roughness^i x 0.5 (xnoise_i - 0.5). */
        scale = 0.5f * 0.126f / perlin * spread * gain;
      }
      else if (type == "snoise") {
        scale = 0.2561f / perlin * spread * gain;
        bias = 0.029f;
      }
      else if (type == "onoise") {
        scale = 0.2044f / perlin * spread * gain;
      }
      else {
        /* Perlin: amp x sum of Roughness^i x noise_i. */
        scale = 0.1001f / perlin * spread * gain;
        bias = 0.5f * gain * octaves;
      }
    }
    MathNode *height = graph->create_node<MathNode>();
    height->set_math_type(NODE_MATH_MULTIPLY_ADD);
    height->set_value2(scale);
    height->set_value3(bias);
    /* anoise() is 0..1: no negative tail (Attenuation would zero it). */
    height->set_use_clamp(type == "anoise");
    graph->connect(sum, height->input("Value1"));
    ShaderOutput *value = height->output("Value");
    if (atten != 1.0f) {
      MathNode *power = graph->create_node<MathNode>();
      power->set_math_type(NODE_MATH_POWER);
      power->set_value2(atten);
      graph->connect(value, power->input("Value1"));
      value = power->output("Value");
    }
    DisplacementNode *displacement = alongNormal(graph);
    displacement->set_scale(builtin ? amp : 1.0f);
    graph->connect(value, displacement->input("Height"));
    return displacement;
  }
};

/* Houdini's Classic Shader VOP (Mantra's layered surface model) as a Principled BSDF, like the
 * Principled Shader above. In the VOP the layers add up: diffuse and refraction weighted by the
 * transmittance of the base reflection (IOR = Inside IOR / Outside IOR), the reflection, the coat
 * reflection (without darkening the base) and the subsurface; Conserve Energy then scales the sum
 * down to an albedo of 1. Diffuse, subsurface and refraction share Cycles' Base Color. */
class UsdToCyclesVexClassic : public UsdToCyclesVexPrincipled {
 public:
  using UsdToCyclesVexPrincipled::UsdToCyclesVexPrincipled;
  bool vectorConnection(const TfToken &name) const override
  {
    static const std::set<std::string> names = {"diff_color", "refr_colorBaseColor", "sss_color", "sss_diffColor",
        "spec_color", "emission_color", "opacity_color", "baseN", "coatN"};
    return names.count(name.GetString()) != 0;
  }
  bool connectionUsed(const TfToken &name, const HdMaterialNodeParameterContainerSchema &) const override
  {
    static const std::set<std::string> names = {"diff_color", "diff_int", "diff_min", "diff_rough", "ior_in", "ior_out",
        "refr_colorBaseColor", "refr_int", "refr_min", "refr_rough", "sss_int", "sss_color", "sss_dist", "sss_phase",
        "sss_albedoint", "sss_diffColor", "spec_int", "spec_min", "spec_color", "spec_rough", "spec_aniso",
        "spec_anisodir", "spec_metallic", "emission_color", "emit_int", "opacity_color", "opac_int", "baseN", "coatN"};
    return names.count(name.GetString()) != 0;
  }

  void finalize(ShaderGraph *graph,
                ShaderNode *&node,
                const HdMaterialNodeParameterContainerSchema &params,
                const ConnectedInputs &connected) const override
  {
    PrincipledBsdfNode *bsdf = static_cast<PrincipledBsdfNode *>(node);
    const auto value = [&](const string &name, const float fallback) {
      return GetParameter(params, TfToken(name), fallback);
    };
    const auto color = [&](const string &name, const float fallback) {
      const GfVec3f c = GetParameter(params, TfToken(name), GfVec3f(fallback));
      return make_float3(c[0], c[1], c[2]);
    };
    const auto flag = [&](const string &name, const int fallback) {
      return GetParameter(params, TfToken(name), fallback) != 0;
    };
    const auto lum = [](const float3 c) {
      return dot(max(c, zero_float3()), make_float3(0.2126f, 0.7152f, 0.0722f));
    };

    const float ior = value("ior_in", 1.33f) / std::max(value("ior_out", 1.0f), 1e-4f);
    const bool reflEnable = flag("refl_enable", 1);
    /* Diffuse and Refraction Minimum: Karma weights them by lerp(1 - F, 1, Minimum) for the base
     * reflection's Fresnel F, Cycles always by about 1 - F, so Minimum gives some of it back with
     * the average Fresnel of the IOR (Kulla and Conty's fit).
     * shortcut: the average F, not per angle; use a Fresnel node if Karma renders show the
     * angle. Subsurface Minimum only weights the subsurface diffuse, which is not translated. */
    const float eta = std::max(ior, 1.0f / std::max(ior, 1e-4f));
    const float fresnel = reflEnable ? (eta - 1.0f) / (4.08567f + 1.00071f * eta) : 0.0f;
    const auto minimum = [&](const char *name) {
      return 1.0f / (1.0f - std::clamp(value(name, 0.0f), 0.0f, 1.0f) * fresnel);
    };
    /* Karma's Phong lobe of exponent 2 / r^2 - 2 around the mirror direction is about a Blinn
     * lobe of 4x that exponent, a GGX of alpha^2 = r^2 / (4 - 3 r^2); the Cone angle is that
     * Phong lobe's half width; Blinn's exponent gives GGX's alpha = r^2.
     * shortcut: matched lobe widths, not shapes, and a roughness texture scales the mapped
     * value; fit per model if Karma renders differ. */
    const auto roughness = [&](const char *model, const char *fallback, const float r) {
      const string name = GetParameter(params, TfToken(model), string(fallback));
      const float r2 = sqr(std::clamp(r, 0.0f, 1.0f));
      return name == "phong" || name == "cone" ? std::pow(r2 / (4.0f - 3.0f * r2), 0.25f) : r;
    };

    const float3 diffColor = (flag("diff_colorUseBaseColor", 1) ? color("diff_color", 0.2f) :
                                                                   one_float3()) *
                             value("diff_int", 1.0f);
    const float3 diffuse = flag("diff_enable", 1) ? diffColor * minimum("diff_min") :
                                                    zero_float3();
    const bool refrEnable = flag("refr_enable", 0);
    const float3 refraction = refrEnable ? color("refr_colorBaseColor", 1.0f) *
                                               value("refr_int", 1.0f) * minimum("refr_min") :
                                           zero_float3();
    /* Physically Based (point cloud) subsurface is Mantra's only: no subsurface lobe. */
    const string sssModel = GetParameter(params, TfToken("sss_model"), string("approxsss"));
    const bool sssEnable = flag("sss_enable", 0);
    const float sss = sssEnable && sssModel != "physicalsss" ?
                          std::clamp(value("sss_int", 1.0f), 0.0f, 1.0f) :
                          0.0f;
    /* Conserve Energy: the albedo counts diffuse and refraction (and with subsurface on a diffuse
     * of Subsurface Diffuse Color x Amount), not the subsurface lobe.
     * shortcut: the reflection and textures are not counted. */
    const float sssDiffuse = sssEnable ? value("sss_albedoint", 0.5f) *
                                             lum(color("sss_diffColor", 1.0f)) :
                                         0.0f;
    const float albedo = lum(diffuse) * (1.0f - sss) + lum(refraction) + sssDiffuse;
    const float scale = flag("conserveenergy", 1) ? 1.0f / std::max(albedo, 1.0f) : 1.0f;
    /* Karma's rough diffuse is darker than Cycles' (see the Principled Shader), the subsurface
     * albedo is the diffuse color (even with diffuse off). */
    const float rough = value("diff_rough", 0.0f);
    const float3 surface = interp(diffuse / (1.0f + 0.345f * std::clamp(rough, 0.0f, 1.0f)),
                                  diffColor,
                                  sss);
    const float3 base = (surface + refraction) * scale;
    bsdf->set_base_color(base);
    bsdf->set_diffuse_roughness(rough);
    bsdf->set_subsurface_weight(sss);
    bsdf->set_subsurface_radius(color("sss_color", 1.0f));
    bsdf->set_subsurface_scale(value("sss_dist", 0.1f));
    bsdf->set_subsurface_anisotropy(value("sss_phase", 0.0f));
    /* The refraction's part of the Base Color.
     * shortcut: diffuse and refraction share its hue, and either texture tints both. */
    const float transmission = lum(refraction) > 0.0f ?
                                   lum(refraction) / lum(surface + refraction) :
                                   0.0f;
    bsdf->set_transmission_weight(transmission);
    /* shortcut: the Diffuse refraction model (a translucency) is the roughest refraction. */
    const string refrModel = GetParameter(params, TfToken("refr_model"), string("phong"));
    bsdf->set_transmission_roughness(
        refrModel == "diffuse" ? 1.0f :
                                 roughness("refr_model", "phong", value("refr_rough", 0.0f)));
    bsdf->set_thin_wall(flag("refr_thin", 0));
    bsdf->set_ior(ior);
    /* Karma disperses the GGX refraction only. */
    if (refrModel == "ggx") {
      dispersion(bsdf, value("refr_disp", 0.0f));
    }

    /* Base reflection: Intensity scales the reflectance like the IOR Level from 0.5, Color
     * tints it, Minimum raises the Fresnel reflectance F to lerp(F, 1, Minimum) (here at normal
     * incidence). shortcut: Reflect Lights / Objects and separate object reflection parameters
     * are ignored. */
    const float f0 = std::max(sqr((ior - 1.0f) / (ior + 1.0f)), 1e-4f);
    const float specMin = std::clamp(value("spec_min", 0.0f), 0.0f, 1.0f);
    bsdf->set_specular_ior_level(
        reflEnable ? 0.5f * value("spec_int", 1.0f) * (1.0f + specMin * (1.0f / f0 - 1.0f)) :
                     0.0f);
    bsdf->set_specular_tint(color("spec_color", 1.0f));
    bsdf->set_roughness(roughness("spec_model", "ggx", value("spec_rough", 0.3f)));
    /* A negative anisotropy swaps the tangents: 90 degrees. */
    const float aniso = value("spec_aniso", 0.0f);
    bsdf->set_anisotropic(fabsf(aniso));
    bsdf->set_anisotropic_rotation(0.5f * value("spec_anisodir", 0.0f) +
                                   (aniso < 0.0f ? 0.25f : 0.0f));
    const float metallic = reflEnable ? value("spec_metallic", 0.0f) : 0.0f;
    bsdf->set_metallic(metallic);

    if (flag("emit_enable", 0)) {
      bsdf->set_emission_color(color("emission_color", 1.0f));
      bsdf->set_emission_strength(value("emit_int", 1.0f));
    }

    const float3 opacity = color("opacity_color", 1.0f) * value("opac_int", 1.0f);
    bsdf->set_alpha(average(opacity));
    if (!connected.empty()) connectedClassic(graph, bsdf, params, connected);
    uvTangent(graph, bsdf);

    /* Textures multiply their parameter: color ones with Tint Intensity, mono ones by Channel. */
    const auto map = [&](const string &use,
                         const string &file,
                         const string &colorspace,
                         const string &wrap,
                         const string &intensityOrChannel,
                         const bool mono,
                         ShaderInput *input) -> ShaderOutput * {
      if (!flag(use, 0)) {
        return nullptr;
      }
      ShaderOutput *tex = image(
          graph, params, file, colorspace, wrap, mono ? "linear" : "auto", nullptr);
      if (!tex) {
        return nullptr;
      }
      multiply(graph,
               mono ? channel(graph, tex, GetParameter(params, TfToken(intensityOrChannel), 0)) :
                      intensity(graph, tex, value(intensityOrChannel, 1.0f)),
               input);
      return tex;
    };
    /* Most are named <prefix>UseTexture, <prefix>Texture, ... (<suffix> 2 for the coat). */
    const auto layerMap = [&](const string &prefix,
                              const bool mono,
                              ShaderInput *input,
                              const string &suffix = string()) {
      return map(prefix + "UseTexture" + suffix,
                 prefix + "Texture" + suffix,
                 prefix + "TextureColorSpace" + suffix,
                 prefix + "TextureWrap" + suffix,
                 prefix + (mono ? "MonoChannel" : "TextureIntensity") + suffix,
                 mono,
                 input);
    };
    ShaderOutput *diffMap = layerMap("diff_color", false, bsdf->input("Base Color"));
    layerMap("refr_color", false, bsdf->input("Base Color"));
    layerMap("refr_mask", true, bsdf->input("Base Color"));
    layerMap("sss_color", false, bsdf->input("Subsurface Radius"));
    layerMap("refl_color", false, bsdf->input("Specular Tint"));
    layerMap("refl_mask", true, bsdf->input("Specular Tint"));
    layerMap("refl_rough", true, bsdf->input("Roughness"));
    layerMap("refr_rough", true, bsdf->input("Transmission Roughness"));
    map("emission_useTexture",
        "emission_texture",
        "emission_textureColorSpace",
        "emission_textureWrap",
        "emission_textureIntensity",
        false,
        bsdf->input("Emission Color"));
    map("opacity_colorUseTexture",
        "opacity_colorTexture",
        "textureSourceColorSpace",
        "opacity_colorTextureWrap",
        "opacity_colorTextureIntensity",
        false,
        bsdf->input("Alpha"));
    if (diffMap && flag("diff_enable", 1) && flag("diff_colorTextureUseAlpha", 0)) {
      multiply(graph, diffMap->parent->output("Alpha"), bsdf->input("Alpha"));
    }

    /* Use Point Color: displayColor tints the diffuse color, Use Point Alpha: displayOpacity
     * scales the opacity, 1 without them. */
    if (flag("diff_colorUsePointColor", 1)) {
      AttributeNode *cd = graph->create_node<AttributeNode>();
      cd->set_attribute(ustring(HdTokens->displayColor.GetString()));
      cd->set_missing(one_float3());
      multiply(graph, cd->output("Color"), bsdf->input("Base Color"));
    }
    if (flag("usePointAlpha", 1)) {
      AttributeNode *alpha = graph->create_node<AttributeNode>();
      alpha->set_attribute(ustring(HdTokens->displayOpacity.GetString()));
      alpha->set_missing(one_float3());
      multiply(graph, alpha->output("Fac"), bsdf->input("Alpha"));
    }

    /* Metallic reflection: the reflectance at normal incidence is the reflection color, Metallic
     * Edge Tint the color at grazing angles (Cycles' metallic Base Color and Specular Tint).
     * shortcut: Cycles' metal has no diffuse under it, and Intensity does not scale it. */
    ShaderOutput *metallicMap = layerMap("refl_metallic", true, bsdf->input("Metallic"));
    if (metallic > 0.0f || metallicMap || connected.count("spec_metallic")) {
      ShaderInput *fac = bsdf->input("Metallic");
      MixNode *edge = graph->create_node<MixNode>();
      edge->set_color2(color("spec_edgetint", 1.0f));
      layerMap("refl_edgeTint", false, edge->input("Color2"));
      copy(graph, fac, edge->input("Fac"));
      copy(graph, bsdf->input("Specular Tint"), edge->input("Color1"));
      MixNode *metal = graph->create_node<MixNode>();
      copy(graph, fac, metal->input("Fac"));
      copy(graph, bsdf->input("Base Color"), metal->input("Color1"));
      copy(graph, bsdf->input("Specular Tint"), metal->input("Color2"));
      graph->disconnect(bsdf->input("Base Color"));
      graph->connect(metal->output("Color"), bsdf->input("Base Color"));
      graph->disconnect(bsdf->input("Specular Tint"));
      graph->connect(edge->output("Color"), bsdf->input("Specular Tint"));
    }

    /* The base normal or bump map, also of the coat unless it has its own. */
    ShaderOutput *baseNormal = bumpOrNormal(
        graph, params, "base", false, nullptr, "Bump_texture", "Bump_scale",
        connected.count("baseN") ? connected.at("baseN") : nullptr);
    ShaderOutput *coatNormal = flag("separateCoatNormals", 0) ?
                                   bumpOrNormal(graph,
                                                params,
                                                "coat",
                                                true,
                                                nullptr,
                                                "Bump_texture",
                                                "Bump_scale",
                                                connected.count("coatN") ? connected.at("coatN") : nullptr) :
                                   baseNormal;
    if (connected.count("coatN") && !flag("separateCoatNormals", 0))
      coatNormal = vector_math(graph, NODE_VECTOR_MATH_NORMALIZE, connected.at("coatN"), 0.0f);
    if (baseNormal) {
      graph->connect(baseNormal, bsdf->input("Normal"));
    }

    if (flag("emit_enable", 0) && !flag("emit_illum", 1)) {
      multiply(graph,
               graph->create_node<LightPathNode>()->output("Is Camera Ray"),
               bsdf->input("Emission Strength"));
    }

    /* Opacity Falloff: Parallel Opacity where the view is along the normal, Perp Opacity at
     * grazing angles: lerp(perp, para, |N.I| ^ (1 / Rolloff)), as in the VOP. */
    if (flag("opac_falloff", 0)) {
      MathNode *cosine = graph->create_node<MathNode>();
      cosine->set_math_type(NODE_MATH_SUBTRACT);
      cosine->set_value1(1.0f);
      graph->connect(graph->create_node<LayerWeightNode>()->output("Facing"),
                     cosine->input("Value2"));
      MathNode *power = graph->create_node<MathNode>();
      power->set_math_type(NODE_MATH_POWER);
      power->set_value2(1.0f / std::max(value("opac_rolloff", 1.0f), 1e-4f));
      graph->connect(cosine->output("Value"), power->input("Value1"));
      MathNode *falloff = graph->create_node<MathNode>();
      falloff->set_math_type(NODE_MATH_MULTIPLY_ADD);
      const float perp = value("opac_perp", 1.0f);
      falloff->set_value2(value("opac_para", 0.0f) - perp);
      falloff->set_value3(perp);
      graph->connect(power->output("Value"), falloff->input("Value1"));
      multiply(graph, falloff->output("Value"), bsdf->input("Alpha"));
    }

    if (refrEnable) {
      absorption(graph, color("refr_transcolor", 1.0f), value("refr_transdist", 0.1f));
    }

    /* Coat reflection: added over the rest without darkening it, a GGX reflection of the same
     * IOR weighted by its Fresnel F raised to lerp(F, 1, Minimum), Intensity, Color and the
     * opacity. Cycles' coat would darken the base and cannot be colored: a Glossy BSDF added to
     * the Principled BSDF. shortcut: the Fresnel of the shading normal, not per microfacet;
     * fine for the usual smooth coats, a microfacet Fresnel would need a kernel closure. */
    if (flag("refl_enable2", 0)) {
      GlossyBsdfNode *coat = graph->create_node<GlossyBsdfNode>();
      coat->set_distribution(CLOSURE_BSDF_MICROFACET_GGX_ID);
      coat->set_roughness(roughness("spec_model2", "ggx", value("spec_rough2", 0.0f)));
      ShaderInput *alpha = bsdf->input("Alpha");
      coat->set_color(color("spec_color2", 1.0f) * value("spec_int2", 1.0f) *
                      (alpha->link ? 1.0f : bsdf->get_alpha()));
      layerMap("refl_rough", true, coat->input("Roughness"), "2");
      layerMap("refl_color", false, coat->input("Color"), "2");
      FresnelNode *fresnelNode = graph->create_node<FresnelNode>();
      fresnelNode->set_IOR(ior);
      if (bsdf->input("IOR")->link) graph->connect(bsdf->input("IOR")->link, fresnelNode->input("IOR"));
      const float coatMin = std::clamp(value("spec_min2", 0.0f), 0.0f, 1.0f);
      MathNode *raised = graph->create_node<MathNode>();
      raised->set_math_type(NODE_MATH_MULTIPLY_ADD);
      raised->set_value2(1.0f - coatMin);
      raised->set_value3(coatMin);
      graph->connect(fresnelNode->output("Fac"), raised->input("Value1"));
      multiply(graph, raised->output("Value"), coat->input("Color"));
      if (alpha->link) {
        multiply(graph, alpha->link, coat->input("Color"));
      }
      if (coatNormal) {
        graph->connect(coatNormal, coat->input("Normal"));
        graph->connect(coatNormal, fresnelNode->input("Normal"));
      }
      AddClosureNode *add = graph->create_node<AddClosureNode>();
      graph->connect(bsdf->output("BSDF"), add->input("Closure1"));
      graph->connect(coat->output("BSDF"), add->input("Closure2"));
      node = add;
    }
  }

 private:
  static void connectedClassic(ShaderGraph *graph, PrincipledBsdfNode *bsdf,
      const HdMaterialNodeParameterContainerSchema &params, const ConnectedInputs &connected)
  {
    VexExpressions e(graph, params, connected);
    const auto flag = [&](const char *name, int fallback) { return GetParameter(params, TfToken(name), fallback) != 0; };
    const Value ior = e.div(e.scalar("ior_in", 1.33f), e.op(NODE_MATH_MAXIMUM, e.scalar("ior_out", 1.0f), 1e-4f));
    const bool reflection = flag("refl_enable", 1), refraction = flag("refr_enable", 0), sssEnabled = flag("sss_enable", 0);
    const Value eta = e.op(NODE_MATH_MAXIMUM, ior, e.div(1.0f, e.op(NODE_MATH_MAXIMUM, ior, 1e-4f)));
    const Value fresnel = reflection ? e.div(e.sub(eta, 1.0f), e.add(4.08567f, e.mul(1.00071f, eta))) : Value(0.0f);
    const auto minimum = [&](const char *name) { return e.div(1.0f, e.sub(1.0f, e.mul(e.clamp(e.scalar(name, 0.0f)), fresnel))); };
    const Value diffColor = e.tint(flag("diff_colorUseBaseColor", 1) ? e.color("diff_color", 0.2f) : Value(1.0f), e.scalar("diff_int", 1.0f));
    const Value diffuse = flag("diff_enable", 1) ? e.tint(diffColor, minimum("diff_min")) : Value(0.0f);
    const Value refracted = refraction ? e.tint(e.color("refr_colorBaseColor", 1.0f), e.mul(e.scalar("refr_int", 1.0f), minimum("refr_min"))) : Value(0.0f);
    const Value sss = sssEnabled && GetParameter(params, TfToken("sss_model"), string("approxsss")) != "physicalsss" ? e.clamp(e.scalar("sss_int", 1.0f)) : Value(0.0f);
    const Value sssDiffuse = sssEnabled ? e.mul(e.scalar("sss_albedoint", 0.5f), e.luminance(e.vec(NODE_VECTOR_MATH_MAXIMUM, e.color("sss_diffColor", 1.0f), 0.0f))) : Value(0.0f);
    const Value albedo = e.add(e.add(e.mul(e.luminance(e.vec(NODE_VECTOR_MATH_MAXIMUM, diffuse, 0.0f)), e.sub(1.0f, sss)), e.luminance(e.vec(NODE_VECTOR_MATH_MAXIMUM, refracted, 0.0f))), sssDiffuse);
    const Value scale = flag("conserveenergy", 1) ? e.div(1.0f, e.op(NODE_MATH_MAXIMUM, albedo, 1.0f)) : Value(1.0f);
    const Value rough = e.scalar("diff_rough", 0.0f);
    const Value surface = e.blend(e.tint(diffuse, e.div(1.0f, e.add(1.0f, e.mul(0.345f, e.clamp(rough))))), diffColor, sss);
    const Value sum = e.vec(NODE_VECTOR_MATH_ADD, surface, refracted);
    e.set(bsdf, "Base Color", e.tint(sum, scale)); e.set(bsdf, "Diffuse Roughness", rough);
    e.set(bsdf, "Subsurface Weight", sss); e.set(bsdf, "Subsurface Radius", e.color("sss_color", 1.0f));
    e.set(bsdf, "Subsurface Scale", e.scalar("sss_dist", 0.1f)); e.set(bsdf, "Subsurface Anisotropy", e.scalar("sss_phase", 0.0f));
    e.set(bsdf, "Transmission Weight", e.div(e.luminance(refracted), e.luminance(sum)));
    const auto roughness = [&](const char *name, const char *model, const char *fallback, float defaultRough) -> Value {
      const Value r = e.scalar(name, defaultRough);
      const string selected = GetParameter(params, TfToken(model), string(fallback));
      if (selected != "phong" && selected != "cone") return r;
      const Value r2 = e.op(NODE_MATH_POWER, e.clamp(r), 2.0f);
      return e.op(NODE_MATH_POWER, e.div(r2, e.sub(4.0f, e.mul(3.0f, r2))), 0.25f);
    };
    e.set(bsdf, "Transmission Roughness", GetParameter(params, TfToken("refr_model"), string("phong")) == "diffuse" ? Value(1.0f) : roughness("refr_rough", "refr_model", "phong", 0.0f));
    e.set(bsdf, "IOR", ior);
    const Value f0 = e.op(NODE_MATH_MAXIMUM, e.op(NODE_MATH_POWER, e.div(e.sub(ior, 1.0f), e.add(ior, 1.0f)), 2.0f), 1e-4f);
    e.set(bsdf, "Specular IOR Level", reflection ? e.mul(e.mul(0.5f, e.scalar("spec_int", 1.0f)), e.add(1.0f, e.mul(e.clamp(e.scalar("spec_min", 0.0f)), e.sub(e.div(1.0f, f0), 1.0f)))) : Value(0.0f));
    e.set(bsdf, "Specular Tint", e.color("spec_color", 1.0f)); e.set(bsdf, "Roughness", roughness("spec_rough", "spec_model", "ggx", 0.3f));
    const Value aniso = e.scalar("spec_aniso", 0.0f);
    e.set(bsdf, "Anisotropic", e.op(NODE_MATH_ABSOLUTE, aniso));
    e.set(bsdf, "Anisotropic Rotation", e.add(e.mul(0.5f, e.scalar("spec_anisodir", 0.0f)), e.mul(0.25f, e.op(NODE_MATH_LESS_THAN, aniso, 0.0f))));
    e.set(bsdf, "Metallic", reflection ? e.scalar("spec_metallic", 0.0f) : Value(0.0f));
    if (flag("emit_enable", 0)) { e.set(bsdf, "Emission Color", e.color("emission_color", 1.0f)); e.set(bsdf, "Emission Strength", e.scalar("emit_int", 1.0f)); }
    const Value opacity = e.tint(e.color("opacity_color", 1.0f), e.scalar("opac_int", 1.0f));
    e.set(bsdf, "Alpha", vector_math(graph, NODE_VECTOR_MATH_DOT_PRODUCT, opacity, make_float3(1.0f / 3.0f), 0.0f, 1.0f, "Value"));
  }

  /* Copies an input's link or value to another input. */
  static void copy(ShaderGraph *graph, ShaderInput *from, ShaderInput *to)
  {
    if (from->link) {
      graph->connect(from->link, to);
    }
    else if (from->type() == SocketType::FLOAT) {
      to->parent->set(to->socket_type, from->parent->get_float(from->socket_type));
    }
    else {
      to->parent->set(to->socket_type, from->parent->get_float3(from->socket_type));
    }
  }
};

enum class HoudiniShaderKind { None, Hair, Principled, Classic, Displacement };

HoudiniShaderKind ShaderKind(const HdMaterialNodeSchema &node, bool displacement)
{
  const std::string id = node.GetNodeIdentifier() ?
      node.GetNodeIdentifier()->GetTypedValue(0.0f).GetString() : std::string();
  const std::string source = GetVexSourceAsset(node.GetNodeTypeInfo());
  if (source.starts_with(kVexPrincipledDisplacement) || source.starts_with(kVexClassicDisplacement))
    return HoudiniShaderKind::Displacement;
  if (IsVexPrincipledShader(source) || id == "principledshader::2.0" || id == "vex_principled")
    return displacement ? HoudiniShaderKind::Displacement : HoudiniShaderKind::Principled;
  if (IsVexClassicShader(source) || id == "classicshader")
    return displacement ? HoudiniShaderKind::Displacement : HoudiniShaderKind::Classic;
  if (id == "kma_hair" || id == "kma_hair_surface") return HoudiniShaderKind::Hair;
  return HoudiniShaderKind::None;
}

const HoudiniShaderMapping &Mapping(HoudiniShaderKind kind)
{
  static const UsdToCyclesKarmaHair hair{"principled_hair_bsdf", {
      {TfToken("baseColor"), ustring("tint")}, {TfToken("base_color"), ustring("tint")},
      {TfToken("melanin"), ustring("melanin")}, {TfToken("melaninRedness"), ustring("melanin_redness")},
      {TfToken("melaninRandomize"), ustring("random_color")}, {TfToken("shift"), ustring("offset")},
      {TfToken("ior"), ustring("ior")}, {TfToken("roughness"), ustring("roughness")},
      {TfToken("roughnessAzimuthal"), ustring("radial_roughness")},
      {TfToken("roughnessRandomize"), ustring("random_roughness")}, {TfToken("coat"), ustring("coat")},
      {TfToken("roughness_ttscale"), ustring("tt_roughness_scale")},
      {TfToken("roughness_trtscale"), ustring("trt_roughness_scale")},
      {TfToken("hairID"), ustring("random")}}};
  static const UsdToCyclesVexPrincipled principled{"principled_bsdf", {}};
  static const UsdToCyclesVexClassic classic{"principled_bsdf", {}};
  static const UsdToCyclesVexPrincipledDisplacement displacement{"displacement", {}};
  switch (kind) {
    case HoudiniShaderKind::Hair: return hair;
    case HoudiniShaderKind::Principled: return principled;
    case HoudiniShaderKind::Classic: return classic;
    case HoudiniShaderKind::Displacement: return displacement;
    default: throw std::runtime_error("Unknown Houdini surface shader");
  }
}

ShaderInput *FindInput(ShaderNode *node, const std::string &name)
{
  for (ShaderInput *input : node->inputs) {
    if (string_iequals(input->socket_type.name.string(), name) || string_iequals(input->name().string(), name))
      return input;
  }
  return nullptr;
}

}  // namespace

bool IsHoudiniShaderNetwork(const HdMaterialNetworkSchema &network)
{
  if (!network) return false;
  for (const TfToken &name : network.GetTerminals().GetNames()) {
    const auto terminal = network.GetTerminals().Get(name);
    if (terminal.GetUpstreamNodePath() && ShaderKind(network.GetNodes().Get(
          terminal.GetUpstreamNodePath()->GetTypedValue(0.0f)), name == TfToken("displacement")) !=
        HoudiniShaderKind::None) return true;
  }
  return false;
}

unique_ptr<ShaderGraph> BuildHoudiniShaderGraph(const SdfPath &materialId,
    const HdMaterialNetworkSchema &network, const HdContainerDataSourceHandle &primContainer)
{
  auto graph = make_unique<ShaderGraph>();
  HdDataSourceMaterialNetworkInterface interface(materialId, network.GetContainer(), primContainer);
  std::shared_ptr<MaterialXLinkCache> cache;
  bool linked = false;
  for (const TfToken &terminal : interface.GetTerminalNames()) {
    const char *destination = terminal == TfToken("surface") ? "Surface" :
        terminal == TfToken("displacement") ? "Displacement" : terminal == TfToken("volume") ? "Volume" : nullptr;
    if (!destination) continue;
    const auto connection = interface.GetTerminalConnection(terminal);
    if (!connection.first) throw std::runtime_error("Missing Houdini shader terminal connection");
    const TfToken &name = connection.second.upstreamNodeName;
    const auto schema = network.GetNodes().Get(name);
    const auto kind = ShaderKind(schema, terminal == TfToken("displacement"));
    if (kind == HoudiniShaderKind::None) {
      if (!LinkMaterialXNode(graph.get(), materialId, network, primContainer, name,
              connection.second.upstreamOutputName, graph->output()->input(destination), cache))
        throw std::runtime_error("Could not translate Houdini material terminal " + terminal.GetString());
      linked = true;
      continue;
    }
    const std::string authoredOutput = connection.second.upstreamOutputName.GetString();
    const bool closureTerminal = terminal != TfToken("displacement");
    if (!authoredOutput.empty() && authoredOutput != "out" &&
        authoredOutput != (closureTerminal ? "surface" : "displacement") &&
        authoredOutput != (closureTerminal ? "BSDF" : "Displacement") &&
        authoredOutput != (closureTerminal ? "Closure" : "disp"))
      throw std::runtime_error("Unknown Houdini shader terminal output " + name.GetString() + "." + authoredOutput);
    const auto &mapping = Mapping(kind);
    const NodeType *type = NodeType::find(mapping.nodeType());
    if (!type) throw std::runtime_error("Missing Cycles node " + mapping.nodeType().string());
    ShaderNode *node = graph->create_node(type);
    mapping.initialize(node);
    ConnectedInputs connected;
    const auto params = schema.GetParameters();
    for (const TfToken &parameter : interface.GetAuthoredNodeParameterNames(name)) {
      if (!mapping.isInputUsed(parameter, params)) continue;
      VtValue value = interface.GetNodeParameterValue(name, parameter);
      const std::string socket = mapping.parameterName(parameter, nullptr, &value);
      ShaderInput *input = FindInput(node, socket);
      std::string error;
      if (!input || !TrySetNodeValue(node, input->socket_type, value, &error))
        throw std::runtime_error("Houdini shader parameter " + name.GetString() + "." + parameter.GetString() + ": " + error);
    }
    for (const TfToken &parameter : interface.GetNodeInputConnectionNames(name)) {
      if (!mapping.connectionUsed(parameter, params))
        throw std::runtime_error("Connected Houdini shader parameter is unsupported: " + name.GetString() + "." + parameter.GetString());
      ShaderInput *input = nullptr;
      if (mapping.symbolicInputs()) {
        if (mapping.vectorConnection(parameter)) {
          auto *value = graph->create_node<VectorMathNode>();
          value->set_math_type(NODE_VECTOR_MATH_ADD);
          input = value->input("Vector1"); connected[parameter.GetString()] = value->output("Vector");
        }
        else {
          auto *value = graph->create_node<MathNode>();
          value->set_math_type(NODE_MATH_ADD);
          value->set_value2(0.0f);
          input = value->input("Value1"); connected[parameter.GetString()] = value->output("Value");
        }
      }
      else input = FindInput(node, mapping.parameterName(parameter, nullptr));
      const auto sources = interface.GetNodeInputConnection(name, parameter);
      if (!input || sources.size() != 1 || !LinkMaterialXNode(graph.get(), materialId, network, primContainer,
              sources.front().upstreamNodeName, sources.front().upstreamOutputName, input, cache))
        throw std::runtime_error("Could not translate Houdini shader connection " + name.GetString() + "." + parameter.GetString());
    }
    mapping.finalize(graph.get(), node, params, connected);
    ShaderInput *input = graph->output()->input(destination);
    ShaderOutput *output = nullptr;
    for (ShaderOutput *candidate : node->outputs) {
      if (candidate->socket_type.type == input->socket_type.type) {
        if (output) throw std::runtime_error("Ambiguous Houdini shader terminal output");
        output = candidate;
      }
    }
    if (!output) throw std::runtime_error("Missing Houdini shader terminal output");
    graph->connect(output, input);
    linked = true;
  }
  if (!linked) throw std::runtime_error("Houdini shader has no translated terminal");
  return graph;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
