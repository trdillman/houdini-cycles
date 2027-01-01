// SPDX-License-Identifier: Apache-2.0
#include "render_delegate.h"
#include "session.h"
#include "scene/film.h"
#include "scene/integrator.h"
#include "scene/pass.h"
#include "scene/scene.h"
#include "session/session.h"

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
    using namespace PXR_NS;
    using namespace HdCycles;
    CyclesPassMapping mapping;
    Require(ResolveCyclesPassMapping(TfToken("LIGHTGROUP:Key light"), mapping) &&
                mapping.type == ccl::PASS_COMBINED && mapping.isLightgroup && !mapping.isLpe &&
                mapping.lightgroup == "Key light" && mapping.mode == ccl::PassMode::NOISY,
            "Lightgroup source did not preserve its exact native label");
    Require(!ResolveCyclesPassMapping(TfToken("lightgroup"), mapping),
            "A prefix without its separator was accepted as a group");
    const auto binding = [](const char *name, const char *source, bool denoise = false) {
      HdRenderPassAovBinding result;
      result.aovName = TfToken(name);
      result.aovSettings[TfToken("sourceName")] = VtValue(std::string(source));
      result.aovSettings[TfToken("sourceType")] = VtValue(TfToken("raw"));
      result.aovSettings[TfToken("driver:parameters:aov:cycles:denoise")] = VtValue(denoise);
      return result;
    };
    const auto alias = binding("color", "lightgroup:Key light");
    Require(ResolveAovBindingPassMapping(alias, mapping) && mapping.isLightgroup &&
                mapping.lightgroup == "Key light", "Authored source lost precedence over color");
    HdRenderSettingsMap settings;
    settings[HdCyclesRenderSettingsTokens->device] = VtValue(TfToken("CPU"));
    HdCyclesDelegate delegate(settings);
    auto *param = static_cast<HdCyclesSession *>(delegate.GetRenderParam());
    auto *scene = param->session->scene.get();
    scene->integrator->set_use_denoise(true);
    scene->integrator->set_denoiser_type(ccl::DENOISER_OPENIMAGEDENOISE);
    Require(ccl::Film::use_lightgroup_denoise(scene->integrator),
            "Spatial denoiser does not expose requested lightgroup passes");
    const auto find = [&](const std::string &name) -> const ccl::Pass * {
      const ccl::ustring identity(param->GetAovPassName(name));
      for (const auto *pass : scene->passes) {
        if (pass->get_name() == identity) return pass;
      }
      return nullptr;
    };
    {
      const ccl::thread_scoped_lock lock(scene->mutex);
      param->SyncAovBindings({binding("color", "color"), binding("key", "lightgroup:Key light"),
          binding("key_alias", "lightgroup:Key light"), binding("fill", "lightgroup:fill"),
          binding("key_denoise", "lightgroup:Key light", true), binding("lpe", "lpe:C<RD>L")});
    }
    Require(param->GetAovBindingsError().empty(), "Valid group bindings were rejected");
    const auto *key = find("key"), *fill = find("fill"), *denoised = find("key_denoise");
    Require(key && key->get_type() == ccl::PASS_COMBINED &&
                key->get_lightgroup() == ccl::ustring("Key light") &&
                key->get_mode() == ccl::PassMode::NOISY,
            "Native film has no requested noisy lightgroup pass");
    Require(fill && fill != key && fill->get_lightgroup() == ccl::ustring("fill"),
            "Different group labels aliased native storage");
    Require(find("key_alias") == key, "Identical noisy lightgroup aliases were not reused");
    Require(denoised && denoised != key && denoised->get_mode() == ccl::PassMode::DENOISED &&
                denoised->get_lightgroup() == key->get_lightgroup(),
            "Requested group denoising lost its distinct native pass identity");
    Require(find("color") && find("color")->get_lightgroup().empty(),
            "Beauty was replaced with a lightgroup pass");
    Require(find("lpe") && find("lpe")->get_type() == ccl::PASS_LPE,
            "Lightgroup routing changed arbitrary LPE allocation");
    {
      const ccl::thread_scoped_lock lock(scene->mutex);
      param->SyncAovBindings({alias, binding("alpha", "alpha")});
    }
    Require(find("color") && find("color")->get_lightgroup() == ccl::ustring("Key light") &&
                find("alpha") && find("alpha")->get_lightgroup().empty(),
            "A group named color suppressed the separate beauty alpha pass");
    {
      const ccl::thread_scoped_lock lock(scene->mutex);
      param->SyncAovBindings({binding("color", "color"), binding("alpha", "lightgroup:fill")});
    }
    Require(find("alpha") && find("alpha")->get_lightgroup() == ccl::ustring("fill"),
            "A group named alpha was discarded by beauty alpha reuse");
    const auto passCount = scene->passes.size();
    {
      const ccl::thread_scoped_lock lock(scene->mutex);
      param->SyncAovBindings({binding("invalid", "lightgroup:")});
    }
    Require(param->GetAovBindingsError().find("nonempty lightgroup:<name>") != std::string::npos &&
                scene->passes.size() == passCount && find("alpha"),
            "Empty group silently read beauty or mutated the active film");
    std::cout << "Native Hydra lightgroup mapping, film identity, aliases and denoising passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
