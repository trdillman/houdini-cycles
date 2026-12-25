// SPDX-License-Identifier: Apache-2.0
#include "mtlx_translator/mtlx_cycles_compiler.h"

#include <algorithm>
#include <cctype>
#include <unordered_map>

namespace houdini_cycles::mtlx {

namespace {

std::string to_lower(std::string s) {
  std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) {
    return static_cast<char>(std::tolower(c));
  });
  return s;
}

bool starts_with(const std::string &s, const char *prefix) {
  return s.rfind(prefix, 0) == 0;
}

std::string map_node_type(const std::string &src_type, bool *supported) {
  const std::string lower = to_lower(src_type);
  *supported = true;

  // Surface shaders -> Principled BSDF
  if (lower == "usdpreviewsurface" ||
      lower == "standard_surface" ||
      lower == "mtlxstandard_surface" ||
      starts_with(lower, "nd_standard_surface") ||
      lower == "open_pbr_surface" ||
      lower == "mtlxopen_pbr_surface" ||
      starts_with(lower, "nd_open_pbr_surface") ||
      lower == "kma_principled_bsdf" ||
      lower == "kma_standard_surface") {
    return "principled_bsdf";
  }

  // Volume shaders -> Principled Volume
  if (lower == "kma_volume" ||
      lower == "mtlxvolume" ||
      lower == "principled_volume" ||
      starts_with(lower, "nd_volume")) {
    return "principled_volume";
  }

  // Texture readers -> Image Texture
  if (lower == "usduvtexture" ||
      lower == "kma_image" ||
      lower == "mtlximage" ||
      starts_with(lower, "nd_image") ||
      starts_with(lower, "nd_tiledimage")) {
    return "image_texture";
  }

  // Primvar / Geomprop readers -> Cycles Attribute node (Cd, pscale, custom attrs)
  if (starts_with(lower, "usdprimvarreader") ||
      starts_with(lower, "nd_geompropvalue") ||
      lower == "mtlxgeompropvalue" ||
      lower == "kma_geompropvalue" ||
      lower == "geompropvalue") {
    return "attribute";
  }

  // Normal / Bump / Utility nodes
  if (starts_with(lower, "nd_normalmap") || lower == "kma_normalmap" || lower == "mtlxnormalmap") {
    return "normal_map";
  }
  if (starts_with(lower, "nd_bump") || lower == "kma_bump") {
    return "bump";
  }
  if (starts_with(lower, "nd_mix") || lower == "kma_mix" || lower == "mtlxmix") {
    return "mix";
  }
  if (starts_with(lower, "nd_multiply") || lower == "kma_multiply" ||
      starts_with(lower, "nd_add") || lower == "kma_add") {
    return "math";
  }
  if (lower == "usdtransform2d" || starts_with(lower, "nd_place2d")) {
    return "mapping";
  }
  if (starts_with(lower, "cycles_") || starts_with(lower, "cycles:")) {
    return lower;
  }

  *supported = false;
  return "";
}

std::string map_input_socket(const std::string &cycles_type, const std::string &src_param) {
  const std::string lower = to_lower(src_param);
  if (cycles_type == "principled_bsdf") {
    if (lower == "diffusecolor" || lower == "base_color" || lower == "basecolor") return "Base Color";
    if (lower == "metallic" || lower == "metalness" || lower == "base_metalness") return "Metallic";
    if (lower == "roughness" || lower == "specular_roughness") return "Roughness";
    if (lower == "ior" || lower == "specular_ior") return "IOR";
    if (lower == "opacity" || lower == "geometry_opacity") return "Alpha";
    if (lower == "transmission" || lower == "transmission_weight") return "Transmission Weight";
    if (lower == "coat" || lower == "coat_weight" || lower == "clearcoat") return "Coat Weight";
    if (lower == "coat_roughness" || lower == "clearcoatroughness") return "Coat Roughness";
    if (lower == "emissivecolor" || lower == "emission_color") return "Emission Color";
    if (lower == "emission" || lower == "emission_luminance" || lower == "emission_strength") return "Emission Strength";
    if (lower == "normal" || lower == "geometry_normal") return "Normal";
  } else if (cycles_type == "principled_volume") {
    if (lower == "density") return "Density";
    if (lower == "color" || lower == "scatter_color") return "Color";
    if (lower == "temperature") return "Temperature";
    if (lower == "blackbody_intensity" || lower == "fire_intensity") return "Blackbody Intensity";
    if (lower == "anisotropy") return "Anisotropy";
  } else if (cycles_type == "image_texture") {
    if (lower == "file" || lower == "filename") return "filename";
    if (lower == "sourcecolorspace" || lower == "colorspace") return "colorspace";
    if (lower == "st" || lower == "texcoord") return "Vector";
  } else if (cycles_type == "attribute") {
    if (lower == "varname" || lower == "geomprop" || lower == "attribute") return "attribute";
  }
  return src_param;
}

std::string map_output_socket(const std::string &cycles_type, const std::string &src_output) {
  const std::string lower = to_lower(src_output);
  if (cycles_type == "image_texture") {
    if (lower == "a" || lower == "alpha") return "Alpha";
    return "Color";
  }
  if (cycles_type == "attribute") {
    if (lower == "out" || lower == "result") return "Color";
    if (lower == "fac" || lower == "float") return "Fac";
  }
  if (cycles_type == "principled_bsdf") {
    return "BSDF";
  }
  if (cycles_type == "principled_volume") {
    return "Volume";
  }
  return src_output;
}

}  // namespace

TranslationResult compile_network_to_cycles(const SourceShaderNetwork &network) {
  TranslationResult result;
  bridge::ShaderGraphBuilder builder(network.name.empty() ? "cycles_material" : network.name);

  std::unordered_map<std::string, std::string> node_types;

  for (const auto &src : network.nodes) {
    bool supported = false;
    const std::string cycles_type = map_node_type(src.node_type, &supported);
    if (!supported) {
      result.unsupported_nodes.push_back(src.id + " (" + src.node_type + ")");
      result.warnings.push_back("Node '" + src.id + "' of type '" + src.node_type +
                                "' is not natively mapped; eligible for MaterialXGenOsl fallback.");
      continue;
    }

    builder.add_node(src.id, cycles_type);
    node_types[src.id] = cycles_type;

    // Set operation mode for math nodes
    const std::string lower_src = to_lower(src.node_type);
    if (cycles_type == "math") {
      if (lower_src.find("multiply") != std::string::npos) {
        builder.set_param(src.id, "math_type", std::string("multiply"));
      } else if (lower_src.find("add") != std::string::npos) {
        builder.set_param(src.id, "math_type", std::string("add"));
      }
    }

    for (const auto &[k, v] : src.params) {
      builder.set_param(src.id, map_input_socket(cycles_type, k), v);
    }
  }

  for (const auto &link : network.links) {
    auto from_it = node_types.find(link.from_node);
    auto to_it = node_types.find(link.to_node);
    if (from_it == node_types.end() || to_it == node_types.end()) {
      continue;
    }
    builder.connect(
        link.from_node,
        map_output_socket(from_it->second, link.from_output),
        link.to_node,
        map_input_socket(to_it->second, link.to_input));
  }

  if (!network.surface_terminal_node.empty() &&
      node_types.count(network.surface_terminal_node)) {
    builder.set_surface_output(network.surface_terminal_node, "BSDF");
  }
  if (!network.volume_terminal_node.empty() &&
      node_types.count(network.volume_terminal_node)) {
    builder.set_volume_output(network.volume_terminal_node, "Volume");
  }
  if (!network.displacement_terminal_node.empty() &&
      node_types.count(network.displacement_terminal_node)) {
    builder.set_displacement_output(network.displacement_terminal_node, "Displacement");
  }

  if (!builder.validate(&result.error)) {
    result.ok = false;
    return result;
  }

  result.graph = builder.spec();
  result.ok = true;
  return result;
}

}  // namespace houdini_cycles::mtlx
