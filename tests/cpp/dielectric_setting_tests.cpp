/* SPDX-License-Identifier: Apache-2.0 */
#include "dielectric_priority_setting.h"
#include <pxr/usd/usd/stage.h>
#include <pxr/usd/usd/prim.h>
#include <pxr/usd/usd/attribute.h>
#include <pxr/usd/sdf/types.h>
#include <iostream>
#include <stdexcept>

namespace {
void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}
}

int main()
{
  try {
    using namespace PXR_NS;
    auto stage = UsdStage::CreateInMemory();
    auto settings = stage->DefinePrim(SdfPath("/Render/Settings"));
    int priority = 9;
    const auto check = [&](const char *name, const SdfValueTypeName &type, const VtValue &authored,
                            const bool expected) {
      auto attribute = settings.CreateAttribute(TfToken(name), type);
      Require(attribute.Set(authored), "USD attribute could not be authored");
      VtValue value;
      Require(attribute.Get(&value), "USD attribute could not be read with its actual type");
      const int previous = priority;
      Require(HdCycles::DecodeDielectricDefaultPriority(value, priority) == expected,
              "typed USD priority was accepted/rejected incorrectly");
      if (!expected) Require(priority == previous, "rejected priority changed the native setting candidate");
    };
    check("defaultPriority", SdfValueTypeNames->Int, VtValue(0), true);
    Require(priority == 0, "default zero changes the native Schmidt/Budge mode");
    check("priority", SdfValueTypeNames->Int, VtValue(2), true);
    Require(priority == 2, "positive integer priority was lost");
    check("negative", SdfValueTypeNames->Int, VtValue(-1), false);
    check("float", SdfValueTypeNames->Float, VtValue(2.0f), false);
    check("boolean", SdfValueTypeNames->Bool, VtValue(true), false);
    check("text", SdfValueTypeNames->String, VtValue(std::string("2")), false);
    check("wide", SdfValueTypeNames->Int64, VtValue(int64_t(2)), false);
    std::cout << "Typed USD dielectric settings: zero, positive, five invalid types passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
