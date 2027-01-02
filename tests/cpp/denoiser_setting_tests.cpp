// SPDX-License-Identifier: Apache-2.0
#include "render_delegate.h"
#include "session.h"
#include "scene/integrator.h"
#include "scene/scene.h"
#include "session/session.h"

#include <iostream>
#include <stdexcept>

int main()
{
  try {
    using namespace PXR_NS;
    HdRenderSettingsMap settings;
    settings[HdCycles::HdCyclesRenderSettingsTokens->device] = VtValue(TfToken("CPU"));
    HdCycles::HdCyclesDelegate delegate(settings);
    auto *param = static_cast<HdCycles::HdCyclesSession *>(delegate.GetRenderParam());
    const auto check = [&](const char *token, ccl::DenoiserType expected) {
      delegate.SetRenderSetting(TfToken("cycles:denoiser"), VtValue(TfToken(token)));
      if (param->session->scene->integrator->get_denoiser_type() != expected)
        throw std::runtime_error("Explicit denoiser selection changed native type");
    };
    check("dLsS", ccl::DENOISER_DLSS);
    bool advertised = false;
    for (const auto &descriptor : delegate.GetRenderSettingDescriptors()) {
      if (descriptor.key == TfToken("cycles:denoiser")) {
        advertised = descriptor.defaultValue == VtValue(TfToken("DLSS"));
      }
    }
    if (!advertised) throw std::runtime_error("Descriptor mislabels the explicit DLSS selection");
    check("OIDN", ccl::DENOISER_OPENIMAGEDENOISE);
    check("OPTIX", ccl::DENOISER_OPTIX);
    check("DLSS", ccl::DENOISER_DLSS);
    delegate.SetRenderSetting(TfToken("cycles:denoiser"), VtValue(TfToken("NONE")));
    if (param->session->scene->integrator->get_use_denoise())
      throw std::runtime_error("NONE did not disable denoising");
    std::cout << "Explicit denoiser routing passed (CPU control plane; no render)\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
