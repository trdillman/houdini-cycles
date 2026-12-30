// SPDX-License-Identifier: Apache-2.0
#include "mtlx_translator/mtlx_cycles_compiler.h"

#include <cstdlib>

// Keep graph checks active in Release builds where NDEBUG disables assert.
#define CHECK(condition) do { \
  if (!(condition)) { \
    std::cerr << __FILE__ << ":" << __LINE__ << ": failed: " #condition << "\n"; \
    return EXIT_FAILURE; \
  } \
} while (false)
#include <iostream>

using namespace houdini_cycles::mtlx;

int main() {
  // 1. OpenPBR + Image + Geompropvalue (Cd) -> Principled BSDF + Image Texture + Attribute
  {
    SourceShaderNetwork net;
    net.name = "openpbr_lookdev";
    net.nodes = {
        {"/Mat/OpenPBR", "ND_open_pbr_surface_surfaceshader", {
            {"specular_roughness", 0.25f},
            {"base_metalness", 0.8f},
        }},
        {"/Mat/AlbedoTex", "ND_image_color3", {
            {"file", std::string("textures/metal.exr")},
            {"sourceColorSpace", std::string("sRGB")},
        }},
        {"/Mat/CdReader", "ND_geompropvalue_color3", {
            {"geomprop", std::string("Cd")},
        }},
    };
    net.links = {
        {"/Mat/AlbedoTex", "out", "/Mat/OpenPBR", "base_color"},
    };
    net.surface_terminal_node = "/Mat/OpenPBR";

    auto res = compile_network_to_cycles(net);
    CHECK(res.ok);
    CHECK(res.unsupported_nodes.empty());
    CHECK(res.graph.surface_node == "/Mat/OpenPBR");
    CHECK(res.graph.nodes.size() == 3);
    CHECK(res.graph.nodes[0].cycles_type == "principled_bsdf");
    CHECK(res.graph.nodes[1].cycles_type == "image_texture");
    CHECK(res.graph.nodes[2].cycles_type == "attribute");
    CHECK(res.graph.links.size() == 1);
    CHECK(res.graph.links[0].to_socket == "Base Color");
  }

  // 2. Karma volume + unknown MaterialX node flagged for MaterialXGenOsl fallback
  {
    SourceShaderNetwork net;
    net.name = "karma_pyro";
    net.nodes = {
        {"/Mat/PyroVol", "kma_volume", {{"density", 1.5f}, {"fire_intensity", 2.0f}}},
        {"/Mat/CustomNoise", "ND_worleynoise3d_float", {}},
    };
    net.volume_terminal_node = "/Mat/PyroVol";

    auto res = compile_network_to_cycles(net);
    CHECK(res.ok);
    CHECK(res.graph.volume_node == "/Mat/PyroVol");
    CHECK(res.unsupported_nodes.size() == 1);
  }

  // 3. OpenPBR 1.2 inputs (specular_haze / specular_haze_spread, retroreflectivity, emission_weight)
  {
    SourceShaderNetwork net;
    net.name = "openpbr_12_features";
    net.nodes = {
        {"/Mat/OpenPBR12", "ND_open_pbr_surface_surfaceshader", {
            {"base_color", std::array<float, 3>{0.2f, 0.5f, 0.8f}},
            {"specular_roughness", 0.15f},
            {"specular_haze", 0.6f},
            {"specular_haze_spread", 0.45f},
            {"retroreflectivity", 0.35f},
            {"emission_weight", 2.5f},
            {"emission_color", std::array<float, 3>{1.0f, 0.4f, 0.1f}},
        }},
    };
    net.surface_terminal_node = "/Mat/OpenPBR12";

    auto res = compile_network_to_cycles(net);
    CHECK(res.ok);
    CHECK(res.unsupported_nodes.empty());
    CHECK(res.graph.surface_node == "/Mat/OpenPBR12");
    CHECK(res.graph.nodes.size() == 1);
    const auto &params = res.graph.nodes[0].params;
    CHECK(res.graph.nodes[0].cycles_type == "principled_bsdf");
    CHECK(params.count("Coat Weight") == 1);
    CHECK(std::get<float>(params.at("Coat Weight")) == 0.6f);
    CHECK(params.count("Coat Roughness") == 1);
    CHECK(std::get<float>(params.at("Coat Roughness")) == 0.45f);
    CHECK(params.count("Sheen Weight") == 1);
    CHECK(std::get<float>(params.at("Sheen Weight")) == 0.35f);
    CHECK(params.count("Emission Strength") == 1);
    CHECK(std::get<float>(params.at("Emission Strength")) == 2.5f);
    CHECK(params.count("Emission Color") == 1);
    CHECK(!res.warnings.empty());
  }

  // 4. ND_gltf_pbr_surfaceshader -> Principled BSDF
  {
    SourceShaderNetwork net;
    net.name = "gltf_pbr_lookdev";
    net.nodes = {
        {"/Mat/GltfPbr", "ND_gltf_pbr_surfaceshader", {
            {"base_color", std::array<float, 3>{0.9f, 0.8f, 0.1f}},
            {"metallic", 1.0f},
            {"roughness", 0.2f},
            {"alpha", 0.75f},
            {"emissive", std::array<float, 3>{0.2f, 0.3f, 0.4f}},
            {"emissive_strength", 1.5f},
            {"iridescence_thickness", 300.0f},
            {"iridescence_ior", 1.4f},
        }},
    };
    net.surface_terminal_node = "/Mat/GltfPbr";

    auto res = compile_network_to_cycles(net);
    CHECK(res.ok);
    CHECK(res.unsupported_nodes.empty());
    CHECK(res.graph.surface_node == "/Mat/GltfPbr");
    CHECK(res.graph.nodes[0].cycles_type == "principled_bsdf");
    const auto &params = res.graph.nodes[0].params;
    CHECK(params.count("Base Color") == 1);
    CHECK(params.count("Metallic") == 1);
    CHECK(params.count("Roughness") == 1);
    CHECK(params.count("Alpha") == 1);
    CHECK(params.count("Emission Color") == 1);
    CHECK(params.count("Emission Strength") == 1);
    CHECK(params.count("Thin Film Thickness") == 1);
    CHECK(params.count("Thin Film IOR") == 1);
  }

  // 5. Karma Hair (kma_hair / kma_hair_surface) -> Principled Hair BSDF
  {
    SourceShaderNetwork net;
    net.name = "karma_hair_lookdev";
    net.nodes = {
        {"/Mat/HairA", "kma_hair", {
            {"base_color", std::array<float, 3>{0.15f, 0.08f, 0.04f}},
            {"melanin", 0.7f},
            {"melanin_redness", 0.9f},
            {"roughness", 0.25f},
            {"radial_roughness", 0.35f},
            {"coat", 0.2f},
        }},
        {"/Mat/HairB", "kma_hair_surface", {
            {"color", std::array<float, 3>{0.8f, 0.6f, 0.2f}},
            {"cuticle_angle", 0.04f},
        }},
    };
    net.surface_terminal_node = "/Mat/HairA";

    auto res = compile_network_to_cycles(net);
    CHECK(res.ok);
    CHECK(res.unsupported_nodes.empty());
    CHECK(res.graph.surface_node == "/Mat/HairA");
    CHECK(res.graph.nodes.size() == 2);
    CHECK(res.graph.nodes[0].cycles_type == "principled_hair_bsdf");
    CHECK(res.graph.nodes[1].cycles_type == "principled_hair_bsdf");
    const auto &p0 = res.graph.nodes[0].params;
    CHECK(p0.count("Color") == 1);
    CHECK(p0.count("Melanin") == 1);
    CHECK(p0.count("Melanin Redness") == 1);
    CHECK(p0.count("Roughness") == 1);
    CHECK(p0.count("Radial Roughness") == 1);
    CHECK(p0.count("Coat") == 1);
    const auto &p1 = res.graph.nodes[1].params;
    CHECK(p1.count("Color") == 1);
    CHECK(p1.count("Offset") == 1);
  }

  // 6. Houdini VEX Principled (principledshader::2.0, vex_principled) -> Principled BSDF
  {
    SourceShaderNetwork net;
    net.name = "vex_principled_lookdev";
    net.nodes = {
        {"/Mat/VexP2", "principledshader::2.0", {
            {"basecolor", std::array<float, 3>{0.85f, 0.12f, 0.08f}},
            {"metallic", 0.35f},
            {"rough", 0.2f},
            {"ior", 1.48f},
            {"coat", 0.6f},
            {"coatrough", 0.1f},
            {"emitcolor", std::array<float, 3>{0.1f, 0.2f, 0.9f}},
            {"emitint", 1.25f},
            {"opac", 0.9f},
        }},
        {"/Mat/VexP", "vex_principled", {
            {"basecolor", std::array<float, 3>{0.1f, 0.25f, 0.9f}},
            {"rough", 0.4f},
        }},
    };
    net.surface_terminal_node = "/Mat/VexP2";

    auto res = compile_network_to_cycles(net);
    CHECK(res.ok);
    CHECK(res.unsupported_nodes.empty());
    CHECK(res.graph.surface_node == "/Mat/VexP2");
    CHECK(res.graph.nodes.size() == 2);
    CHECK(res.graph.nodes[0].cycles_type == "principled_bsdf");
    CHECK(res.graph.nodes[1].cycles_type == "principled_bsdf");
    const auto &p0 = res.graph.nodes[0].params;
    CHECK(p0.count("Base Color") == 1);
    CHECK(p0.count("Metallic") == 1);
    CHECK(std::get<float>(p0.at("Metallic")) == 0.35f);
    CHECK(p0.count("Roughness") == 1);
    CHECK(std::get<float>(p0.at("Roughness")) == 0.2f);
    CHECK(p0.count("IOR") == 1);
    CHECK(std::get<float>(p0.at("IOR")) == 1.48f);
    CHECK(p0.count("Coat Weight") == 1);
    CHECK(std::get<float>(p0.at("Coat Weight")) == 0.6f);
    CHECK(p0.count("Coat Roughness") == 1);
    CHECK(std::get<float>(p0.at("Coat Roughness")) == 0.1f);
    CHECK(p0.count("Emission Color") == 1);
    CHECK(p0.count("Emission Strength") == 1);
    CHECK(std::get<float>(p0.at("Emission Strength")) == 1.25f);
    CHECK(p0.count("Alpha") == 1);
    CHECK(std::get<float>(p0.at("Alpha")) == 0.9f);
    const auto &p1 = res.graph.nodes[1].params;
    CHECK(p1.count("Base Color") == 1);
    CHECK(p1.count("Roughness") == 1);
    CHECK(std::get<float>(p1.at("Roughness")) == 0.4f);
  }

  // 7. Houdini Classic Shader (classicshader) -> Principled BSDF
  {
    SourceShaderNetwork net;
    net.name = "vex_classic_lookdev";
    net.nodes = {
        {"/Mat/Classic", "classicshader", {
            {"basecolor", std::array<float, 3>{0.2f, 0.7f, 0.3f}},
            {"rough", 0.55f},
            {"metallic", 0.1f},
            {"opac", 0.8f},
        }},
    };
    net.surface_terminal_node = "/Mat/Classic";

    auto res = compile_network_to_cycles(net);
    CHECK(res.ok);
    CHECK(res.unsupported_nodes.empty());
    CHECK(res.graph.surface_node == "/Mat/Classic");
    CHECK(res.graph.nodes.size() == 1);
    CHECK(res.graph.nodes[0].cycles_type == "principled_bsdf");
    const auto &params = res.graph.nodes[0].params;
    CHECK(params.count("Base Color") == 1);
    CHECK(params.count("Roughness") == 1);
    CHECK(std::get<float>(params.at("Roughness")) == 0.55f);
    CHECK(params.count("Metallic") == 1);
    CHECK(std::get<float>(params.at("Metallic")) == 0.1f);
    CHECK(params.count("Alpha") == 1);
    CHECK(std::get<float>(params.at("Alpha")) == 0.8f);
  }

  std::cout << "mtlx_translator_tests: PASS\n";
  return 0;
}
