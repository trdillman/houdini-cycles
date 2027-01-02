/* SPDX-License-Identifier: Apache-2.0 */
#include "device_policy.h"
#include <cstdlib>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>
using namespace ccl::houdini;
void Check(bool value)
{
  if (!value) { std::cerr << "device policy assertion failed\n"; std::exit(1); }
}
int main()
{
  const std::vector<DirectDeviceType> types = {DirectDeviceType::CUDA, DirectDeviceType::OPTIX,
      DirectDeviceType::HIP, DirectDeviceType::HIPRT, DirectDeviceType::METAL,
      DirectDeviceType::ONEAPI, DirectDeviceType::CPU};
  const std::vector<std::string> names = {"CUDA", "OPTIX", "HIP", "HIPRT", "METAL", "ONEAPI", "CPU"};
  std::vector<AvailableDevice> available;
  for (size_t i = 0; i < types.size(); ++i) {
    Check(direct_device_type_from_menu_index(int(i)) == types[i]);
    Check(direct_device_type_name(types[i]) == names[i]);
    available.push_back({types[i], "same-id", names[i]});
  }
  for (const auto type : types) {
    Check(select_exact_device({type, "same-id"}, available).type == type);
    bool failed = false;
    try { (void)select_exact_device({type, "missing"}, available); }
    catch (const std::invalid_argument &) { failed = true; }
    Check(failed);
  }
  for (int index : {-1, 7, 100}) {
    bool failed = false;
    try { (void)direct_device_type_from_menu_index(index); }
    catch (const std::invalid_argument &) { failed = true; }
    Check(failed);
  }
  bool failed = false;
  try { (void)select_exact_device({DirectDeviceType::CPU, ""}, available); }
  catch (const std::invalid_argument &) { failed = true; }
  Check(failed);
}
