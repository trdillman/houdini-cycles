/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* Ported from hcycles-cycles 8f2b049e38bd703d75c3b214f71c2d7c955f6026.
 * Changes: separate auxiliary light graph module and local support APIs. */

#pragma once

#include "config.h"

#include "util/unique_ptr.h"
#include <string>
#include <vector>
namespace CCL_NS { class ShaderInput; }

#include <pxr/imaging/hd/materialNetworkSchema.h>

HDCYCLES_NAMESPACE_OPEN_SCOPE

/* Render contexts of MaterialX material networks, in order of preference: plain MaterialX
 * (USD "mtlx:surface" outputs) and Karma (Houdini's Karma Material Builder, "kma:surface"). */
const PXR_NS::TfTokenVector &MaterialXRenderContexts();

/* Whether a node id is a MaterialX node definition: "ND_..." or one of Karma's pattern nodes
 * ("kma_ao", ...), that HdMtlx translates with the definitions of the delegate. */
bool IsMaterialXNodeId(const std::string &id);

/* Whether all terminals of a network connect to MaterialX nodes (IsMaterialXNodeId). */
bool IsMaterialXNetwork(const PXR_NS::HdMaterialNetworkSchema &network);

// Evidence is produced by successful translator evaluation and actual input reads,
// then checked against native terminal links. It describes translation, before
// Cycles optimization/code generation; a constant is not a native execution claim.
struct MaterialXSourceEvidence {
  // element_v1: SHA256 of recursive length-framed UTF-8 category/name,
  // sorted attribute names/values, and declaration-order child elements.
  // uri identifies the selected source; document_sha256 hashes readable bytes.
  std::string uri, element_sha256, document_sha256;
};
struct MaterialXNodeEvidence {
  std::string node, identifier, output, evaluation, representation, native_type, resolved_identifier;
  bool native_reachable = false;
  MaterialXSourceEvidence definition_source, implementation_source;
  std::string implementation, implementation_kind;
};
struct MaterialXEdgeEvidence { std::string from, output, to, input; };
struct MaterialXTerminalEvidence { std::string terminal, node, output; };
struct MaterialXTranslationEvidence {
  std::vector<MaterialXNodeEvidence> nodes;
  std::vector<MaterialXEdgeEvidence> edges;
  std::vector<MaterialXTerminalEvidence> terminals;
};

/* Translate a MaterialX material network (shader nodes with MaterialX node definition ids, like
 * "ND_standard_surface_surfaceshader") to a Cycles shader graph. Surface shaders are translated
 * to the Principled BSDF, other nodes to their Cycles equivalents, and nodes that are defined as
 * node graphs in the MaterialX libraries are expanded. Returns nothing if no terminal could be
 * translated. */
CCL_NS::unique_ptr<CCL_NS::ShaderGraph> BuildMaterialXShaderGraph(
    const PXR_NS::SdfPath &materialId,
    const PXR_NS::HdMaterialNetworkSchema &network,
    const PXR_NS::HdContainerDataSourceHandle &primContainer,
    MaterialXTranslationEvidence *evidence = nullptr);

/* The MaterialX nodes LinkMaterialXNode translated into one Cycles graph. */
struct MaterialXLinkCache;

/* Link an output of a MaterialX node of a network of other nodes (with its upstream nodes) to a
 * Cycles input, or set it as constant: MaterialX nodes feeding a Karma Hair (kma_hair) in a Karma
 * Material Builder, or the inputs of Karma light filters. Returns false if the output could not be
 * translated. `cache` (empty at first, one per graph) translates a node feeding several inputs
 * once. `lightConeAngleDeg` is the cone angle of the light a light filter network projects from
 * (kma_light_projection), 90 for none, negative for a dome or distant light (no projection). */
bool LinkMaterialXNode(CCL_NS::ShaderGraph *graph,
                       const PXR_NS::SdfPath &materialId,
                       const PXR_NS::HdMaterialNetworkSchema &network,
                       const PXR_NS::HdContainerDataSourceHandle &primContainer,
                       const PXR_NS::TfToken &nodeName,
                       const PXR_NS::TfToken &outputName,
                       CCL_NS::ShaderInput *input,
                       std::shared_ptr<MaterialXLinkCache> &cache,
                       float lightConeAngleDeg = 90.0f);

HDCYCLES_NAMESPACE_CLOSE_SCOPE
