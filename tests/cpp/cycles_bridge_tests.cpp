// SPDX-License-Identifier: Apache-2.0
#include "cycles_bridge/interactive_policy.h"
#include "cycles_bridge/aov_cryptomatte_registry.h"
#include "cycles_bridge/device_session_manager.h"
#include "cycles_bridge/tx_cache_manager.h"
#include "cycles_bridge/volume_bridge.h"

#ifdef NDEBUG
#  undef NDEBUG
#endif
#include <cassert>
#include <filesystem>
#include <iostream>
#include <array>
#include <optional>

using namespace houdini_cycles::bridge;

static void TestInteractiveTransitions()
{
  struct Camera {
    float aperture = 0;
    int width = 0, height = 0;
    void set_aperturesize(float value) { aperture = value; }
    void set_full_width(int value) { width = value; }
    void set_full_height(int value) { height = value; }
  } camera;
  set_lens_aperture(camera, 50, 2);
  assert(camera.aperture == 12.5f);
  set_lens_aperture(camera, 50, 0);
  assert(camera.aperture == 0);

  struct Window {
    std::array<int, 2> size;
    auto GetSize() const { return size; }
  };
  struct Framing { Window displayWindow, dataWindow; };
  Framing film{{{1920, 1080}}, {{1920, 1080}}};
  set_projection_extent(camera, film);
  film.dataWindow = Window{{380, 640}};
  set_projection_extent(camera, film);
  assert(camera.width == 1920 && camera.height == 1080);

  struct Binding { int *renderBuffer; int aovName; };
  int clears = 0;
  for (Binding binding : {Binding{&clears, 1}, Binding{nullptr, 0}, Binding{&clears, 1},
                          Binding{&clears, 2}, Binding{nullptr, 0}}) {
    clear_inspection_resource(binding, 1, [](int *counter) { ++*counter; });
  }
  assert(clears == 1);

  struct Lens { std::string source_path; int mm; };
  struct Snapshot { double frame; std::optional<Lens> camera; };
  Snapshot active{1, Lens{"/obj/cam", 35}}, next{2, Lens{"/obj/cam", 85}};
  retain_viewer_camera(next, active);
  assert(next.camera->mm == 85);
  active.camera->source_path = "/obj/__cycles_scene_viewer_camera__";
  retain_viewer_camera(next, active);
  assert(next.camera->mm == 35);
}

int main() {
  TestInteractiveTransitions();
  // 1. Device policy: strict GPU attribution (no silent CPU fallback)
  {
    DeviceRequest req;
    req.backend = DeviceBackend::OptiX;
    req.allow_cpu_fallback = false;
    auto res = validate_device_request(req, {DeviceBackend::CPU});
    assert(!res.ok);

    req.allow_cpu_fallback = true;
    auto res_fallback = validate_device_request(req, {DeviceBackend::CPU});
    assert(res_fallback.ok);

    req.allow_cpu_fallback = false;
    auto res_ok = validate_device_request(req, {DeviceBackend::OptiX, DeviceBackend::CUDA});
    assert(res_ok.ok);
  }

  // 2. AOV & Cryptomatte registry: R124 Depth always float32 + contiguous Cryptomatte layers
  {
    AovPassSpec depth_spec;
    std::string err;
    assert(resolve_aov_pass("depth", /*prefer_half=*/true, &depth_spec, &err));
    assert(depth_spec.cycles_pass == "depth");
    assert(depth_spec.data_type == AovDataType::Float);
    assert(depth_spec.force_float32);

    AovPassSpec lg_spec;
    assert(resolve_aov_pass("lightgroup:key_sun", /*prefer_half=*/true, &lg_spec, &err));
    assert(lg_spec.cycles_pass == "combined");
    assert(lg_spec.light_group == "key_sun");

    CryptomatteLayer layer;
    assert(parse_cryptomatte_aov("cryptomatte_object", &layer) && layer.type == "object" && layer.layer == 0);
    assert(parse_cryptomatte_aov("cryptomatte_object01", &layer) && layer.layer == 1);
    assert(!parse_cryptomatte_aov("cryptomatte_object00", &layer));

    int depth = cryptomatte_aov_depth({"cryptomatte_object", "cryptomatte_object01"}, &err);
    assert(depth == 2);
    assert(cryptomatte_aov_depth({"cryptomatte_object", "cryptomatte_object02"}, &err) == -1);
  }

  // 3. Volume bridge validation & velocity detection
  {
    VolumeObjectSpec vol;
    vol.prim_path = "/World/Pyro";
    vol.step_rate = 0.5f;
    vol.grids.push_back({"density", "", false, true});
    vol.grids.push_back({"vel", "", true, true});
    std::string err;
    assert(validate_volume_spec(vol, &err));
    assert(has_velocity_grid(vol));
  }

  // 4. OIIO .tx cache resolution
  {
    TxCacheConfig cfg;
    cfg.cache_dir = std::filesystem::temp_directory_path() / "houdini_cycles_tx_test";
    auto tx = resolve_tx_texture("C:/textures/albedo.png", "sRGB", cfg);
    assert(tx.is_tx);
    assert(tx.resolved_path.extension() == ".tx");
    assert(tx.needs_generation);
    assert(!tx.maketx_args.empty());
  }

  std::cout << "cycles_bridge_tests: PASS\n";
  return 0;
}
