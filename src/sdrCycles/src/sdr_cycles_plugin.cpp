// SPDX-License-Identifier: Apache-2.0
// OpenUSD 25.05 SdrDiscoveryPlugin + SdrParserPlugin for Cycles shader nodes & OSL.
// Reuses the generated Cycles node catalog from src/hdCycles/cycles_node_catalog_generated.h.

#include "cycles_node_catalog_generated.h"
#include "sdrCycles/osl_compiler_cache.h"

#include <pxr/base/tf/staticTokens.h>
#include <pxr/usd/ndr/discoveryPlugin.h>
#include <pxr/usd/ndr/parserPlugin.h>
#include <pxr/usd/sdr/shaderNode.h>
#include <pxr/usd/sdr/shaderProperty.h>

#include <cstdlib>
#include <filesystem>
#include <vector>

PXR_NAMESPACE_OPEN_SCOPE

TF_DEFINE_PRIVATE_TOKENS(
    _tokens,
    ((discoveryType, "cycles"))
    ((sourceType, "cycles"))
    ((oslDiscoveryType, "osl"))
);

class SdrCyclesDiscoveryPlugin final : public NdrDiscoveryPlugin {
 public:
  SdrCyclesDiscoveryPlugin() = default;
  ~SdrCyclesDiscoveryPlugin() override = default;

  NdrNodeDiscoveryResultVec DiscoverNodes(const Context &context) override {
    (void)context;
    NdrNodeDiscoveryResultVec results;

    // 1. Expose every native Cycles shader node from the generated catalog
    for (size_t i = 0; i < hdcycles_catalog::kCatalogNodeCount; ++i) {
      const auto &node = hdcycles_catalog::kCatalogNodes[i];
      results.emplace_back(
          NdrIdentifier(node.id),
          NdrVersion(1, 0),
          node.runtime_type,
          TfToken("cycles"),
          _tokens->discoveryType,
          _tokens->sourceType,
          /*uri=*/"",
          /*resolvedUri=*/"");
    }

    // 2. Discover .osl files from CYCLES_OSL_PATH (compiled on demand into $HOUDINI_TEMP_DIR)
    if (const char *osl_env = std::getenv("CYCLES_OSL_PATH")) {
      std::filesystem::path dir(osl_env);
      if (std::filesystem::exists(dir) && std::filesystem::is_directory(dir)) {
        for (const auto &entry : std::filesystem::directory_iterator(dir)) {
          if (entry.is_regular_file() && entry.path().extension() == ".osl") {
            const std::string stem = entry.path().stem().string();
            results.emplace_back(
                NdrIdentifier("cycles_osl_" + stem),
                NdrVersion(1, 0),
                stem,
                TfToken("cycles_osl"),
                _tokens->oslDiscoveryType,
                _tokens->oslDiscoveryType,
                entry.path().string(),
                entry.path().string());
          }
        }
      }
    }

    return results;
  }

  const NdrStringVec &GetSearchURIs() const override {
    static const NdrStringVec uris = {"cycles://catalog"};
    return uris;
  }
};

NDR_REGISTER_DISCOVERY_PLUGIN(SdrCyclesDiscoveryPlugin)

PXR_NAMESPACE_CLOSE_SCOPE
