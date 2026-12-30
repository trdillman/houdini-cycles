// SPDX-License-Identifier: Apache-2.0
#pragma once

namespace houdini_cycles::bridge {

template<class Camera, class Framing>
void set_projection_extent(Camera &camera, const Framing &framing)
{
  // A crop limits the pixel work, while projection still spans the full film.
  const auto size = framing.displayWindow.GetSize();
  camera.set_full_width(int(size[0]));
  camera.set_full_height(int(size[1]));
}

template<class Camera>
void set_lens_aperture(Camera &camera, float focal_length, float f_stop)
{
  camera.set_aperturesize(f_stop > 0.0f ? focal_length / (2.0f * f_stop) : 0.0f);
}

template<class Binding, class Token, class Clear>
void clear_inspection_resource(const Binding &binding, const Token &beauty, Clear clear)
{
  if (binding.renderBuffer && binding.aovName != beauty) {
    clear(binding.renderBuffer);
  }
}

template<class Snapshot>
void retain_viewer_camera(Snapshot &incoming, const Snapshot &active)
{
  if (incoming.frame == active.frame ||
      (active.camera && active.camera->source_path == "/obj/__cycles_scene_viewer_camera__")) {
    incoming.camera = active.camera;
  }
}

}  // namespace houdini_cycles::bridge
