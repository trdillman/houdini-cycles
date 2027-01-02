// SPDX-License-Identifier: Apache-2.0
#include "scene/image_ptex.h"
#include "util/image_metadata.h"
#include "util/progress.h"
#include "util/ptex.h"

#include <Ptexture.h>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <vector>

using namespace ccl;
namespace fs = std::filesystem;

void Require(bool value, const char *message)
{
  if (!value)
    throw std::runtime_error(message);
}

#include "util/ptex_filter_types.h"
struct PtexAccess {
  const std::vector<float> *data;
  const std::vector<float> *table;
};
PtexRGBA ReadNativeTable(const PtexAccess &ctx, int index)
{
  Require(index >= 0 && size_t(index * 4 + 3) < ctx.table->size(), "native Ptex table address");
  const float *p = ctx.table->data() + index * 4;
  PtexRGBA result;
  result.x = p[0];
  result.y = p[1];
  result.z = p[2];
  result.w = p[3];
  return result;
}
PtexRGBA ReadNativeData(const PtexAccess &ctx, int index)
{
  Require(index >= 0 && size_t(index * 4 + 3) < ctx.data->size(), "native Ptex data address");
  const float *p = ctx.data->data() + index * 4;
  PtexRGBA result;
  result.x = p[0];
  result.y = p[1];
  result.z = p[2];
  result.w = p[3];
  return result;
}
#define PTEX_READ_TABLE(ctx, index) ReadNativeTable(ctx, index)
#define PTEX_READ_DATA(ctx, index) ReadNativeData(ctx, index)
#include "util/ptex_filter.h"

size_t native_reference_samples = 0;

void CheckNativeFilter(const fs::path &path, bool boundary = false)
{
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexTexture> source(Ptex::PtexTexture::open(path.string().c_str(), error));
  Require(source.get() != nullptr, "open native filter source");
  std::atomic<int> lf{0}, tf{0};
  ImageLoaderParams params{.colorspace = u_colorspace_data,
                           .alpha_type = IMAGE_ALPHA_CHANNEL_PACKED,
                           .load_failure_num = lf,
                           .tx_failure_num = tf};
  Progress progress;
  PtexImageLoader data_loader(path.string(), PtexImageLoader::FILTER_DATA);
  PtexImageLoader table_loader(path.string(), PtexImageLoader::FILTER_TABLE);
  ImageMetaData dm, tm;
  Require(data_loader.load_metadata(dm, params, progress) &&
              table_loader.load_metadata(tm, params, progress),
          "native filter transport metadata");
  dm.colorspace = u_colorspace_data;
  dm.is_unassociated_alpha = false;
  std::vector<float> data(size_t(dm.width * dm.height * 4));
  std::vector<float> table(size_t(tm.width * tm.height * 4));
  Require(data_loader.load_pixels(dm, data.data()) && table_loader.load_pixels(tm, table.data()),
          "native filter transport pixels");
  PtexAccess ctx{&data, &table};
  struct GpuSample {
    int32_t face, filter;
    float u, v, dxu, dxv, dyu, dyv, expected[4];
  };
  std::vector<GpuSample> gpu_samples;
  for (int mode : {0, 1, 2}) {
    Ptex::PtexPtr<Ptex::PtexFilter> reference(Ptex::PtexFilter::getFilter(
        source.get(),
        Ptex::PtexFilter::Options(mode == 0 ? Ptex::PtexFilter::f_point :
                                  mode == 1 ? Ptex::PtexFilter::f_bilinear :
                                              Ptex::PtexFilter::f_bspline)));
    for (int face = 0; face < source->numFaces(); face++) {
      const std::vector<float> us =
          boundary ? std::vector<float>{-1.25f, -0.005f, 0.0f, 0.5f, 1.0f, 1.005f, 2.5f} :
                     std::vector<float>{0.0f, 0.005f, 0.125f, 0.5f, 0.875f, 0.995f, 1.0f};
      const std::vector<float> vs = boundary ? us :
                                               std::vector<float>{
                                                   0.0f, 0.005f, 0.25f, 0.5f, 0.75f, 0.995f, 1.0f};
      const std::vector<float> widths = boundary ?
                                            std::vector<float>{0.0f, 0.002f, 0.7f, 4.0f, 32.0f} :
                                            std::vector<float>{0.0f, 0.1f, 0.3f, 0.7f, 1.3f};
      for (float u : us) {
        for (float v : vs) {
          for (float width : widths) {
            for (int orientation : {0, 1, 2}) {
              float dxu = width, dxv = width * 0.1f, dyu = width * 0.3f, dyv = width * 0.2f;
              if (orientation == 1) {
                std::swap(dxu, dxv);
                std::swap(dyu, dyv);
              }
              if (orientation == 2) {
                dxu = -0.6f * width;
                dxv = 0.8f * width;
                dyu = 0.02f * width;
                dyv = 0.015f * width;
              }
              if (source->meshType() == Ptex::mt_triangle && u + v > 1)
                continue;
              const auto actual = ptex_native_filter(ctx, face, u, v, dxu, dxv, dyu, dyv, mode);
              std::vector<float> native(size_t(source->numChannels()));
              reference->eval(
                  native.data(), 0, source->numChannels(), face, u, v, dxu, dxv, dyu, dyv);
              float expected[4];
              const int alpha = source->alphaChannel(),
                        colors = source->numChannels() - int(alpha >= 0);
              for (int c = 0; c < 3; c++) {
                const int color = colors == 1 ? 0 : c,
                          index = color + int(alpha >= 0 && color >= alpha);
                expected[c] = color < colors ? native[index] : 0;
              }
              expected[3] = alpha >= 0 ? native[alpha] : 1;
              GpuSample sample{face,
                               mode,
                               u,
                               v,
                               dxu,
                               dxv,
                               dyu,
                               dyv,
                               {expected[0], expected[1], expected[2], expected[3]}};
              gpu_samples.push_back(sample);
              native_reference_samples++;
              for (int c = 0; c < 4; c++) {
                if (!std::isfinite(ptex_component(actual, c)) || !std::isfinite(expected[c]) ||
                    std::abs(ptex_component(actual, c) - expected[c]) > 1e-4f)
                {
                  std::cerr << path.filename() << " native mode=" << mode << " face=" << face
                            << " uv=" << u << ',' << v << " footprint=" << width << " c=" << c
                            << " device=" << ptex_component(actual, c)
                            << " reference=" << expected[c] << '\n';
                  throw std::runtime_error("portable native Ptex filter differs");
                }
              }
            }
          }
        }
      }
    }
  }
  std::ofstream blob(path.string() + ".gpu.bin", std::ios::binary);
  const uint32_t header[] = {
      0x50545832, uint32_t(data.size()), uint32_t(table.size()), uint32_t(gpu_samples.size())};
  blob.write(reinterpret_cast<const char *>(header), sizeof(header));
  blob.write(reinterpret_cast<const char *>(data.data()),
             std::streamsize(data.size() * sizeof(float)));
  blob.write(reinterpret_cast<const char *>(table.data()),
             std::streamsize(table.size() * sizeof(float)));
  blob.write(reinterpret_cast<const char *>(gpu_samples.data()),
             std::streamsize(gpu_samples.size() * sizeof(GpuSample)));
  Require(blob.good(), "write native-reference GPU sample fixture");
}

void CheckCornerValence(const fs::path &directory, int valence, bool tangent)
{
  const auto path = directory /
                    ("corner-" + std::to_string(valence) + (tangent ? "-tan.ptx" : ".ptx"));
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexWriter> writer(Ptex::PtexWriter::open(
      path.string().c_str(), Ptex::mt_quad, Ptex::dt_float, 4, 3, valence, error));
  Require(writer.get() != nullptr, "open extraordinary vertex fixture");
  if (tangent)
    writer->setEdgeFilterMode(Ptex::efm_tanvec);
  for (int face = 0; face < valence; face++) {
    int neighbors[4] = {(face + 1) % valence, -1, -1, (face + valence - 1) % valence};
    int edges[4] = {3, 0, 0, 0};
    Ptex::FaceInfo info(Ptex::Res(3, 2), neighbors, edges);
    float pixels[8 * 4 * 4];
    for (int y = 0; y < 4; y++)
      for (int x = 0; x < 8; x++) {
        float *p = pixels + 4 * (y * 8 + x);
        p[0] = face + float(x * x) / 64;
        p[1] = float(face * face + y * y) / 16;
        p[2] = float(x + 2 * y + face) / 16;
        p[3] = 1;
      }
    Require(writer->writeFace(face, info, pixels), "write extraordinary vertex face");
  }
  Require(writer->close(error), "close extraordinary vertex fixture");
  writer.reset();
  CheckNativeFilter(path);
}

void CheckTriangleRing(const fs::path &directory, int valence, bool constant)
{
  const auto path = directory / ("triangle-corner-" + std::to_string(valence) +
                                 (constant ? "-constant.ptx" : ".ptx"));
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexWriter> writer(Ptex::PtexWriter::open(
      path.string().c_str(), Ptex::mt_triangle, Ptex::dt_float, 4, 3, valence, error));
  Require(writer.get() != nullptr, "open triangle native filter fixture");
  for (int face = 0; face < valence; face++) {
    const int log = face % 3 + 1, r = 1 << log;
    int neighbors[4] = {(face + 1) % valence, -1, (face + valence - 1) % valence, -1};
    int edges[4] = {2, 0, 0, 0};
    Ptex::FaceInfo info(Ptex::Res(log, log), neighbors, edges);
    std::vector<float> pixels(size_t(r * r * 4));
    for (int y = 0; y < r; y++)
      for (int x = 0; x < r; x++) {
        float *p = pixels.data() + 4 * (y * r + x);
        p[0] = face + float(x * x) / 64;
        p[1] = float(face * face + y * y) / 16;
        p[2] = float(x + 2 * y + face) / 16;
        p[3] = 1;
      }
    Require(constant ? writer->writeConstantFace(face, info, pixels.data()) :
                       writer->writeFace(face, info, pixels.data()),
            "write triangle filter fixture");
  }
  Require(writer->close(error), "close triangle filter fixture");
  writer.reset();
  CheckNativeFilter(path);
}

void CheckNativeStorage(const fs::path &directory, Ptex::DataType type, int channels, int alpha)
{
  const auto path = directory /
                    ("storage-" + std::to_string(type) + "-" + std::to_string(channels) + ".ptx");
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexWriter> writer(Ptex::PtexWriter::open(
      path.string().c_str(), Ptex::mt_quad, type, channels, alpha, 1, error));
  Require(writer.get() != nullptr, "open native Ptex storage fixture");
  std::vector<float> values(size_t(8 * 4 * channels));
  for (int y = 0; y < 4; y++)
    for (int x = 0; x < 8; x++)
      for (int c = 0; c < channels; c++)
        values[(y * 8 + x) * channels + c] = float((x * x + 3 * y * y + 5 * c) % 64) / 64;
  std::vector<unsigned char> bytes(values.size() * Ptex::DataSize(type));
  Ptex::ConvertFromFloat(bytes.data(), values.data(), type, int(values.size()));
  Require(writer->writeFace(0, Ptex::FaceInfo(Ptex::Res(3, 2)), bytes.data()),
          "write Ptex storage fixture");
  Require(writer->close(error), "close Ptex storage fixture");
  writer.reset();
  CheckNativeFilter(path);
}

void CheckNativeBorders(const fs::path &directory)
{
  for (int u = 0; u < 3; u++)
    for (int v = 0; v < 3; v++) {
      const auto path = directory /
                        ("border-" + std::to_string(u) + "-" + std::to_string(v) + ".ptx");
      Ptex::String error;
      Ptex::PtexPtr<Ptex::PtexWriter> writer(Ptex::PtexWriter::open(
          path.string().c_str(), Ptex::mt_quad, Ptex::dt_float, 4, 3, 1, error));
      Require(writer.get() != nullptr, "open native border fixture");
      writer->setBorderModes(Ptex::BorderMode(u), Ptex::BorderMode(v));
      float pixels[8 * 4 * 4];
      for (int y = 0; y < 4; y++)
        for (int x = 0; x < 8; x++) {
          float *p = pixels + 4 * (y * 8 + x);
          p[0] = float(x * x) / 64;
          p[1] = float(y * y) / 16;
          p[2] = float(x + y) / 16;
          p[3] = 1;
        }
      Require(writer->writeFace(0, Ptex::FaceInfo(Ptex::Res(3, 2)), pixels),
              "write native border fixture");
      Require(writer->close(error), "close native border fixture");
      writer.reset();
      CheckNativeFilter(path, true);
    }
}

void CheckMixedNgon(const fs::path &directory)
{
  const auto path = directory / "quad_pentagon.ptx";
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexWriter> writer(Ptex::PtexWriter::open(
      path.string().c_str(), Ptex::mt_quad, Ptex::dt_float, 4, 3, 6, error));
  Require(writer.get() != nullptr, "open mixed quad/pentagon Ptex");
  for (int face = 0; face < 6; face++) {
    int neighbors[4] = {-1, -1, -1, -1}, edges[4] = {0, 0, 0, 0};
    if (face == 0) {
      neighbors[1] = 2;
      edges[1] = 3;
    }
    else {
      const int corner = face - 1;
      neighbors[1] = 1 + (corner + 1) % 5;
      edges[1] = 2;
      neighbors[2] = 1 + (corner + 4) % 5;
      edges[2] = 1;
      if (corner == 0) {
        neighbors[0] = 0;
        edges[0] = 1;
      }
      if (corner == 1) {
        neighbors[3] = 0;
        edges[3] = 1;
      }
    }
    Ptex::FaceInfo info(Ptex::Res(3, 3), neighbors, edges, face != 0);
    float pixels[8 * 8 * 4];
    for (int y = 0; y < 8; y++)
      for (int x = 0; x < 8; x++) {
        float *p = pixels + 4 * (y * 8 + x);
        p[0] = (face == 0 ? 2.0f : float(face) / 8) + float((x + y) % 2) / 4;
        p[1] = float(face % 3) / 2 + float(y * y) / 256;
        p[2] = float((face + 1) % 3) / 2 + float(x * x) / 256;
        p[3] = 1;
      }
    Require(writer->writeFace(face, info, pixels), "write mixed quad/pentagon Ptex face");
  }
  Require(writer->close(error), "close mixed quad/pentagon Ptex");
  writer.reset();
  CheckNativeFilter(path);
}

void WriteFixture(const fs::path &path, bool triangle, float intensity)
{
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexWriter> writer(
      Ptex::PtexWriter::open(path.string().c_str(),
                             triangle ? Ptex::mt_triangle : Ptex::mt_quad,
                             Ptex::dt_float,
                             4,
                             3,
                             2,
                             error));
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
  Ptex::String error;
  Ptex::PtexPtr<Ptex::PtexTexture> reference(
      Ptex::PtexTexture::open(path.string().c_str(), error));
  Require(reference.get() != nullptr, "open native Ptex point reference");
  Ptex::PtexPtr<Ptex::PtexFilter> point(Ptex::PtexFilter::getFilter(
      reference.get(), Ptex::PtexFilter::Options(Ptex::PtexFilter::f_point)));
  std::atomic<int> load_failures{0}, tx_failures{0};
  ImageLoaderParams params{.use_texture_cache = false,
                           .auto_texture_cache = false,
                           .colorspace = u_colorspace_data,
                           .alpha_type = IMAGE_ALPHA_CHANNEL_PACKED,
                           .load_failure_num = load_failures,
                           .tx_failure_num = tx_failures};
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
        for (int iv = 0; iv < 64; ++iv) {
          for (int iu = 0; iu < 64 - iv; ++iu) {
            const float u = (float(iu) + 0.29f) / 64.0f;
            const float v = (float(iv) + 0.61f) / 64.0f;
            const float2 mapped = ptex_triangle_point_uv(make_float2(u, v), make_float2(4, 4));
            const int sx = int((rect[0] + mapped.x * rect[2]) * am.width);
            const int sy = int((rect[1] + mapped.y * rect[3]) * am.height);
            float expected[4];
            point->eval(expected, 0, 4, face, u, v, 0, 0, 0, 0);
            for (int c = 0; c < 4; ++c) {
              Require(pixels[4 * (size_t(sy) * am.width + sx) + c] == expected[c],
                      "triangle point selection matches native Ptex at barycentric positions");
            }
          }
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
  Ptex::PtexPtr<Ptex::PtexWriter> writer(Ptex::PtexWriter::open(
      path.string().c_str(), Ptex::mt_quad, Ptex::dt_float, channels, alpha, 1, error));
  Require(writer.get() != nullptr, "open extra-channel Ptex fixture");
  const float rgba_extra[] = {2.0f, 3.0f, 4.0f, 99.0f, 0.25f};
  const float gray_alpha[] = {2.0f, 0.25f};
  Require(writer->writeConstantFace(
              0, Ptex::FaceInfo(Ptex::Res(2, 2)), channels == 2 ? gray_alpha : rgba_extra),
          "write declared Ptex alpha fixture");
  Require(writer->close(error), "close declared Ptex alpha fixture");
  std::atomic<int> lf{0}, tf{0};
  ImageLoaderParams params{.colorspace = u_colorspace_data,
                           .alpha_type = IMAGE_ALPHA_CHANNEL_PACKED,
                           .load_failure_num = lf,
                           .tx_failure_num = tf};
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
  Require(pixels[1] == (channels == 2 ? 2.0f : 3.0f) && pixels[2] == (channels == 2 ? 2.0f : 4.0f),
          "map grayscale and color channels");
}

void CheckSeamFiltering(const fs::path &directory,
                        bool subfaces,
                        bool constant,
                        int neighbor_log2,
                        int main_edge,
                        int primary_edge)
{
  const auto path = directory /
                    (std::string(subfaces ? "quad-ngon-" : "quad-quad-") +
                     (constant ? "constant-" : "varying-") + std::to_string(neighbor_log2) + "-" +
                     std::to_string(main_edge) + "-" + std::to_string(primary_edge) + ".ptx");
  Ptex::String error;
  const int count = subfaces ? 3 : 2;
  Ptex::PtexPtr<Ptex::PtexWriter> writer(Ptex::PtexWriter::open(
      path.string().c_str(), Ptex::mt_quad, Ptex::dt_float, 4, 3, count, error));
  Require(writer.get() != nullptr, "open seam fixture");
  for (int face = 0; face < count; ++face) {
    int neighbors[4] = {-1, -1, -1, -1};
    int edges[4] = {0, 0, 0, 0};
    const int crossing_edge = (primary_edge + 3) % 4;
    const int secondary_internal = (primary_edge + 2) % 4;
    const int secondary_external = (secondary_internal + 3) % 4;
    if (face == 0) {
      neighbors[main_edge] = 1;
      edges[main_edge] = primary_edge;
    }
    else if (face == 1) {
      neighbors[primary_edge] = 0;
      edges[primary_edge] = main_edge;
      if (subfaces) {
        neighbors[crossing_edge] = 2;
        edges[crossing_edge] = secondary_internal;
      }
    }
    else {
      neighbors[secondary_external] = 0;
      edges[secondary_external] = main_edge;
      neighbors[secondary_internal] = 1;
      edges[secondary_internal] = crossing_edge;
    }
    const int log2 = face == 0 ? 2 : neighbor_log2;
    const int resolution = 1 << log2;
    const Ptex::FaceInfo info(Ptex::Res(log2, log2), neighbors, edges, subfaces && face != 0);
    std::vector<float> pixels(size_t(resolution * resolution * 4));
    for (int y = 0; y < resolution; ++y) {
      for (int x = 0; x < resolution; ++x) {
        float *pixel = &pixels[4 * (resolution * y + x)];
        pixel[0] = face == 0 ? 2.0f : 0.0f;
        pixel[1] = face == 1 ? 3.0f : 0.0f;
        pixel[2] = face == 2 ? 4.0f : 0.0f;
        if (!constant) {
          for (int c = 0; c < 3; ++c)
            pixel[c] += float(x * x + 2 * y * y) / 64.0f;
        }
        pixel[3] = 1.0f;
      }
    }
    Require(constant ? writer->writeConstantFace(face, info, pixels.data()) :
                       writer->writeFace(face, info, pixels.data()),
            "write seam face");
  }
  Require(writer->close(error), "close seam fixture");
  writer.reset();
  if (!constant && main_edge == 1 && primary_edge == 3)
    CheckNativeFilter(path);
  Ptex::PtexPtr<Ptex::PtexTexture> source(Ptex::PtexTexture::open(path.string().c_str(), error));
  Require(source.get() != nullptr, "open native Ptex seam reference");
  Ptex::PtexPtr<Ptex::PtexFilter> filter(Ptex::PtexFilter::getFilter(
      source.get(), Ptex::PtexFilter::Options(Ptex::PtexFilter::f_bilinear)));
  std::atomic<int> lf{0}, tf{0};
  ImageLoaderParams params{.colorspace = u_colorspace_data,
                           .alpha_type = IMAGE_ALPHA_CHANNEL_PACKED,
                           .load_failure_num = lf,
                           .tx_failure_num = tf};
  Progress progress;
  for (int border : {1, 2}) {
    PtexImageLoader atlas(path.string(), PtexImageLoader::ATLAS, border);
    PtexImageLoader table(path.string(), PtexImageLoader::TABLE, border);
    ImageMetaData am, tm;
    Require(atlas.load_metadata(am, params, progress) && table.load_metadata(tm, params, progress),
            "load seam metadata");
    am.colorspace = u_colorspace_data;
    am.is_unassociated_alpha = false;
    std::vector<float> pixels(size_t(am.width * am.height * 4));
    std::vector<float> rects(size_t(tm.width * tm.height * 4));
    Require(atlas.load_pixels(am, pixels.data()) && table.load_pixels(tm, rects.data()),
            "load seam atlas and table");
    auto compare = [&](int face, float u, float v) {
      const float *rect = &rects[4 * face];
      const int resolution = 1 << (face == 0 ? 2 : neighbor_log2);
      Require(rect[2] * am.width == resolution && rect[3] * am.height == resolution,
              "constant faces retain logical resolution beside different neighbors");
      const float x = (rect[0] + u * rect[2]) * am.width - 0.5f;
      const float y = (rect[1] + v * rect[3]) * am.height - 0.5f;
      const int ix = int(std::floor(x)), iy = int(std::floor(y));
      const float tx = x - ix, ty = y - iy;
      float expected[4];
      filter->eval(expected, 0, 4, face, u, v, 0, 0, 0, 0);
      for (int c = 0; c < 4; ++c) {
        float actual = 0;
        for (int dy = 0; dy < 2; ++dy) {
          for (int dx = 0; dx < 2; ++dx) {
            actual += pixels[4 * (size_t(iy + dy) * am.width + ix + dx) + c] * (dx ? tx : 1 - tx) *
                      (dy ? ty : 1 - ty);
          }
        }
        if (std::abs(actual - expected[c]) > 1e-5f) {
          std::cerr << path.filename() << " border=" << border << " face=" << face << " uv=" << u
                    << ',' << v << " channel=" << c << " atlas=" << actual
                    << " native=" << expected[c] << '\n';
          throw std::runtime_error("atlas seam differs from native Ptex bilinear filter");
        }
      }
    };
    auto compare_edge = [&](int face, int edge, float along, float distance) {
      switch (edge) {
        case 0:
          compare(face, along, distance);
          break;
        case 1:
          compare(face, 1 - distance, along);
          break;
        case 2:
          compare(face, 1 - along, 1 - distance);
          break;
        case 3:
          compare(face, distance, 1 - along);
          break;
      }
    };
    for (float distance : {0.0f, 0.0625f, 0.125f}) {
      for (float along : {0.1875f, 0.25f, 0.3125f, 0.6875f, 0.75f, 0.8125f}) {
        compare_edge(0, main_edge, along, distance);
      }
      for (float along : {0.25f, 0.5f, 0.75f}) {
        compare_edge(1, primary_edge, along, distance);
        if (subfaces)
          compare_edge(2, (primary_edge + 1) % 4, along, distance);
      }
    }
  }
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
      if (triangle)
        CheckNativeFilter(path);
      const PtexImageLoader before(path.string(), PtexImageLoader::ATLAS);
      // Change file size as well as values to avoid timestamp resolution dependence.
      Ptex::String error;
      Ptex::PtexPtr<Ptex::PtexWriter> editor(
          Ptex::PtexWriter::edit(path.string().c_str(),
                                 true,
                                 triangle ? Ptex::mt_triangle : Ptex::mt_quad,
                                 Ptex::dt_float,
                                 4,
                                 3,
                                 2,
                                 error));
      Require(editor.get() != nullptr, "open Ptex for reload edit");
      editor->writeMeta("reload-version", "changed pixels are a different image identity");
      Require(editor->close(error), "close edited Ptex");
      Require(!before.equals(PtexImageLoader(path.string(), PtexImageLoader::ATLAS)),
              "Ptex disk edits invalidate image identity");
    }
    for (bool subfaces : {false, true}) {
      for (bool constant : {false, true}) {
        for (int neighbor_log2 : {1, 2, 3}) {
          for (int main_edge = 0; main_edge < 4; ++main_edge) {
            for (int primary_edge = 0; primary_edge < 4; ++primary_edge) {
              CheckSeamFiltering(
                  directory, subfaces, constant, neighbor_log2, main_edge, primary_edge);
            }
          }
        }
      }
    }
    Require(ptex_polygon_face_id(-3, 0) == 0 && ptex_polygon_face_id(-11, 0) == 4,
            "polygon quad Ptex IDs retain original offsets");
    Require(ptex_polygon_face_id(-2, 1) == 0 && ptex_polygon_face_id(-10, 1) == 4,
            "polygon triangle Ptex IDs retain original face indices");
    Require(ptex_polygon_face_id(-3, 1) == -1 && ptex_polygon_face_id(-2, 0) == -1 &&
                ptex_polygon_face_id(-1, 0) == -1 && ptex_polygon_face_id(-1, 1) == -1,
            "Ptex mesh-type mismatches use missing color instead of another face");
    CheckMixedNgon(directory);
    CheckNativeBorders(directory);
    for (int valence : {3, 4, 5, 8, 10, 12}) {
      CheckCornerValence(directory, valence, false);
      CheckCornerValence(directory, valence, true);
    }
    for (int valence : {3, 6, 9}) {
      CheckTriangleRing(directory, valence, false);
      CheckTriangleRing(directory, valence, true);
    }
    for (Ptex::DataType type : {Ptex::dt_uint8, Ptex::dt_uint16, Ptex::dt_half, Ptex::dt_float}) {
      CheckNativeStorage(directory, type, 1, -1);
      CheckNativeStorage(directory, type, 2, 1);
      CheckNativeStorage(directory, type, 5, 4);
    }
    CheckDeclaredAlpha(directory, 2, 1);
    CheckDeclaredAlpha(directory, 5, 4);
    std::cout
        << "ptex_image_loader_tests: " << native_reference_samples
        << " native adaptive/corner/triangle filter samples, image channels and reload passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
