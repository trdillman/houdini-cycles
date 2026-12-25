// SPDX-License-Identifier: Apache-2.0
#include "mtlx_translator/mtlx_cycles_compiler.h"

#include <cassert>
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
    assert(res.ok);
    assert(res.unsupported_nodes.empty());
    assert(res.graph.surface_node == "/Mat/OpenPBR");
    assert(res.graph.nodes.size() == 3);
    assert(res.graph.nodes[0].cycles_type == "principled_bsdf");
    assert(res.graph.nodes[1].cycles_type == "image_texture");
    assert(res.graph.nodes[2].cycles_type == "attribute");
    assert(res.graph.links.size() == 1);
    assert(res.graph.links[0].to_socket == "Base Color");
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
    assert(res.ok);
    assert(res.graph.volume_node == "/Mat/PyroVol");
    assert(res.unsupported_nodes.size() == 1);
  }

  std::cout << "mtlx_translator_tests: PASS\n";
  return 0;
}
