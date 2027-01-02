// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <pxr/pxr.h>

// H21 uses Ndr discovery/parser entry points. USD 26.05 replaces them with
// Sdr-native shader entry points. Keep this boundary in the actual call path;
// Python ABI is independently detected from the imported Houdini SDK targets.
#if PXR_VERSION >= 2605
#  include <pxr/usd/sdr/discoveryPlugin.h>
#  include <pxr/usd/sdr/parserPlugin.h>
#  define HDCYCLES_DISCOVER_NODES DiscoverShaderNodes
#  define HDCYCLES_PARSE_NODE ParseShaderNode
#  define HDCYCLES_REGISTER_DISCOVERY_PLUGIN SDR_REGISTER_DISCOVERY_PLUGIN
#  define HDCYCLES_REGISTER_PARSER_PLUGIN SDR_REGISTER_PARSER_PLUGIN
#else
#  include <pxr/usd/ndr/discoveryPlugin.h>
#  include <pxr/usd/ndr/parserPlugin.h>
#  define HDCYCLES_DISCOVER_NODES DiscoverNodes
#  define HDCYCLES_PARSE_NODE Parse
#  define HDCYCLES_REGISTER_DISCOVERY_PLUGIN NDR_REGISTER_DISCOVERY_PLUGIN
#  define HDCYCLES_REGISTER_PARSER_PLUGIN NDR_REGISTER_PARSER_PLUGIN
#endif

PXR_NAMESPACE_OPEN_SCOPE
namespace HdCyclesUsdCompat {
#if PXR_VERSION >= 2605
using DiscoveryPlugin = SdrDiscoveryPlugin;
using ParserPlugin = SdrParserPlugin;
using NodeDiscoveryResult = SdrShaderNodeDiscoveryResult;
using NodeDiscoveryResultVec = SdrShaderNodeDiscoveryResultVec;
using NodeUniquePtr = SdrShaderNodeUniquePtr;
using PropertyUniquePtr = SdrShaderPropertyUniquePtr;
using PropertyUniquePtrVec = SdrShaderPropertyUniquePtrVec;
using TokenMap = SdrTokenMap;
using OptionVec = SdrOptionVec;
using TokenVec = SdrTokenVec;
using StringVec = SdrStringVec;
using Version = SdrVersion;
using Identifier = TfToken;
#else
using DiscoveryPlugin = NdrDiscoveryPlugin;
using ParserPlugin = NdrParserPlugin;
using NodeDiscoveryResult = NdrNodeDiscoveryResult;
using NodeDiscoveryResultVec = NdrNodeDiscoveryResultVec;
using NodeUniquePtr = NdrNodeUniquePtr;
using PropertyUniquePtr = NdrPropertyUniquePtr;
using PropertyUniquePtrVec = NdrPropertyUniquePtrVec;
using TokenMap = NdrTokenMap;
using OptionVec = NdrOptionVec;
using TokenVec = NdrTokenVec;
using StringVec = NdrStringVec;
using Version = NdrVersion;
using Identifier = NdrIdentifier;
#endif
}  // namespace HdCyclesUsdCompat
PXR_NAMESPACE_CLOSE_SCOPE
