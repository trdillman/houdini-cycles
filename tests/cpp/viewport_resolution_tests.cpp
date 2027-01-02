// SPDX-License-Identifier: Apache-2.0
#include "viewport_resolution.h"
#include <iostream>
#include <stdexcept>

namespace {
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}
}

int main()
{
  try {
    using namespace HdCycles;
    auto layout = MakeViewportUploadLayout(1919, 1079, 480, 270);
    Require(layout.valid && layout.NeedsUpscale() && layout.effective_width == 480 &&
            layout.effective_height == 270 && layout.storage_bytes == 1919ULL * 1079 * 8,
            "Odd viewport dimensions must retain full allocation and exact effective region");
    Require(!MakeViewportUploadLayout(100, 100, 101, 25).valid,
            "Oversized effective images must not cause PBO out-of-bounds access");
    Require(!MakeViewportUploadLayout(0, 100, 1, 25).valid, "Empty images must fail closed");
    Require(!MakeViewportUploadLayout(100, 100, 0, 0).valid, "Unready uploads must fail closed");
    Require(!MakeViewportUploadLayout(1920, 1080, 1920, 1080).NeedsUpscale(),
            "Full resolution must bypass the scaling texture");
    NavigationResolutionState state;
    NavigationView view;
    view.width = 1919;
    view.height = 1079;
    Require(state.Update(view, 0, 1, 4) == 1, "Initial display must keep requested quality");
    view.world_to_view[12] = 1;
    Require(state.Update(view, 10, 1, 4) == 4 && state.IsReduced(),
            "Actual camera movement must enter low-resolution navigation");
    Require(state.Update(view, 209, 1, 4) == 4,
            "A low-sample image must not finish navigation before the idle grace");
    Require(state.Update(view, 210, 1, 4) == 1 && !state.IsReduced(),
            "Idle camera must restore requested base resolution");
    view.projection[0] = 2;
    Require(state.Update(view, 300, 2, 8) == 8, "Lens changes also affect navigation");
    Require(state.Update(view, 310, 4, 1) == 4 && !state.IsReduced(),
            "Disabling navigation must immediately restore the current user setting");
    view.width++;
    Require(state.Update(view, 400, 1, 4) == 4, "Viewport resize must update navigation resolution");
    Require(state.Update(view, 0, 1, 4) == 4 && state.Update(view, 200, 1, 4) == 1,
            "Clock discontinuities must not underflow or strand low resolution");
    view.projection[0] = std::numeric_limits<double>::quiet_NaN();
    Require(state.Update(view, 300, 1, 4) == 1 && !state.IsReduced(),
            "Invalid camera state must not keep navigation active");
    std::cout << "viewport_resolution_tests: effective upload bounds and camera/idle transitions passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
