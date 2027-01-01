// SPDX-License-Identifier: Apache-2.0
#include "scene/image_ptex.h"
#include "util/image_metadata.h"
#include "util/progress.h"

#include <Ptexture.h>
#include <atomic>
#include <cmath>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <vector>

using namespace ccl;
namespace fs = std::filesystem;

void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}

void WriteFixture(const fs::path &path, bool triangle, float intensity)
{
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexWriter> writer(Ptex::PtexWriter::open(path.string().c_str(),
      triangle ? Ptex::mt_triangle : Ptex::mt_quad, Ptex::dt_float, 4, 3, 2, error));
  Require(writer.get() != nullptr, "Ptex writer opens against installed runtime ABI");
  for (int face = 0; face < 2; ++face) {
    int neighbors[4] = {-1, -1, -1, -1};
    int edges[4] = {0, 0, 0, 0};
    if (!triangle) {
      neighbors[face == 0 ? 1 : 3] = 1 - face;
      edges[face == 0 ? 1 : 3] = face == 0 ? 3 : 1;
    }
    Ptex::FaceInfo info(Ptex::Res(2, 2), neighbors, edges);
    float pixels[4 * 4 * 4];
    for (int i = 0; i < 16; ++i) {
      pixels[4 * i] = face == 0 ? intensity + float(i) / 16.0f : 0.0f;
      pixels[4 * i + 1] = face == 1 ? intensity + float(i) / 16.0f : 0.0f;
      pixels[4 * i + 2] = 0.25f;
      pixels[4 * i + 3] = 0.5f;
    }
    Require(writer->writeFace(face, info, pixels), "write Ptex face pixels");
  }
  Require(writer->close(error), "close Ptex fixture");
}

void CheckFixture(const fs::path &path, bool triangle)
{
  std::atomic<int> load_failures{0}, tx_failures{0};
  ImageLoaderParams params{.use_texture_cache = false,
      .auto_texture_cache = false, .colorspace = u_colorspace_data,
      .alpha_type = IMAGE_ALPHA_CHANNEL_PACKED,
      .load_failure_num = load_failures, .tx_failure_num = tx_failures};
  Progress progress;
  for (int border : {1, 2}) {
    PtexImageLoader atlas(path.string(), PtexImageLoader::ATLAS, border);
    PtexImageLoader table(path.string(), PtexImageLoader::TABLE, border);
    ImageMetaData am, tm;
    Require(atlas.load_metadata(am, params, progress), "decode Ptex atlas metadata");
    Require(table.load_metadata(tm, params, progress), "decode Ptex face table metadata");
    Require(tm.ptex_triangle == triangle, "preserve Ptex mesh type");
    Require(tm.ptex_num_faces == 2, "exact Ptex face count excludes table padding");
    Require(tm.ignore_resolution_limit && tm.width * tm.height >= 2,
            "face IDs survive image resolution limits");
    Require(am.type == IMAGE_DATA_TYPE_FLOAT4 && am.channels == 4, "float RGBA atlas");
    am.colorspace = u_colorspace_data;
    am.is_unassociated_alpha = false;
    std::vector<float> pixels(size_t(am.width * am.height * 4));
    std::vector<float> rectangles(size_t(tm.width * tm.height * 4));
    Require(atlas.load_pixels(am, pixels.data()), "decode Ptex face pixels");
    Require(table.load_pixels(tm, rectangles.data()), "decode Ptex table pixels");
    for (int face = 0; face < 2; ++face) {
      const auto *rect = &rectangles[4 * face];
      const int x = int(std::round(rect[0] * am.width));
      const int y = int(std::round(rect[1] * am.height));
      const auto *sample = &pixels[4 * (size_t(y) * am.width + x)];
      Require(sample[face] >= 2.0f && sample[1 - face] == 0.0f,
              "Ptex face IDs address distinct HDR pixels");
      Require(sample[2] == 0.25f && sample[3] == 0.5f, "Ptex channels/alpha preserved");
      if (triangle) {
        const int w = int(std::round(rect[2] * am.width));
        const int h = int(std::round(rect[3] * am.height));
        Require(w == 8 && h == 8, "triangle atlas retains both sub-triangle samples");
        for (int original = 0; original < 16; ++original) {
          bool found = false;
          for (int iy = 0; iy < h; ++iy) {
            for (int ix = 0; ix < w; ++ix) {
              found |= pixels[4 * (size_t(y + iy) * am.width + x + ix) + face] ==
                       2.0f + float(original) / 16.0f;
            }
          }
          Require(found, "every packed Ptex triangle texel survives atlas conversion");
        }
      }
      if (!triangle && face == 0) {
        const int w = int(std::round(rect[2] * am.width));
        const auto *neighbor = &pixels[4 * (size_t(y + 1) * am.width + x + w)];
        Require(neighbor[0] == 0.0f && neighbor[1] >= 2.0f,
                "quad edge border reads adjacent Ptex face");
      }
    }
  }
  Require(load_failures == 0 && tx_failures == 0, "Ptex decoder reports no failures");
}

void CheckDeclaredAlpha(const fs::path &directory, int channels, int alpha)
{
  const auto path = directory / ("channels-" + std::to_string(channels) + ".ptx");
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexWriter> writer(Ptex::PtexWriter::open(path.string().c_str(),
      Ptex::mt_quad, Ptex::dt_float, channels, alpha, 1, error));
  Require(writer.get() != nullptr, "open extra-channel Ptex fixture");
  const float rgba_extra[] = {2.0f, 3.0f, 4.0f, 99.0f, 0.25f};
  const float gray_alpha[] = {2.0f, 0.25f};
  Require(writer->writeConstantFace(0, Ptex::FaceInfo(Ptex::Res(2, 2)),
      channels == 2 ? gray_alpha : rgba_extra), "write declared Ptex alpha fixture");
  Require(writer->close(error), "close declared Ptex alpha fixture");
  std::atomic<int> lf{0}, tf{0};
  ImageLoaderParams params{.colorspace = u_colorspace_data,
      .alpha_type = IMAGE_ALPHA_CHANNEL_PACKED, .load_failure_num = lf, .tx_failure_num = tf};
  Progress progress;
  PtexImageLoader loader(path.string(), PtexImageLoader::ATLAS);
  ImageMetaData metadata;
  Require(loader.load_metadata(metadata, params, progress), "load declared alpha metadata");
  metadata.colorspace = u_colorspace_data;
  metadata.is_unassociated_alpha = false;
  Require(metadata.channels == 4, "gray/extra channels map to RGBA");
  std::vector<float> pixels(size_t(metadata.width * metadata.height * 4));
  Require(loader.load_pixels(metadata, pixels.data()), "load declared alpha pixels");
  Require(pixels[0] == 2.0f && pixels[3] == 0.25f, "honor declared Ptex alpha index");
  Require(pixels[1] == (channels == 2 ? 2.0f : 3.0f) &&
          pixels[2] == (channels == 2 ? 2.0f : 4.0f), "map grayscale and color channels");
}

int main(int argc, char **argv)
{
  try {
    const fs::path directory = argc > 1 ? fs::path(argv[1]) :
        fs::temp_directory_path() / "hdcycles-ptex-native-test";
    fs::create_directories(directory);
    for (bool triangle : {false, true}) {
      const auto path = directory / (triangle ? "triangles.ptx" : "adjacent_quads.ptx");
      WriteFixture(path, triangle, 2.0f);
      CheckFixture(path, triangle);
      const PtexImageLoader before(path.string(), PtexImageLoader::ATLAS);
      // Change file size as well as values to avoid timestamp resolution dependence.
      Ptex::String error;
      Ptex::PtexPtr<Ptex::PtexWriter> editor(Ptex::PtexWriter::edit(path.string().c_str(), true,
          triangle ? Ptex::mt_triangle : Ptex::mt_quad, Ptex::dt_float, 4, 3, 2, error));
      Require(editor.get() != nullptr, "open Ptex for reload edit");
      editor->writeMeta("reload-version", "changed pixels are a different image identity");
      Require(editor->close(error), "close edited Ptex");
      Require(!before.equals(PtexImageLoader(path.string(), PtexImageLoader::ATLAS)),
              "Ptex disk edits invalidate image identity");
    }
    CheckDeclaredAlpha(directory, 2, 1);
    CheckDeclaredAlpha(directory, 5, 4);
    std::cout << "ptex_image_loader_tests: real quad/triangle HDR/alpha atlases, borders and reload passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
