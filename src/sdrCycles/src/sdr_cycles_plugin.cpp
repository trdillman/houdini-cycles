// SPDX-License-Identifier: Apache-2.0
// OpenUSD 25.05 SdrDiscoveryPlugin + SdrParserPlugin for Cycles shader nodes & OSL.
// Reuses the generated Cycles node catalog from src/hdCycles/cycles_node_catalog_generated.h.

#include "usd_compat.h"
#include "cycles_node_catalog_generated.h"

#include <pxr/base/tf/staticTokens.h>
#include <pxr/usd/sdr/shaderNode.h>
#include <pxr/usd/sdr/shaderProperty.h>

#include <cstdlib>
#include <filesystem>
#include <sstream>
#include <vector>

PXR_NAMESPACE_OPEN_SCOPE

TF_DEFINE_PRIVATE_TOKENS(
    _tokens,
    ((discoveryType, "cycles"))
    ((sourceType, "cycles"))
    ((oslDiscoveryType, "osl"))
);

class SdrCyclesDiscoveryPlugin final : public HdCyclesUsdCompat::DiscoveryPlugin {
 public:
  SdrCyclesDiscoveryPlugin() = default;
  ~SdrCyclesDiscoveryPlugin() override = default;

  HdCyclesUsdCompat::NodeDiscoveryResultVec HDCYCLES_DISCOVER_NODES(const Context &context) override {
    (void)context;
    HdCyclesUsdCompat::NodeDiscoveryResultVec results;

    // 1. Expose every native Cycles shader node from the generated catalog
    for (size_t i = 0; i < hdcycles_catalog::kCatalogNodeCount; ++i) {
      const auto &node = hdcycles_catalog::kCatalogNodes[i];
      results.emplace_back(
          HdCyclesUsdCompat::Identifier(node.id),
          HdCyclesUsdCompat::Version(1, 0),
          node.runtime_type,
          TfToken("cycles"),
          _tokens->discoveryType,
          _tokens->sourceType,
          /*uri=*/"",
          /*resolvedUri=*/"");
    }

    // 2. Discover .osl files from CYCLES_OSL_PATH (compiled on demand into $HOUDINI_TEMP_DIR)
    if (const char *osl_env = std::getenv("CYCLES_OSL_PATH")) {
      std::istringstream paths(osl_env);
#ifdef _WIN32
      constexpr char separator = ';';
#else
      constexpr char separator = ':';
#endif
      std::string item;
      while (std::getline(paths, item, separator)) {
        if (item.empty()) continue;
        const std::filesystem::path dir(item);
        std::error_code ec;
        if (std::filesystem::is_directory(dir, ec)) {
          for (const auto &entry : std::filesystem::directory_iterator(dir)) {
            if (entry.is_regular_file() && entry.path().extension() == ".osl") {
              const std::string stem = entry.path().stem().string();
              results.emplace_back(
                  HdCyclesUsdCompat::Identifier("cycles_osl_" + stem),
                  HdCyclesUsdCompat::Version(1, 0),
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
    }
    return results;
  }

  const HdCyclesUsdCompat::StringVec &GetSearchURIs() const override {
    static const HdCyclesUsdCompat::StringVec uris = {"cycles://catalog"};
    return uris;
  }
};

HDCYCLES_REGISTER_DISCOVERY_PLUGIN(SdrCyclesDiscoveryPlugin)

PXR_NAMESPACE_CLOSE_SCOPE
