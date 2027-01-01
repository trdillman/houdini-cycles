/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <pxr/imaging/hd/materialNetworkInterface.h>
#include <MaterialXCore/Document.h>

#include <functional>
#include <map>
#include <set>
#include <stdexcept>

namespace hdcycles {

// Validate the authored graph before HdMtlx conversion can discard an invalid
// connection and make a NodeDef default look like an intentional artist value.
inline void ValidateMaterialXConnections(PXR_NS::HdMaterialNetworkInterface &network,
                                         const MaterialX::DocumentPtr &library,
                                         const PXR_NS::TfToken &root,
                                         const PXR_NS::TfToken &rootOutput)
{
  using namespace PXR_NS;
  const TfTokenVector names = network.GetNodeNames();
  const std::set<TfToken> nodes(names.begin(), names.end());
  std::map<TfToken, unsigned int> state;
  const auto reject = [&](const std::string &message) {
    throw std::runtime_error("MaterialX material " + network.GetMaterialPrimPath().GetString() +
                             ": " + message);
  };
  std::function<void(const TfToken &, const TfToken &, unsigned int)> visit;
  visit = [&](const TfToken &name, const TfToken &output, unsigned int depth) {
    if (!nodes.count(name)) reject("missing connected node " + name.GetString());
    if (depth >= 100) reject("node graph deeper than 100 nodes at " + name.GetString());
    if (state[name] == 1) reject("cyclic node graph at " + name.GetString());
    const std::string id = network.GetNodeType(name).GetString();
    const auto def = library->getNodeDef(id == "ND_normalmap" ? "ND_normalmap_float" : id);
    if (!def) reject("missing node definition " + id + " at " + name.GetString());
    const auto outputs = def->getActiveOutputs();
    bool found = output.IsEmpty() && outputs.size() == 1;
    for (const auto &candidate : outputs) found |= candidate->getName() == output.GetString();
    if (!found) reject("missing or ambiguous output " + output.GetString() + " of " + name.GetString());
    if (state[name] == 2) return;
    state[name] = 1;
    for (const TfToken &input : network.GetNodeInputConnectionNames(name)) {
      if (!def->getActiveInput(input.GetString()) && input.GetString().rfind("aov:", 0) != 0)
        reject("missing input " + input.GetString() + " of " + name.GetString());
      const auto connections = network.GetNodeInputConnection(name, input);
      if (connections.size() != 1) reject("input requires one connection: " + name.GetString() + "." + input.GetString());
      for (const auto &connection : connections)
        visit(connection.upstreamNodeName, connection.upstreamOutputName, depth + 1);
    }
    state[name] = 2;
  };
  visit(root, rootOutput, 0);
}

}  // namespace hdcycles
