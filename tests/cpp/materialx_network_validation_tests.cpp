/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "materialx_network_validation.h"
#include <pxr/imaging/hd/material.h>
#include <pxr/imaging/hd/materialNetwork2Interface.h>

#include <iostream>

PXR_NAMESPACE_USING_DIRECTIVE

int main()
{
  auto library = MaterialX::createDocument();
  auto def = library->addNodeDef("ND_test", "float", "test");
  def->addInput("in", "float")->setValue(0.5f);
  HdMaterialNetwork2 valid;
  valid.nodes[SdfPath("/root")].nodeTypeId = TfToken("ND_test");
  valid.nodes[SdfPath("/source")].nodeTypeId = TfToken("ND_test");
  valid.nodes[SdfPath("/root")].inputConnections[TfToken("in")] = {
      {SdfPath("/source"), TfToken("out")}};
  int failures = 0;
  const auto check = [&](const char *name, HdMaterialNetwork2 network, const char *expected) {
    HdMaterialNetwork2Interface interface(SdfPath("/material"), &network);
    try {
      hdcycles::ValidateMaterialXConnections(interface, library, TfToken("/root"), TfToken("out"));
      if (expected) {
        ++failures;
        std::cerr << name << ": invalid graph was accepted\n";
      }
    }
    catch (const std::runtime_error &error) {
      if (!expected || std::string(error.what()).find(expected) == std::string::npos) {
        ++failures;
        std::cerr << name << ": " << error.what() << '\n';
      }
    }
  };
  check("connected", valid, nullptr);
  auto changed = valid;
  changed.nodes.erase(SdfPath("/source"));
  check("missing upstream", changed, "missing connected node");
  changed = valid;
  changed.nodes[SdfPath("/source")].nodeTypeId = TfToken("ND_missing");
  check("missing definition", changed, "missing node definition");
  changed = valid;
  changed.nodes[SdfPath("/root")].inputConnections[TfToken("in")][0].upstreamOutputName = TfToken("typo");
  check("explicit wrong output", changed, "missing or ambiguous output");
  changed = valid;
  changed.nodes[SdfPath("/root")].inputConnections[TfToken("typo")] =
      changed.nodes[SdfPath("/root")].inputConnections[TfToken("in")];
  check("wrong input", changed, "missing input");
  changed = valid;
  changed.nodes[SdfPath("/source")].inputConnections[TfToken("in")] = {
      {SdfPath("/root"), TfToken("out")}};
  check("cycle", changed, "cyclic node graph");
  changed = valid;
  changed.nodes[SdfPath("/root")].inputConnections[TfToken("in")].push_back(
      {SdfPath("/source"), TfToken("out")});
  check("ambiguous array", changed, "requires one connection");
  changed = valid;
  changed.nodes[SdfPath("/root")].inputConnections.clear();
  check("unconnected NodeDef default", changed, nullptr);
  changed = valid;
  changed.nodes[SdfPath("/root")].inputConnections[TfToken("in")][0].upstreamOutputName = TfToken();
  check("unique implicit output", changed, nullptr);
  library->getNodeDef("ND_test")->addOutput("second", "float");
  check("ambiguous implicit output", changed, "missing or ambiguous output");
  check("explicit output of multioutput node", valid, nullptr);
  if (!failures) std::cout << "MaterialX authored-connection contracts passed (11 cases)\n";
  return failures ? 1 : 0;
}
