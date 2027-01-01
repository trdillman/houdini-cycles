// SPDX-License-Identifier: Apache-2.0
// Independent native Ptex/HDK image writer for packaged renderer comparisons.
#include <IMG/IMG_File.h>
#include <PXL/PXL_Raster.h>
#include <Ptexture.h>
#include <array>
#include <cmath>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <vector>

namespace fs = std::filesystem;
using Pixel = std::array<float, 4>;

void Require(bool value, const char *message)
{
  if (!value)
    throw std::runtime_error(message);
}

template<class Function> void Image(const fs::path &path, int width, int height, Function function)
{
  PXL_Raster raster(PACK_RGBA, PXL_FLOAT32, width, height);
  auto *pixels = static_cast<float *>(raster.getPixels());
  for (int y = 0; y < height; ++y)
    for (int x = 0; x < width; ++x) {
      const Pixel p = function(x, y);
      for (int c = 0; c < 4; ++c)
        pixels[4 * (y * width + x) + c] = p[c];
    }
  Require(IMG_File::writeImage(path.string().c_str(), raster), "write real HDR image fixture");
}

Pixel Pattern(float u, float v, int revision, bool fine)
{
  const float wave = fine ? float((int(u * 128) + int(v * 128)) % 2) : u * u;
  return Pixel{0.5f + 2.0f * wave + revision, 0.2f + v * v, 0.3f + u, 0.4f + 0.2f * v};
}

void PtexPattern(const fs::path &path, bool fine, int revision)
{
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexWriter> writer(Ptex::PtexWriter::open(
      path.string().c_str(), Ptex::mt_quad, Ptex::dt_float, 4, 3, 2, error));
  Require(writer.get(), "open native quad Ptex writer");
  for (int face = 0; face < 2; ++face) {
    const int log = fine ? 7 : (face ? 5 : 3), r = 1 << log;
    int neighbors[4] = {-1, -1, -1, -1}, edges[4] = {};
    neighbors[face ? 3 : 1] = 1 - face;
    edges[face ? 3 : 1] = face ? 1 : 3;
    Ptex::FaceInfo info(Ptex::Res(log, log), neighbors, edges);
    std::vector<float> pixels(size_t(r * r * 4));
    for (int y = 0; y < r; ++y)
      for (int x = 0; x < r; ++x) {
        const Pixel p = Pattern(face + (x + .5f) / r, (y + .5f) / r, revision, fine);
        for (int c = 0; c < 4; ++c)
          pixels[4 * (y * r + x) + c] = p[c];
      }
    Require(writer->writeFace(face, info, pixels.data()), "write native quad Ptex face");
  }
  Require(writer->close(error), "close native quad Ptex");
}

void Bake(const fs::path &source, const fs::path &destination, bool footprint)
{
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexTexture> texture(
      Ptex::PtexTexture::open(source.string().c_str(), error));
  Require(texture.get(), "open native Ptex reference source");
  Ptex::PtexPtr<Ptex::PtexFilter> filter(Ptex::PtexFilter::getFilter(
      texture.get(), Ptex::PtexFilter::Options(Ptex::PtexFilter::f_bilinear)));
  // The scene is orthographic, exactly four by two units at 160 by 80
  // pixels. Each face covers two by two units: both UV derivatives are 1/80.
  Image(destination, 2048, 1024, [&](int x, int y) {
    const float u = (x + .5f) / 1024, v = (y + .5f) / 1024;
    Pixel result;
    const float d = footprint ? 1.0f / 80 : 0;
    filter->eval(result.data(), 0, 4, int(u), u - int(u), v, d, 0, 0, d);
    return result;
  });
}

void ConstantPtex(const fs::path &path, bool triangle, const std::vector<Pixel> &colors)
{
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexWriter> writer(
      Ptex::PtexWriter::open(path.string().c_str(),
                             triangle ? Ptex::mt_triangle : Ptex::mt_quad,
                             Ptex::dt_float,
                             4,
                             3,
                             int(colors.size()),
                             error));
  Require(writer.get(), "open native constant Ptex writer");
  for (size_t face = 0; face < colors.size(); ++face) {
    Ptex::FaceInfo info(Ptex::Res(3, 3));
    Require(writer->writeConstantFace(int(face), info, colors[face].data()),
            "write native constant face");
  }
  Require(writer->close(error), "close native constant Ptex");
}

int main(int argc, char **argv)
{
  try {
    Require(argc >= 2, "usage: texture_runtime_fixtures DIRECTORY [REVISION]");
    const fs::path directory(argv[1]);
    const int revision = argc > 2 ? std::stoi(argv[2]) : 0;
    fs::create_directories(directory);
    for (bool fine : {false, true}) {
      const std::string name = fine ? "footprint" : "seams";
      PtexPattern(directory / (name + ".ptx"), fine, revision);
      Bake(directory / (name + ".ptx"), directory / (name + "_reference.exr"), fine);
    }
    ConstantPtex(directory / "triangles.ptx", true, {{2, .1f, .2f, 1}, {.1f, 1.5f, .3f, 1}});
    ConstantPtex(directory / "ngon.ptx",
                 false,
                 {{3, 0, 3, 1},
                  {.1f, 2, .3f, 1},
                  {2, .2f, .1f, 1},
                  {2, .2f, .1f, 1},
                  {2, .2f, .1f, 1},
                  {2, .2f, .1f, 1},
                  {2, .2f, .1f, 1}});
    Image(directory / "raster.exr", 128, 64, [&](int x, int y) {
      return Pattern((x + .5f) / 64, (y + .5f) / 64, revision, false);
    });
    Image(directory / "raster.rat", 128, 64, [&](int x, int y) {
      return Pattern((x + .5f) / 64, (y + .5f) / 64, revision, false);
    });
    for (int tile = 0; tile < 2; ++tile)
      for (const char *extension : {"rat", "exr"}) {
        const auto write = [&](const fs::path &path) {
          Image(path, 64, 64, [&](int x, int y) {
            return Pattern(tile + (x + .5f) / 64, (y + .5f) / 64, revision, false);
          });
        };
        write(directory / ("tiles." + std::to_string(1001 + tile) + "." + extension));
        write(directory / ("uvtile.u" + std::to_string(tile + 1) + "_v1." + extension));
      }
    std::cout
        << "texture_runtime_fixtures: native Ptex references and HDR RAT/UDIM/UVTILE revision "
        << revision << " written\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
