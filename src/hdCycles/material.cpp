/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 * SPDX-FileCopyrightText: 2026 Devanshu Tak
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "material.h"
#include "scene_sync_recovery.h"
#include "light_materialx.h"
#include "houdini_shader_builder.h"
#include "light_color_space.h"
#include "light_graph_support.h"
#include <pxr/imaging/hd/materialSchema.h>
#include <pxr/imaging/hd/materialNodeSchema.h>
#include "houdini_image.h"
#include "outline.h"
#include "dome_texture.h"
#include "parallax_occlusion.h"
#include "cycles_houdini/tx_cache.h"
#include "material_catalog_util.h"
#include "houdini_ramp_parameters.h"
#include "node_util.h"
#include "session.h"
#include "usd_texture_colorspace.h"
#include "scene/scene.h"
#include "scene/image_oiio.h"
#include "scene/shader.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "mtlx_translator/mtlx_cycles_compiler.h"
#include <pxr/base/tf/getenv.h>
#ifdef WITH_OSL
#  include "cycles_houdini/osl_cache.h"
#  include "scene/osl.h"
#  include "session/session.h"
#endif
#include "util/md5.h"
#include "util/colorspace.h"
#if __has_include(<pxr/base/gf/color.h>)
#  include <pxr/base/gf/color.h>
#  define HDCYCLES_HAS_USD_COLORSPACE 1
#endif

#ifdef HDCYCLES_WITH_HOUDINI_FS_TEXTURES
#  include <FS/FS_Reader.h>
#  include <UT/UT_IStream.h>
#endif

#ifdef HDCYCLES_WITH_HOUDINI_IMG_TEXTURES
#  include <IMG/IMG_File.h>
#  include <IMG/IMG_Stat.h>
#  include <PXL/PXL_Raster.h>
#  include <TIL/TIL_CopResolver.h>
#  include <TIL/TIL_Raster.h>
#endif

#include <pxr/base/gf/vec3f.h>
#include <pxr/imaging/hd/sceneDelegate.h>
#include <pxr/usd/ar/resolver.h>
#include <pxr/usd/sdf/assetPath.h>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <filesystem>
#include <fstream>
#include <functional>
#include <random>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {
std::atomic<uint64_t> g_tx_cache_hits{0};
std::atomic<uint64_t> g_tx_cache_misses{0};
std::atomic<uint64_t> g_osl_cache_hits{0};
std::atomic<uint64_t> g_osl_cache_misses{0};

#ifdef WITH_OSL
bool CompileOslFileCached(const std::string &oslPath, std::string &outOsoPath, std::string &outError)
{
  const auto result = cycles_houdini::CompileOslCached(oslPath);
  if (result.cache_hit) {
    g_osl_cache_hits.fetch_add(1, std::memory_order_relaxed);
  }
  if (result.attempted_compile) {
    g_osl_cache_misses.fetch_add(1, std::memory_order_relaxed);
  }
  if (result.oso_path.empty()) {
    outError = result.error;
    return false;
  }
  outOsoPath = result.oso_path.string();
  std::fprintf(stderr, "HDCYCLES_OSL_CACHE status=%s oso=%s\n",
               result.cache_hit ? "hit" : "miss", outOsoPath.c_str());
  std::fflush(stderr);
  return true;
}
#endif
}  // namespace

uint64_t GetHdCyclesTxCacheHits()
{
  return g_tx_cache_hits.load(std::memory_order_relaxed);
}

uint64_t GetHdCyclesTxCacheMisses()
{
  return g_tx_cache_misses.load(std::memory_order_relaxed);
}

uint64_t GetHdCyclesOslCacheHits()
{
  return g_osl_cache_hits.load(std::memory_order_relaxed);
}

uint64_t GetHdCyclesOslCacheMisses()
{
  return g_osl_cache_misses.load(std::memory_order_relaxed);
}

// clang-format off
TF_DEFINE_PRIVATE_TOKENS(CyclesMaterialTokens,
    ((cyclesSurface, "cycles:surface"))
    ((cyclesDisplacement, "cycles:displacement"))
    ((cyclesVolume, "cycles:volume"))
    ((emissionColor, "emission_color"))
    ((emissionStrength, "Emission Strength"))
    (UsdPreviewSurface)
    (UsdUVTexture)
    ((NDStandardSurfaceSurfaceShader, "ND_standard_surface_surfaceshader"))
    ((NDOpenPbrSurfaceShader, "ND_open_pbr_surface_surfaceshader"))
    ((NDGltfPbrSurfaceShader, "ND_gltf_pbr_surfaceshader"))
    ((KmaPrincipledBsdf, "kma_principled_bsdf"))
    ((KmaStandardSurface, "kma_standard_surface"))
    ((KmaHair, "kma_hair"))
    ((KmaHairSurface, "kma_hair_surface"))
    ((VexPrincipled2, "principledshader::2.0"))
    ((VexClassicShader, "classicshader"))
    ((VexPrincipled, "vex_principled"))
    ((NDGeomPropValueColor3, "ND_geompropvalue_color3"))
    ((NDGeomPropValueFloat, "ND_geompropvalue_float"))
    ((NDGeomPropValueInteger, "ND_geompropvalue_integer"))
    ((KmaGeomPropValue, "kma_geompropvalue"))
    ((NDImageColor3, "ND_image_color3"))
    (UsdPrimvarReader_float)
    (UsdPrimvarReader_float2)
    (UsdPrimvarReader_float3)
    (UsdPrimvarReader_float4)
    (UsdPrimvarReader_int)
    (UsdTransform2d)
    (a)
    (rgb)
    (r)
    (g)
    (b)
    (result)
    (out)
    (surface)
    (st)
    (wrapS)
    (wrapT)
    (periodic)
);
// clang-format on

bool IsNonzeroUsdPreviewEmission(const VtValue &value)
{
  if (value.CanCast<GfVec3f>()) {
    const GfVec3f color = VtValue::Cast<GfVec3f>(value).UncheckedGet<GfVec3f>();
    return color[0] != 0.0f || color[1] != 0.0f || color[2] != 0.0f;
  }

  return false;
}

// Simple class to handle remapping of USDPreviewSurface nodes and parameters to Cycles equivalents
class UsdToCyclesMapping {
  using ParamMap = std::unordered_map<TfToken, ustring, TfToken::HashFunctor>;

 public:
  UsdToCyclesMapping(const char *nodeType, ParamMap paramMap)
      : _nodeType(nodeType), _paramMap(std::move(paramMap))
  {
  }

  ustring nodeType() const
  {
    return _nodeType;
  }

  virtual std::string parameterName(const TfToken &name,
                                    const ShaderInput *inputConnection,
                                    VtValue * /*value*/ = nullptr) const
  {
    // UsdNode.name -> Node.input
    // These all follow a simple pattern that we can just remap
    // based on the name or 'Node.input' type
    if (inputConnection) {
      if (name == CyclesMaterialTokens->a) {
        return "alpha";
      }
      if (name == CyclesMaterialTokens->rgb) {
        return "color";
      }
      // TODO: Is there a better mapping than 'color'?
      if (name == CyclesMaterialTokens->r || name == CyclesMaterialTokens->g ||
          name == CyclesMaterialTokens->b)
      {
        return "color";
      }

      if (name == CyclesMaterialTokens->result) {
        switch (inputConnection->socket_type.type) {
          case SocketType::BOOLEAN:
          case SocketType::FLOAT:
          case SocketType::INT:
          case SocketType::UINT:
            return "fac";
          case SocketType::COLOR:
          case SocketType::VECTOR:
          case SocketType::POINT:
          case SocketType::NORMAL:
          default:
            return "color";
        }
      }
    }

    // Simple mapping case
    const auto it = _paramMap.find(name);
    if (it != _paramMap.end()) return it->second.string();
    if (inputConnection) return name.GetString();
    auto socket = houdini_cycles::mtlx::map_input_socket(_nodeType.string(), name.GetString());
    if (socket != name.GetString()) {
      for (auto &c : socket) {
        c = c == ' ' ? '_' : char(std::tolower(static_cast<unsigned char>(c)));
      }
    }
    return socket;
  }

 private:
  const ustring _nodeType;
  ParamMap _paramMap;
};

class UsdToCyclesUsdTexture : public UsdToCyclesMapping {
 public:
  using UsdToCyclesMapping::UsdToCyclesMapping;

  std::string parameterName(const TfToken &name,
                            const ShaderInput *inputConnection,
                            VtValue *value) const override
  {
    if (value) {
      // UsdUVTexture uses the portable tokens sRGB, raw and auto. Cycles uses
      // internal identifiers for the same contracts, so passing the USD token
      // through verbatim makes both sRGB and raw fall back to scene-linear.
      if (name == TfToken("sourceColorSpace")) {
        std::string valueString;
        bool valueIsString = false;
        if (value->IsHolding<TfToken>()) {
          valueString = value->UncheckedGet<TfToken>().GetString();
          valueIsString = true;
        }
        else if (value->IsHolding<std::string>()) {
          valueString = value->UncheckedGet<std::string>();
          valueIsString = true;
        }

        if (valueIsString) {
          *value = VtValue(std::string(UsdTextureColorSpaceIdentifier(valueString)));
        }
        return "colorspace";
      }

      // Remap UsdUVTexture.wrapS and UsdUVTexture.wrapT to cycles_image_texture.extension
      if (name == CyclesMaterialTokens->wrapS || name == CyclesMaterialTokens->wrapT) {
        const std::string valueString = VtValue::Cast<std::string>(*value).Get<std::string>();

        // A value of 'repeat' in USD is equivalent to 'periodic' in Cycles
        if (valueString == "repeat") {
          *value = VtValue(CyclesMaterialTokens->periodic);
        }

        return "extension";
      }
    }

    return UsdToCyclesMapping::parameterName(name, inputConnection, value);
  }
};

namespace {

bool VolumeDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_VOLUME_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

bool DisplacementDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_DISPLACEMENT_DIAGNOSTICS");
  if (value && value[0] != '\0' && value[0] != '0') {
    return true;
  }

  value = std::getenv("HDCYCLES_IA_ALPHA_DISP005_RESOURCE_LOG");
  return value && value[0] != '\0' && value[0] != '0';
}

bool NativeGlassDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_NATIVE_GLASS_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

bool NativePrincipledDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_NATIVE_PRINCIPLED_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

bool NativeNodeDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_NATIVE_NODE_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

bool TextureDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_TEXTURE_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

const char *BoolString(const bool value)
{
  return value ? "true" : "false";
}

bool CanReadLocalFile(const std::string &path)
{
  if (path.empty()) {
    return false;
  }

  FILE *file = std::fopen(path.c_str(), "rb");
  if (file == nullptr) {
    return false;
  }

  std::fclose(file);
  return true;
}

bool StartsWith(const std::string &value, const char *prefix)
{
  const std::string prefixString(prefix);
  return value.rfind(prefixString, 0) == 0;
}

std::string TextureExtensionForCachePath(const std::string &path)
{
  const size_t queryStart = path.find('?');
  const size_t searchEnd = queryStart == std::string::npos ? path.size() : queryStart;
  const size_t dot = path.rfind('.', searchEnd);
  if (dot == std::string::npos || dot + 1 >= searchEnd) {
    return ".bin";
  }

  std::string extension = path.substr(dot, searchEnd - dot);
  for (char &ch : extension) {
    ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
  }
  return extension;
}

std::filesystem::path TextureCacheDirectory()
{
  const char *configured = std::getenv("HDCYCLES_TEXTURE_CACHE_DIR");
  if (configured && configured[0] != '\0') {
    return std::filesystem::path(configured);
  }

  return std::filesystem::temp_directory_path() / "hdcycles_texture_cache";
}

std::string StableCacheFilenameForTexture(const std::string &source,
                                          const std::string &contentDigest = std::string())
{
  return "hdcycles_texture_" + CCL_NS::util_md5_string(source + "\n" + contentDigest) +
         TextureExtensionForCachePath(source);
}

std::filesystem::path UniqueTextureCacheTempPath(const std::filesystem::path &outputPath)
{
  std::random_device randomDevice;
  for (int attempt = 0; attempt < 16; ++attempt) {
    std::ostringstream suffix;
    suffix << "."
           << std::hex << std::hash<std::thread::id>{}(std::this_thread::get_id()) << "."
           << randomDevice() << "." << attempt << ".tmp";
    std::filesystem::path tmpPath(outputPath.string() + suffix.str());
    if (!std::filesystem::exists(tmpPath)) {
      return tmpPath;
    }
  }

  return std::filesystem::path(outputPath.string() + ".tmp");
}

bool IsReadableNonEmptyFile(const std::filesystem::path &path)
{
  std::error_code error;
  return std::filesystem::exists(path, error) && !error && std::filesystem::file_size(path, error) > 0 &&
         !error;
}

std::vector<int> DiscoverUdimTiles(const std::string &filename)
{
  const std::filesystem::path pattern_path(filename);
  const std::string pattern = pattern_path.filename().string();
  const bool uvTile = pattern.find("<UVTILE>") != std::string::npos;
  const size_t token_pos = pattern.find(uvTile ? "<UVTILE>" : "<UDIM>");
  if (token_pos == std::string::npos) {
    return {};
  }

  const std::string prefix = pattern.substr(0, token_pos);
  const std::string suffix = pattern.substr(token_pos + (uvTile ? 8 : 6));
  const std::filesystem::path directory = pattern_path.has_parent_path() ?
                                              pattern_path.parent_path() :
                                              std::filesystem::path(".");
  std::vector<int> tiles;
  std::error_code error;
  for (std::filesystem::directory_iterator it(directory, error), end; !error && it != end;
       it.increment(error))
  {
    std::error_code file_error;
    if (!it->is_regular_file(file_error) || file_error) {
      continue;
    }

    const std::string name = it->path().filename().string();
    if (name.size() < prefix.size() + suffix.size() ||
        name.compare(0, prefix.size(), prefix) != 0 ||
        name.compare(name.size() - suffix.size(), suffix.size(), suffix) != 0)
    {
      continue;
    }
    const std::string digits = name.substr(prefix.size(), name.size() - prefix.size() - suffix.size());
    const auto number = [](const std::string &text) {
      if (text.empty() || text.size() > 4) return -1;
      int result = 0;
      for (const unsigned char c : text) {
        if (!std::isdigit(c)) return -1;
        result = result * 10 + c - '0';
      }
      return result;
    };
    int tile = -1;
    if (uvTile) {
      const size_t split = digits.find("_v");
      if (digits.empty() || digits[0] != 'u' || split == std::string::npos) continue;
      const int u = number(digits.substr(1, split - 1));
      const int v = number(digits.substr(split + 2));
      if (u < 1 || u > 10 || v < 1 || v > 900) continue;
      tile = 1001 + (v - 1) * 10 + (u - 1);
    }
    else if (digits.size() == 4) {
      tile = number(digits);
    }
    if (tile >= 1001 && tile <= 9999) {
      tiles.push_back(tile);
    }
  }

  if (error) {
    TF_WARN("Could not scan Cycles UDIM texture directory '%s': %s",
            directory.string().c_str(),
            error.message().c_str());
  }
  std::sort(tiles.begin(), tiles.end());
  tiles.erase(std::unique(tiles.begin(), tiles.end()), tiles.end());
  return tiles;
}

void SetImageTextureUdimTiles(CCL_NS::Node *node,
                              const std::string &filename,
                              const SdfPath &material_id,
                              const SdfPath &node_path)
{
  const std::vector<int> discovered_tiles = DiscoverUdimTiles(filename);
  array<int> cycles_tiles;
  cycles_tiles.reserve(discovered_tiles.size());
  for (const int tile : discovered_tiles) {
    cycles_tiles.push_back_slow(tile);
  }
  static_cast<ImageTextureNode *>(node)->set_tiles(cycles_tiles);

  if (filename.find("<UDIM>") == std::string::npos &&
      filename.find("<UVTILE>") == std::string::npos) {
    return;
  }
  if (discovered_tiles.empty()) {
    TF_WARN("Cycles UDIM texture pattern '%s' matched no tiles", filename.c_str());
    return;
  }
  if (TextureDiagnosticsEnabled()) {
    std::ostringstream tile_list;
    for (size_t i = 0; i < discovered_tiles.size(); ++i) {
      tile_list << (i == 0 ? "" : ",") << discovered_tiles[i];
    }
    std::fprintf(stderr,
                 "HDCYCLES_UDIM_DIAGNOSTICS material=%s node=%s pattern=%s "
                 "tileCount=%zu tiles=%s\n",
                 material_id.GetText(),
                 node_path.GetText(),
                 filename.c_str(),
                 discovered_tiles.size(),
                 tile_list.str().c_str());
    std::fflush(stderr);
  }
}

bool StartsWithCaseInsensitive(const std::string &value, const char *prefix)
{
  const std::string prefixString(prefix);
  if (value.size() < prefixString.size()) {
    return false;
  }
  for (size_t i = 0; i < prefixString.size(); ++i) {
    if (std::tolower(static_cast<unsigned char>(value[i])) !=
        std::tolower(static_cast<unsigned char>(prefixString[i])))
    {
      return false;
    }
  }
  return true;
}

std::string MaterializeHoudiniOpTexture(const std::string &source)
{
#ifndef HDCYCLES_WITH_HOUDINI_IMG_TEXTURES
  TF_WARN("Houdini IMG support is unavailable; live op: texture '%s' was not materialized",
          source.c_str());
  return source;
#else
  try {
    // COP textures are not files. Resolve on the image-loader thread after
    // Hydra Sync releases Houdini's evaluation locks, as required by the HDK.
    // https://www.sidefx.com/docs/hdk/_h_d_k__u_s_d_hydra.html
    TIL_CopResolver::autoEnableCache enableCache(true);
    TIL_CopResolver::clearResolverCache(true);
    int opid = -1;
    TIL_Raster *raster = TIL_CopResolver::getRaster(source.c_str(), opid);
    if (!raster) {
      std::fprintf(stderr, "HDCYCLES_TEXTURE_ERROR event=cop_resolve_failed source=%s\n",
                   source.c_str());
      return source;
    }
    const auto releaseRaster = [](TIL_Raster *value) {
      TIL_CopResolver::doneWithRaster(value);
    };
    std::unique_ptr<TIL_Raster, decltype(releaseRaster)> heldRaster(raster, releaseRaster);
    UT_Array<UT_UniquePtr<PXL_Raster>> images;
    images.append(UT_UniquePtr<PXL_Raster>(new PXL_Raster(*raster)));
    // Force the Copernicus GPU-backed raster to become independent pixel data
    // while its resolver handle is still alive. The EXR cache owns this copy.
    images[0]->harden();
    heldRaster.reset();
    const IMG_Stat imageStat(static_cast<unsigned>(images[0]->getXres()),
                             static_cast<unsigned>(images[0]->getYres()),
                             IMGformatFromPXL(images[0]->getFormat()),
                             IMGcolorModelFromPXL(images[0]->getPacking()));

    CCL_NS::MD5Hash contentHash;
    contentHash.append(reinterpret_cast<const uint8_t *>(source.data()),
                       static_cast<int>(source.size()));
    int width = 0;
    int height = 0;
    for (const auto &raster : images) {
      if (!raster) {
        continue;
      }
      const exint xres = raster->getXres();
      const exint yres = raster->getYres();
      const int64 stride = raster->getStride();
      if (width == 0 && height == 0) {
        width = static_cast<int>(xres);
        height = static_cast<int>(yres);
      }
      const int dims[3] = {static_cast<int>(xres),
                           static_cast<int>(yres),
                           static_cast<int>(raster->getFormat())};
      contentHash.append(reinterpret_cast<const uint8_t *>(dims), sizeof(dims));
      const void *pixels = raster->getPixels();
      if (pixels != nullptr && stride > 0 && yres > 0) {
        contentHash.append(reinterpret_cast<const uint8_t *>(pixels),
                           static_cast<int>(stride * yres));
      }
    }

    const std::filesystem::path cacheDir = TextureCacheDirectory();
    std::filesystem::create_directories(cacheDir);
    const std::filesystem::path outputPath =
        cacheDir / ("hdcycles_op_" + contentHash.get_hex() + ".exr");
    if (IsReadableNonEmptyFile(outputPath)) {
      if (TextureDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_TEXTURE_DIAGNOSTICS event=materialized_houdini_op_texture "
                     "source=%s path=%s width=%d height=%d cache=hit\n",
                     source.c_str(),
                     outputPath.string().c_str(),
                     width,
                     height);
        std::fflush(stderr);
      }
      return outputPath.string();
    }

    const std::filesystem::path tmpPath = UniqueTextureCacheTempPath(outputPath);
    // Ensure temp path still ends with .exr so IMG_File selects the OpenEXR writer.
    const std::filesystem::path tmpExrPath(tmpPath.string() + ".exr");
    IMG_FilePtr writer = IMG_File::create(tmpExrPath.string().c_str(), imageStat);
    if (!writer || !writer->writeImages(images)) {
      TF_WARN("Houdini IMG_File could not write EXR for live op: texture '%s'", source.c_str());
      writer.reset();
      std::error_code removeError;
      std::filesystem::remove(tmpExrPath, removeError);
      return source;
    }
    writer.reset();

    if (!IsReadableNonEmptyFile(tmpExrPath)) {
      TF_WARN("Materialized live op: texture '%s' produced no bytes", source.c_str());
      std::error_code removeError;
      std::filesystem::remove(tmpExrPath, removeError);
      return source;
    }

    std::error_code renameError;
    std::filesystem::rename(tmpExrPath, outputPath, renameError);
    if (renameError) {
      if (IsReadableNonEmptyFile(outputPath)) {
        std::error_code removeError;
        std::filesystem::remove(tmpExrPath, removeError);
        return outputPath.string();
      }
      TF_WARN("Could not finalize materialized live op: texture '%s': %s",
              outputPath.string().c_str(),
              renameError.message().c_str());
      std::error_code removeError;
      std::filesystem::remove(tmpExrPath, removeError);
      return source;
    }

    if (TextureDiagnosticsEnabled()) {
      std::fprintf(stderr,
                   "HDCYCLES_TEXTURE_DIAGNOSTICS event=materialized_houdini_op_texture "
                   "source=%s path=%s width=%d height=%d cache=miss\n",
                   source.c_str(),
                   outputPath.string().c_str(),
                   width,
                   height);
      std::fflush(stderr);
    }
    return outputPath.string();
  }
  catch (const std::exception &ex) {
    TF_WARN("Could not materialize live op: texture '%s': %s", source.c_str(), ex.what());
    return source;
  }
#endif
}

// OIIO still owns format/color-space handling, but only after COP evaluation
// has produced the immutable content-addressed EXR. Equality uses the authored
// source and change epoch, rather than the not-yet-materialized disk filename.
class HdCyclesOpImageLoader final : public OIIOImageLoader {
 public:
  HdCyclesOpImageLoader(const std::string &source, const uint64_t epoch)
      : OIIOImageLoader(source), source_(source), epoch_(epoch) {}

  bool load_metadata(ImageMetaData &metadata,
                     const ImageLoaderParams &params,
                     Progress &progress) override
  {
    original_filepath_ = MaterializeHoudiniOpTexture(source_);
    return original_filepath_ != source_ &&
           OIIOImageLoader::load_metadata(metadata, params, progress);
  }

  bool equals(const ImageLoader &other) const override
  {
    const auto *loader = dynamic_cast<const HdCyclesOpImageLoader *>(&other);
    return loader && source_ == loader->source_ && epoch_ == loader->epoch_;
  }

 private:
  std::string source_;
  uint64_t epoch_;
};

std::atomic<uint64_t> g_cop_texture_epoch{0};

template<typename ImageNode>
void SetHoudiniOpImageHandle(Scene *scene, ImageNode *texture)
{
  texture->handle = scene->image_manager->add_image(
      make_unique<HdCyclesOpImageLoader>(texture->get_filename().string(),
                                         g_cop_texture_epoch.load()),
      texture->image_params());
}

std::string MaterializeHoudiniFsTexture(const std::string &source)
{
  if (!StartsWith(source, "opdef:")) {
    return source;
  }

#ifndef HDCYCLES_WITH_HOUDINI_FS_TEXTURES
  TF_WARN("Houdini FS support is unavailable; image texture resource '%s' was not materialized",
          source.c_str());
  return source;
#else
  FS_Reader reader(source.c_str());
  if (!reader.isGood()) {
    TF_WARN("Houdini FS reader could not open image texture resource '%s'", source.c_str());
    return source;
  }

  UT_IStream *input = reader.getStream();
  if (input == nullptr) {
    TF_WARN("Houdini FS reader returned no stream for image texture resource '%s'", source.c_str());
    return source;
  }

  try {
    const std::filesystem::path cacheDir = TextureCacheDirectory();
    std::filesystem::create_directories(cacheDir);
    const std::filesystem::path provisionalPath =
        cacheDir / StableCacheFilenameForTexture(source);
    const std::filesystem::path tmpPath = UniqueTextureCacheTempPath(provisionalPath);

    std::ofstream output(tmpPath, std::ios::binary | std::ios::trunc);
    if (!output.good()) {
      TF_WARN("Could not create materialized image texture '%s' for Houdini resource '%s'",
              tmpPath.string().c_str(),
              source.c_str());
      return source;
    }

    CCL_NS::MD5Hash contentHash;
    char buffer[64 * 1024];
    while (!input->isEof()) {
      const exint bytesRead = input->bread(buffer, sizeof(buffer));
      if (bytesRead <= 0) {
        break;
      }
      contentHash.append(reinterpret_cast<const uint8_t *>(buffer),
                         static_cast<int>(bytesRead));
      output.write(buffer, bytesRead);
      if (!output.good()) {
        TF_WARN("Could not write materialized image texture '%s' for Houdini resource '%s'",
                tmpPath.string().c_str(),
                source.c_str());
        std::error_code removeError;
        std::filesystem::remove(tmpPath, removeError);
        return source;
      }
    }
    output.close();

    if (!output.good()) {
      TF_WARN("Could not close materialized image texture '%s' for Houdini resource '%s'",
              tmpPath.string().c_str(),
              source.c_str());
      std::error_code removeError;
      std::filesystem::remove(tmpPath, removeError);
      return source;
    }

    if (!IsReadableNonEmptyFile(tmpPath)) {
      TF_WARN("Materialized Houdini image texture resource '%s' produced no bytes", source.c_str());
      std::error_code removeError;
      std::filesystem::remove(tmpPath, removeError);
      return source;
    }

    const std::string contentDigest = contentHash.get_hex();
    const std::filesystem::path outputPath =
        cacheDir / StableCacheFilenameForTexture(source, contentDigest);
    if (IsReadableNonEmptyFile(outputPath)) {
      std::error_code removeError;
      std::filesystem::remove(tmpPath, removeError);
      return outputPath.string();
    }

    std::error_code renameError;
    std::filesystem::rename(tmpPath, outputPath, renameError);
    if (renameError) {
      if (IsReadableNonEmptyFile(outputPath)) {
        std::error_code removeError;
        std::filesystem::remove(tmpPath, removeError);
        return outputPath.string();
      }
      TF_WARN("Could not finalize materialized Houdini image texture '%s': %s",
              outputPath.string().c_str(),
              renameError.message().c_str());
      std::error_code removeError;
      std::filesystem::remove(tmpPath, removeError);
      return source;
    }

    if (TextureDiagnosticsEnabled()) {
      std::fprintf(stderr,
                   "HDCYCLES_TEXTURE_DIAGNOSTICS event=materialized_houdini_resource source=%s "
                   "path=%s bytes=%llu\n",
                   source.c_str(),
                   outputPath.string().c_str(),
                   static_cast<unsigned long long>(std::filesystem::file_size(outputPath)));
      std::fflush(stderr);
    }

    return outputPath.string();
  }
  catch (const std::exception &ex) {
    TF_WARN("Could not materialize Houdini image texture resource '%s': %s",
            source.c_str(),
            ex.what());
    return source;
  }
#endif
}

void DescribeTextureFileValue(const VtValue &value,
                              std::string *sourceType,
                              std::string *assetPath,
                              std::string *resolvedPath,
                              std::string *resolverPath)
{
  *sourceType = value.GetTypeName();
  assetPath->clear();
  resolvedPath->clear();
  resolverPath->clear();

  if (value.IsHolding<SdfAssetPath>()) {
    const SdfAssetPath &path = value.UncheckedGet<SdfAssetPath>();
    *sourceType = "SdfAssetPath";
    *assetPath = path.GetAssetPath();
    *resolvedPath = path.GetResolvedPath();
    if (!assetPath->empty()) {
      *resolverPath = ArGetResolver().Resolve(*assetPath).GetPathString();
    }
    return;
  }
  if (value.CanCast<SdfAssetPath>()) {
    const SdfAssetPath path = VtValue::Cast<SdfAssetPath>(value).UncheckedGet<SdfAssetPath>();
    *sourceType = "SdfAssetPath(cast)";
    *assetPath = path.GetAssetPath();
    *resolvedPath = path.GetResolvedPath();
    if (!assetPath->empty()) {
      *resolverPath = ArGetResolver().Resolve(*assetPath).GetPathString();
    }
    return;
  }
  if (value.IsHolding<std::string>()) {
    *assetPath = value.UncheckedGet<std::string>();
    if (!assetPath->empty()) {
      *resolverPath = ArGetResolver().Resolve(*assetPath).GetPathString();
    }
    return;
  }
  if (value.IsHolding<TfToken>()) {
    *assetPath = value.UncheckedGet<TfToken>().GetString();
    if (!assetPath->empty()) {
      *resolverPath = ArGetResolver().Resolve(*assetPath).GetPathString();
    }
    return;
  }
}

void LogTextureFilenameDiagnostic(const SdfPath &materialId,
                                  const SdfPath &nodePath,
                                  const TfToken &usdParameter,
                                  const std::string &cyclesInput,
                                  const VtValue &sourceValue,
                                  const std::string &cyclesFilename)
{
  if (!TextureDiagnosticsEnabled()) {
    return;
  }

  std::string sourceType;
  std::string assetPath;
  std::string resolvedPath;
  std::string resolverPath;
  DescribeTextureFileValue(sourceValue, &sourceType, &assetPath, &resolvedPath, &resolverPath);
  const bool localFileReadable = CanReadLocalFile(cyclesFilename);

  if (std::getenv("HDCYCLES_TEXTURE_DIAGNOSTICS") != nullptr) {
    std::fprintf(stderr,
                 "HDCYCLES_TEXTURE_DIAGNOSTICS material=%s node=%s usdParameter=%s "
                 "cyclesInput=%s sourceType=%s assetPath=%s resolvedPath=%s "
                 "resolverPath=%s cyclesFilename=%s localFileReadable=%s\n",
                 materialId.GetText(),
                 nodePath.GetText(),
                 usdParameter.GetText(),
                 cyclesInput.c_str(),
                 sourceType.c_str(),
                 assetPath.c_str(),
                 resolvedPath.c_str(),
                 resolverPath.c_str(),
                 cyclesFilename.c_str(),
                 BoolString(localFileReadable));
    std::fflush(stderr);
  }

  TF_STATUS("HDCYCLES_TEXTURE_DIAGNOSTICS material=%s node=%s usdParameter=%s cyclesInput=%s sourceType=%s assetPath=%s resolvedPath=%s resolverPath=%s cyclesFilename=%s localFileReadable=%s",
            materialId.GetText(),
            nodePath.GetText(),
            usdParameter.GetText(),
            cyclesInput.c_str(),
            sourceType.c_str(),
            assetPath.c_str(),
            resolvedPath.c_str(),
            resolverPath.c_str(),
            cyclesFilename.c_str(),
            BoolString(localFileReadable));
}

bool IsDisplacementTerminal(const TfToken &terminalName)
{
  return terminalName == HdMaterialTerminalTokens->displacement ||
         terminalName == CyclesMaterialTokens->cyclesDisplacement;
}

bool IsControlledNativeDisplacementNodeType(const TfToken &nodeTypeId)
{
  return nodeTypeId == TfToken("cycles_displacement") ||
         nodeTypeId == CyclesMaterialTokens->cyclesDisplacement;
}

const char *DisplacementMethodName(const DisplacementMethod method)
{
  switch (method) {
    case DISPLACE_BUMP:
      return "bump";
    case DISPLACE_TRUE:
      return "true";
    case DISPLACE_BOTH:
      return "both";
    default:
      return "unknown";
  }
}

bool IsDisplacementParameter(const TfToken &parameterName)
{
  return parameterName == TfToken("Height") || parameterName == TfToken("Midlevel") ||
         parameterName == TfToken("Scale");
}

const char *DisplacementDiagnosticValue(const VtValue &value)
{
  static thread_local char buffer[128];

  if (value.IsHolding<float>()) {
    std::snprintf(buffer, sizeof(buffer), "%g", value.UncheckedGet<float>());
    return buffer;
  }
  if (value.IsHolding<double>()) {
    std::snprintf(buffer, sizeof(buffer), "%g", value.UncheckedGet<double>());
    return buffer;
  }
  if (value.IsHolding<int>()) {
    std::snprintf(buffer, sizeof(buffer), "%d", value.UncheckedGet<int>());
    return buffer;
  }
  if (value.IsHolding<TfToken>()) {
    std::snprintf(buffer, sizeof(buffer), "%s", value.UncheckedGet<TfToken>().GetText());
    return buffer;
  }
  if (value.IsHolding<std::string>()) {
    std::snprintf(buffer, sizeof(buffer), "%s", value.UncheckedGet<std::string>().c_str());
    return buffer;
  }

std::snprintf(buffer, sizeof(buffer), "<%s>", value.GetTypeName().c_str());
  return buffer;
}
bool IsAlphaVolumeWitnessMaterial(const SdfPath &materialId)
{
  const std::string materialName = materialId.GetName();
  return materialId == SdfPath("/World/Looks/NativeCyclesPrincipledVolume") ||
         materialId == SdfPath("/World/Looks/MinimalSmokeMaterial") ||
         materialName == "HdCyclesVolumeDensityMaterial";
}

bool IsEmptyNetwork(const HdMaterialNetwork2 &network)
{
  return network.nodes.empty() && network.terminals.empty();
}

bool IsCyclesVolumeCompatibilityPlaceholder(const HdMaterialNetwork2 &network)
{
  if (network.nodes.size() != 1 || network.terminals.size() != 1 || !network.primvars.empty()) {
    return false;
  }

  const auto &nodeEntry = *network.nodes.begin();
  const HdMaterialNode2 &node = nodeEntry.second;
  const auto terminal = network.terminals.find(HdMaterialTerminalTokens->volume);
  return node.nodeTypeId == TfToken("cycles_principled_volume") &&
         node.inputConnections.empty() && terminal != network.terminals.end() &&
         terminal->second.upstreamNode == nodeEntry.first &&
         (terminal->second.upstreamOutputName.IsEmpty() ||
          terminal->second.upstreamOutputName == TfToken("Volume"));
}

bool ReadFloatValue(const VtValue &value, float *result)
{
  if (!result || value.IsEmpty()) {
    return false;
  }
  if (value.IsHolding<float>()) {
    *result = value.UncheckedGet<float>();
    return true;
  }
  if (value.IsHolding<double>()) {
    *result = static_cast<float>(value.UncheckedGet<double>());
    return true;
  }
  if (value.IsHolding<int>()) {
    *result = static_cast<float>(value.UncheckedGet<int>());
    return true;
  }
  return false;
}

bool ReadColorValue(const VtValue &value, GfVec3f *result)
{
  if (!result || value.IsEmpty() || !value.CanCast<GfVec3f>()) {
    return false;
  }

  *result = VtValue::Cast<GfVec3f>(value).UncheckedGet<GfVec3f>();
  return true;
}

struct CyclesVolumeCompatibilityParameters {
  float density = 0.0f;
  GfVec3f color = GfVec3f(0.5f);
  float emissionStrength = 0.0f;
  GfVec3f emissionColor = GfVec3f(1.0f);
  bool useTemperature = false;
  float temperature = 1000.0f;
};

bool GetCyclesVolumeCompatibilityParameters(
    HdSceneDelegate *sceneDelegate,
    const SdfPath &materialId,
    CyclesVolumeCompatibilityParameters *parameters)
{
  if (!sceneDelegate || !parameters) {
    return false;
  }

  const VtValue densityValue =
      sceneDelegate->Get(materialId, TfToken("inputs:cycles:volume_density"));
  if (!ReadFloatValue(densityValue, &parameters->density)) {
    return false;
  }

  ReadColorValue(sceneDelegate->Get(materialId, TfToken("inputs:cycles:volume_color")),
                 &parameters->color);
  ReadFloatValue(sceneDelegate->Get(materialId,
                                    TfToken("inputs:cycles:volume_emission_strength")),
                 &parameters->emissionStrength);
  ReadColorValue(sceneDelegate->Get(materialId,
                                     TfToken("inputs:cycles:volume_emission_color")),
                 &parameters->emissionColor);
  parameters->useTemperature =
      ReadFloatValue(sceneDelegate->Get(materialId, TfToken("inputs:temperature")),
                     &parameters->temperature);
  return true;
}

float GetAlphaVolumeWitnessDensity(HdSceneDelegate *sceneDelegate,
                                   const SdfPath &materialId)
{
  constexpr float fallbackDensity = 8.0f;
  if (!sceneDelegate) {
    return fallbackDensity;
  }

  const TfToken densityTokens[] = {
      TfToken("density"), TfToken("inputs:density"), TfToken("Density")};
  const SdfPath densitySourcePaths[] = {materialId, materialId.AppendChild(TfToken("Smoke"))};
  for (const SdfPath &densitySourcePath : densitySourcePaths) {
    for (const TfToken &densityToken : densityTokens) {
      const VtValue value = sceneDelegate->Get(densitySourcePath, densityToken);
      float density = fallbackDensity;
      if (ReadFloatValue(value, &density)) {
        if (VolumeDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_VOLUME_DIAGNOSTICS material=%s alpha_volume_witness_density_source=%s token=%s value=%g\n",
                       materialId.GetText(),
                       densitySourcePath.GetText(),
                       densityToken.GetText(),
                       density);
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s alpha_volume_witness_density_source=%s token=%s value=%g",
                    materialId.GetText(),
                    densitySourcePath.GetText(),
                    densityToken.GetText(),
                    density);
        }
        return density;
      }
    }
  }

  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_VOLUME_DIAGNOSTICS material=%s alpha_volume_witness_density_source=fallback value=%g\n",
                 materialId.GetText(),
                 fallbackDensity);
    std::fflush(stderr);
    TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s alpha_volume_witness_density_source=fallback value=%g",
              materialId.GetText(),
              fallbackDensity);
  }
  return fallbackDensity;
}

HdMaterialNetwork2 MakeCyclesVolumeCompatibilityNetwork(
    const SdfPath &materialId,
    const CyclesVolumeCompatibilityParameters &parameters)
{
  HdMaterialNetwork2 network;
  const SdfPath volumeNodePath = materialId.AppendChild(TfToken("VolumeShader"));

  HdMaterialNode2 volumeNode;
  volumeNode.nodeTypeId = TfToken("cycles_principled_volume");
  volumeNode.parameters[TfToken("density")] = VtValue(parameters.density);
  volumeNode.parameters[TfToken("color")] = VtValue(parameters.color);
  volumeNode.parameters[TfToken("emission_strength")] = VtValue(parameters.emissionStrength);
  volumeNode.parameters[TfToken("emission_color")] = VtValue(parameters.emissionColor);
  if (parameters.useTemperature) {
    volumeNode.parameters[TfToken("blackbody_intensity")] = VtValue(1.0f);
    volumeNode.parameters[TfToken("temperature")] = VtValue(parameters.temperature);
    volumeNode.parameters[TfToken("temperature_attribute")] =
        VtValue(std::string("temperature"));
  }
  network.nodes[volumeNodePath] = volumeNode;

  HdMaterialConnection2 volumeConnection;
  volumeConnection.upstreamNode = volumeNodePath;
  volumeConnection.upstreamOutputName = TfToken("volume");
  network.terminals[HdMaterialTerminalTokens->volume] = volumeConnection;

  return network;
}

class UsdToCycles {
  const UsdToCyclesMapping UsdPreviewSurface = {
      "principled_bsdf",
      {
          {TfToken("diffuseColor"), ustring("base_color")},
          {TfToken("roughness"), ustring("roughness")},
          {TfToken("metallic"), ustring("metallic")},
          {TfToken("emissiveColor"), ustring("emission_color")},
          {TfToken("specularColor"), ustring("specular")},
          {TfToken("clearcoatRoughness"), ustring("coat_roughness")},
          {TfToken("opacity"), ustring("alpha")},
          // opacityThreshold
          // occlusion
          // displacement
      }};
  const UsdToCyclesUsdTexture UsdUVTexture = {
      "image_texture",
      {
          {CyclesMaterialTokens->st, ustring("vector")},
          {CyclesMaterialTokens->wrapS, ustring("extension")},
          {CyclesMaterialTokens->wrapT, ustring("extension")},
          {TfToken("file"), ustring("filename")},
          {TfToken("sourceColorSpace"), ustring("colorspace")},
      }};
  const UsdToCyclesMapping MaterialXStandardSurface = {
      "principled_bsdf",
      {
          {TfToken("base_color"), ustring("base_color")},
          {TfToken("specular_roughness"), ustring("roughness")},
          {TfToken("metalness"), ustring("metallic")},
          {TfToken("transmission"), ustring("transmission_weight")},
          {TfToken("emission"), ustring("emission_strength")},
          {TfToken("specular_IOR"), ustring("ior")},
          {TfToken("specular_ior"), ustring("ior")},
          {TfToken("coat"), ustring("coat_weight")},
          {TfToken("specular"), ustring("specular_ior_level")},
          {CyclesMaterialTokens->out, ustring("BSDF")},
      }};
  const UsdToCyclesMapping MaterialXOpenPbrSurface = {
      "principled_bsdf",
      {
          {TfToken("base_color"), ustring("base_color")},
          {TfToken("base_metalness"), ustring("metallic")},
          {TfToken("geometry_normal"), ustring("normal")},
          {TfToken("specular_ior"), ustring("ior")},
          {TfToken("specular_weight"), ustring("specular_ior_level")},
          {TfToken("specular_roughness"), ustring("roughness")},
          {TfToken("specular_haze"), ustring("coat_weight")},
          {TfToken("specular_haze_spread"), ustring("coat_roughness")},
          {TfToken("retroreflectivity"), ustring("sheen_weight")},
          {TfToken("emission_color"), ustring("emission_color")},
          {TfToken("emission_weight"), ustring("emission_strength")},
          {CyclesMaterialTokens->out, ustring("BSDF")},
      }};
  const UsdToCyclesMapping MaterialXGltfPbr = {
      "principled_bsdf",
      {
          {TfToken("base_color"), ustring("base_color")},
          {TfToken("metallic"), ustring("metallic")},
          {TfToken("roughness"), ustring("roughness")},
          {TfToken("ior"), ustring("ior")},
          {TfToken("emissive"), ustring("emission_color")},
          {TfToken("emissive_strength"), ustring("emission_strength")},
          {TfToken("alpha"), ustring("alpha")},
          {TfToken("iridescence_thickness"), ustring("thin_film_thickness")},
          {TfToken("iridescence_ior"), ustring("thin_film_ior")},
          {CyclesMaterialTokens->out, ustring("BSDF")},
      }};
  const UsdToCyclesMapping KarmaHairSurface = {
      "principled_hair_bsdf",
      {
          {TfToken("color"), ustring("color")},
          {TfToken("base_color"), ustring("color")},
          {TfToken("melanin"), ustring("melanin")},
          {TfToken("melanin_redness"), ustring("melanin_redness")},
          {TfToken("tint"), ustring("tint")},
          {TfToken("roughness"), ustring("roughness")},
          {TfToken("radial_roughness"), ustring("radial_roughness")},
          {TfToken("coat"), ustring("coat")},
          {TfToken("ior"), ustring("ior")},
          {TfToken("cuticle_angle"), ustring("offset")},
          {CyclesMaterialTokens->out, ustring("BSDF")},
      }};
  const UsdToCyclesMapping VexPrincipledShader = {
      "principled_bsdf",
      {
          {TfToken("basecolor"), ustring("base_color")},
          {TfToken("metallic"), ustring("metallic")},
          {TfToken("rough"), ustring("roughness")},
          {TfToken("ior"), ustring("ior")},
          {TfToken("coat"), ustring("coat_weight")},
          {TfToken("coatrough"), ustring("coat_roughness")},
          {TfToken("emitcolor"), ustring("emission_color")},
          {TfToken("emitint"), ustring("emission_strength")},
          {TfToken("opac"), ustring("alpha")},
          {CyclesMaterialTokens->surface, ustring("BSDF")},
          {CyclesMaterialTokens->out, ustring("BSDF")},
      }};
  const UsdToCyclesMapping GeomPropColor3 = {
      "attribute",
      {
          {TfToken("geomprop"), ustring("attribute")},
          {CyclesMaterialTokens->out, ustring("color")},
      }};
  const UsdToCyclesMapping GeomPropScalar = {
      "attribute",
      {
          {TfToken("geomprop"), ustring("attribute")},
          {CyclesMaterialTokens->out, ustring("fac")},
      }};
  const UsdToCyclesMapping Volume = {"principled_volume", {{TfToken("out"), ustring("volume")}}};
  const UsdToCyclesMapping Bump = {"bump", {{TfToken("in"), ustring("height")},
                                           {TfToken("out"), ustring("normal")}}};
  const UsdToCyclesMapping Mapping = {"mapping", {{TfToken("in"), ustring("vector")},
                                                 {TfToken("texcoord"), ustring("vector")},
                                                 {TfToken("out"), ustring("vector")}}};
  const UsdToCyclesMapping MaterialXNormalMap = {
      "normal_map", {{TfToken("in"), ustring("color")}, {TfToken("scale"), ustring("strength")},
                     {TfToken("out"), ustring("normal")}}};
  const UsdToCyclesMapping MaterialXMix = {
      "mix", {{TfToken("bg"), ustring("color1")}, {TfToken("fg"), ustring("color2")},
              {TfToken("mix"), ustring("fac")}, {TfToken("out"), ustring("color")}}};
  const UsdToCyclesMapping MaterialXMultiply = {
      "mix", {{TfToken("in1"), ustring("color1")}, {TfToken("in2"), ustring("color2")},
              {TfToken("out"), ustring("color")}}};
  const UsdToCyclesMapping MaterialXImageColor3 = {
      "image_texture",
      {
          {TfToken("file"), ustring("filename")},
          {CyclesMaterialTokens->out, ustring("color")},
      }};
  const UsdToCyclesMapping UsdPrimvarReader = {"attribute",
                                                {{TfToken("varname"), ustring("attribute")}}};

 public:
  const UsdToCyclesMapping *findUsd(const TfToken &usdNodeType)
  {
    if (usdNodeType == CyclesMaterialTokens->UsdPreviewSurface) {
      return &UsdPreviewSurface;
    }
    if (usdNodeType == CyclesMaterialTokens->UsdUVTexture) {
      return &UsdUVTexture;
    }
    if (usdNodeType == CyclesMaterialTokens->NDStandardSurfaceSurfaceShader ||
        usdNodeType == CyclesMaterialTokens->KmaPrincipledBsdf ||
        usdNodeType == CyclesMaterialTokens->KmaStandardSurface)
    {
      return &MaterialXStandardSurface;
    }
    if (usdNodeType == CyclesMaterialTokens->NDOpenPbrSurfaceShader) {
      return &MaterialXOpenPbrSurface;
    }
    if (usdNodeType == CyclesMaterialTokens->NDGltfPbrSurfaceShader) {
      return &MaterialXGltfPbr;
    }
    if (usdNodeType == CyclesMaterialTokens->KmaHair ||
        usdNodeType == CyclesMaterialTokens->KmaHairSurface)
    {
      return &KarmaHairSurface;
    }
    if (usdNodeType == CyclesMaterialTokens->VexPrincipled2 ||
        usdNodeType == CyclesMaterialTokens->VexClassicShader ||
        usdNodeType == CyclesMaterialTokens->VexPrincipled)
    {
      return &VexPrincipledShader;
    }
    if (usdNodeType == CyclesMaterialTokens->NDGeomPropValueColor3) {
      return &GeomPropColor3;
    }
    if (usdNodeType == CyclesMaterialTokens->NDGeomPropValueFloat ||
        usdNodeType == CyclesMaterialTokens->NDGeomPropValueInteger ||
        usdNodeType == CyclesMaterialTokens->KmaGeomPropValue)
    {
      return &GeomPropScalar;
    }
    const std::string &id = usdNodeType.GetString();
    bool supported = false;
    const auto mapped = houdini_cycles::mtlx::map_node_type(id, &supported);
    if (supported) {
      if (mapped == "normal_map") return &MaterialXNormalMap;
      if (mapped == "bump") return &Bump;
      if (mapped == "mapping") return &Mapping;
      if (mapped == "mix") return &MaterialXMix;
      if (mapped == "math") return &MaterialXMultiply;
      if (mapped == "image_texture") return &MaterialXImageColor3;
      if (mapped == "principled_volume") return &Volume;
      if (mapped == "principled_hair_bsdf") return &KarmaHairSurface;
      if (mapped == "principled_bsdf") {
        if (id.find("open_pbr") != std::string::npos) return &MaterialXOpenPbrSurface;
        if (id.find("gltf") != std::string::npos) return &MaterialXGltfPbr;
        return &MaterialXStandardSurface;
      }
      if (mapped == "attribute" && id.find("PrimvarReader") == std::string::npos) {
        return id.find("color") == std::string::npos ? &GeomPropScalar : &GeomPropColor3;
      }
    }
    if (usdNodeType == CyclesMaterialTokens->UsdPrimvarReader_float ||
        usdNodeType == CyclesMaterialTokens->UsdPrimvarReader_float2 ||
        usdNodeType == CyclesMaterialTokens->UsdPrimvarReader_float3 ||
        usdNodeType == CyclesMaterialTokens->UsdPrimvarReader_float4 ||
        usdNodeType == CyclesMaterialTokens->UsdPrimvarReader_int)
    {
      return &UsdPrimvarReader;
    }

    return nullptr;
  }
  const UsdToCyclesMapping *findCycles(const ustring & /*cyclesNodeType*/)
  {
    return nullptr;
  }
};
TfStaticData<UsdToCycles> sUsdToCyles;

bool IsApprovedMaterialXScalarTextureBridge(const UsdToCyclesMapping *inputMapping,
                                            const TfToken &dstSocketName,
                                            const UsdToCyclesMapping *outputMapping,
                                            const TfToken &upstreamOutputName,
                                            const ShaderInput *input)
{
  return inputMapping ==
             sUsdToCyles->findUsd(CyclesMaterialTokens->NDStandardSurfaceSurfaceShader) &&
         outputMapping == sUsdToCyles->findUsd(CyclesMaterialTokens->NDImageColor3) &&
         upstreamOutputName == CyclesMaterialTokens->out &&
         (dstSocketName == TfToken("specular_roughness") || dstSocketName == TfToken("metalness")) &&
         input->socket_type.type == SocketType::FLOAT;
}

}  // namespace

static void AddHdCyclesIdentityOutputs(ShaderGraph *graph)
{
  const ustring instanceId(HdAovTokens->instanceId.GetString());

  OutputAOVNode *aovNode = graph->create_node<OutputAOVNode>();
  aovNode->set_name(instanceId);

  AttributeNode *instanceIdNode = graph->create_node<AttributeNode>();
  instanceIdNode->set_attribute(instanceId);

  graph->connect(instanceIdNode->output("Fac"), aovNode->input("Value"));

  const ustring elementId(HdAovTokens->elementId.GetString());

  OutputAOVNode *elementAovNode = graph->create_node<OutputAOVNode>();
  elementAovNode->set_name(elementId);

  AttributeNode *elementIdNode = graph->create_node<AttributeNode>();
  elementIdNode->set_attribute(elementId);

  graph->connect(elementIdNode->output("Fac"), elementAovNode->input("Value"));
}

void FinalizeHdCyclesShaderTextures(Scene *scene,
                                    ShaderGraph *graph,
                                    const SdfPath &materialId)
{
  if (!scene || !graph) throw std::runtime_error("Texture finalization requires an owned scene and graph");
  const auto finish = [&](auto *texture) {
    std::string filename = texture->get_filename().string();
    const std::string authoredFilename = filename;
    if (filename.empty()) return;
    if (StartsWithCaseInsensitive(filename, "op:")) {
      SetHoudiniOpImageHandle(scene, texture);
      return;
    }
    filename = MaterializeHoudiniFsTexture(ResolveLightPackagedFile(filename));
    filename = ResolveHoudiniRatImage(filename);
    const bool tiled = filename.find("<UDIM>") != std::string::npos ||
                       filename.find("<UVTILE>") != std::string::npos;
    if (!tiled && TfGetenvBool("CYCLES_TX_CACHE_ENABLE", std::getenv("CYCLES_TX_CACHE_DIR") != nullptr)) {
      const auto cached = cycles_houdini::EnsureTxCached(filename, "", true);
      if (cached.used_tx) {
        (cached.cache_hit ? g_tx_cache_hits : g_tx_cache_misses).fetch_add(1, std::memory_order_relaxed);
        filename = cached.resolved_path.string();
      }
    }
    texture->set_filename(ustring(filename));
    ResolveAutoColorSpace(texture, authoredFilename, filename);
  };
  for (ShaderNode *node : graph->nodes) {
    if (node->type == ImageTextureNode::get_node_type()) {
      auto *image = static_cast<ImageTextureNode *>(node);
      finish(image);
      SetImageTextureUdimTiles(image, image->get_filename().string(), materialId, materialId);
    }
    else if (node->type == EnvironmentTextureNode::get_node_type()) {
      finish(static_cast<EnvironmentTextureNode *>(node));
    }
  }
}

bool RefreshHdCyclesOpTextures(Scene *scene)
{
  ++g_cop_texture_epoch;
  bool changed = false;
  for (Shader *shader : scene->shaders) {
    if (!shader->graph) {
      continue;
    }
    bool shaderChanged = false;
    for (ShaderNode *node : shader->graph->nodes) {
      if (node->type == ImageTextureNode::get_node_type()) {
        auto *texture = static_cast<ImageTextureNode *>(node);
        if (StartsWithCaseInsensitive(texture->get_filename().string(), "op:")) {
          SetHoudiniOpImageHandle(scene, texture);
          shaderChanged = true;
        }
      }
      else if (node->type == EnvironmentTextureNode::get_node_type()) {
        auto *texture = static_cast<EnvironmentTextureNode *>(node);
        if (StartsWithCaseInsensitive(texture->get_filename().string(), "op:")) {
          SetHoudiniOpImageHandle(scene, texture);
          shaderChanged = true;
        }
      }
    }
    if (shaderChanged) {
      shader->tag_update(scene);
      changed = true;
    }
  }
  return changed;
}

HdCyclesMaterial::HdCyclesMaterial(const SdfPath &sprimId) : HdMaterial(sprimId) {}

/* Native material settings from hcycles-cycles ApplyMaterialSettings, adapted from
 * HdMaterialNetworkSchema data sources to Houdini 21's HdMaterialNetwork2 config. */
static bool ApplyMaterialSettings(Shader *shader, const HdMaterialNetwork2 &network)
{
  static const char *const settings[] = {
      "pass_id", "volume_stack_priority", "displacement_method", "emission_sampling_method",
      "use_transparent_shadow", "use_bump_map_correction", "use_cryptomatte_pass_through",
      "volume_sampling_method", "volume_interpolation_method", "volume_step_rate"};
  for (const char *name : settings) {
    const SocketType *socket = shader->type->find_input(ustring(name));
    if (!socket) continue;
    const auto value = network.config.find(std::string("cycles:") + name);
    if (value == network.config.end()) {
      /* Displacement defaults are derived from the authored displacement terminal. */
      if (std::string(name) != "displacement_method") shader->set_default_value(*socket);
      continue;
    }
    std::string diagnostic;
    if (!TrySetNodeValue(shader, *socket, value->second, &diagnostic)) {
      TF_RUNTIME_ERROR("Invalid native Cycles material setting %s: %s", name, diagnostic.c_str());
      return false;
    }
  }
  return true;
}

HdCyclesMaterial::~HdCyclesMaterial() = default;

HdDirtyBits HdCyclesMaterial::GetInitialDirtyBitsMask() const
{
  return DirtyBits::DirtyResource | DirtyBits::DirtyParams;
}

void HdCyclesMaterial::Sync(HdSceneDelegate *sceneDelegate,
                            HdRenderParam *renderParam,
                            HdDirtyBits *dirtyBits)
{
  if (*dirtyBits == DirtyBits::Clean) {
    return;
  }

  Initialize(renderParam);

  const SceneLock lock(renderParam);
  _scene = static_cast<HdCyclesSession *>(renderParam)->session->scene.get();
  static_cast<HdCyclesSession *>(renderParam)->sceneSyncErrors.Clear(GetId().GetString());

  const bool dirtyParams = (*dirtyBits & DirtyBits::DirtyParams);
  const bool dirtyResource = (*dirtyBits & DirtyBits::DirtyResource);

  VtValue value;
  const SdfPath &id = GetId();

  if (dirtyResource || dirtyParams) {
    if (VolumeDiagnosticsEnabled()) {
      std::fprintf(stderr,
                   "HDCYCLES_VOLUME_DIAGNOSTICS material_sync_enter material=%s dirtyResource=%s dirtyParams=%s dirtyBits=%u\n",
                   id.GetText(),
                   dirtyResource ? "true" : "false",
                   dirtyParams ? "true" : "false",
                   static_cast<unsigned>(*dirtyBits));
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material_sync_enter material=%s dirtyResource=%s dirtyParams=%s dirtyBits=%u",
                id.GetText(),
                dirtyResource ? "true" : "false",
                dirtyParams ? "true" : "false",
                static_cast<unsigned>(*dirtyBits));
    }

    // Read the original schema so MaterialX libraries and node graphs survive
    // the legacy HdMaterialNetwork2 conversion. Explicit Cycles context wins.
    const HdSceneIndexPrim materialPrim = GetLightPrim(sceneDelegate, id);
    auto materialSchema = HdMaterialSchema::GetFromParent(materialPrim.dataSource);
    const auto cyclesNetwork = materialSchema.GetMaterialNetwork(TfTokenVector{TfToken("cycles")});
    const auto materialXNetwork = materialSchema.GetMaterialNetwork(MaterialXRenderContexts());
    const auto houdiniNetwork = materialSchema.GetMaterialNetwork(
        TfTokenVector{TfToken("vex"), TfToken("kma"), TfToken()});
    const bool houdiniShader = !cyclesNetwork && IsHoudiniShaderNetwork(houdiniNetwork);
    if (houdiniShader || (!cyclesNetwork && materialXNetwork && IsMaterialXNetwork(materialXNetwork))) {
      _nodes.clear();
      try {
        const auto linearNetwork = houdiniShader ? SceneLinearColors(houdiniNetwork, id) : materialXNetwork;
        auto graph = houdiniShader ? BuildHoudiniShaderGraph(id, linearNetwork, materialPrim.dataSource) :
            BuildMaterialXShaderGraph(id, linearNetwork, materialPrim.dataSource);
        if (!graph) throw std::runtime_error("MaterialX graph translation produced no terminal");
        for (const TfToken &terminal : linearNetwork.GetTerminals().GetNames()) {
          const char *input = terminal == TfToken("surface") ? "Surface" :
                              terminal == TfToken("volume") ? "Volume" :
                              terminal == TfToken("displacement") ? "Displacement" : nullptr;
          if (input && !graph->output()->input(input)->link)
            throw std::runtime_error("MaterialX terminal could not be translated: " + terminal.GetString());
        }
        AddHdCyclesIdentityOutputs(graph.get());
        FinalizeHdCyclesShaderTextures(_scene, graph.get(), id);
        const bool displacement = graph->output()->input("Displacement")->link != nullptr;
        _shader->set_displacement_method(displacement ? DISPLACE_TRUE : DISPLACE_BUMP);
        _shader->set_graph(std::move(graph));
        _shader->tag_update(lock.scene);
        static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();
        if (std::getenv("HDCYCLES_MATERIAL_DIAGNOSTICS")) {
          std::fprintf(stderr, "HDCYCLES_MATERIAL_GRAPH material=%s translator=%s nodes=%zu\n",
                       id.GetText(), houdiniShader ? "Houdini" : "MaterialX", _shader->graph->nodes.size());
          std::fflush(stderr);
        }
      }
      catch (const std::exception &exception) {
        const std::string message = std::string(houdiniShader ? "Houdini" : "MaterialX") +
            " material " + id.GetString() + ": " + exception.what();
        _shader->set_graph(make_unique<ShaderGraph>());
        _shader->tag_update(lock.scene);
        auto *session = static_cast<HdCyclesSession *>(renderParam);
        hdcycles::RecordSceneSyncFailure(session->sceneSyncErrors, id.GetString(),
                                        session->session->progress, message);
        TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED %s", message.c_str());
      }
      *dirtyBits = DirtyBits::Clean;
      return;
    }

    const auto rejectMaterial = [&](const std::string &reason) {
      const std::string message = "Cycles material " + id.GetString() + ": " + reason;
      // Descriptors contain graph-owned pointers. Clear them before replacing
      // the rejected graph so a subsequent valid edit builds fresh nodes.
      _nodes.clear();
      _shader->set_graph(make_unique<ShaderGraph>());
      _shader->set_displacement_method(DISPLACE_BUMP);
      _shader->tag_modified();
      auto *session = static_cast<HdCyclesSession *>(renderParam);
      hdcycles::RecordSceneSyncFailure(session->sceneSyncErrors, id.GetString(),
                                      session->session->progress, message);
      TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED %s", message.c_str());
    };
    try {
    value = sceneDelegate->GetMaterialResource(id);
    if (VolumeDiagnosticsEnabled()) {
      std::fprintf(stderr,
                   "HDCYCLES_VOLUME_DIAGNOSTICS material=%s resource_empty=%s resource_type=%s isNetwork2=%s isNetworkMap=%s\n",
                   id.GetText(),
                   value.IsEmpty() ? "true" : "false",
                   value.IsEmpty() ? "<empty>" : value.GetTypeName().c_str(),
                   value.IsHolding<HdMaterialNetwork2>() ? "true" : "false",
                   value.IsHolding<HdMaterialNetworkMap>() ? "true" : "false");
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s resource_empty=%s resource_type=%s isNetwork2=%s isNetworkMap=%s",
                id.GetText(),
                value.IsEmpty() ? "true" : "false",
                value.IsEmpty() ? "<empty>" : value.GetTypeName().c_str(),
                value.IsHolding<HdMaterialNetwork2>() ? "true" : "false",
                value.IsHolding<HdMaterialNetworkMap>() ? "true" : "false");
    }
    if (DisplacementDiagnosticsEnabled()) {
      std::fprintf(stderr,
                   "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s resource_empty=%s resource_type=%s isNetwork2=%s isNetworkMap=%s\n",
                   id.GetText(),
                   value.IsEmpty() ? "true" : "false",
                   value.IsEmpty() ? "<empty>" : value.GetTypeName().c_str(),
                   value.IsHolding<HdMaterialNetwork2>() ? "true" : "false",
                   value.IsHolding<HdMaterialNetworkMap>() ? "true" : "false");
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s resource_empty=%s resource_type=%s isNetwork2=%s isNetworkMap=%s",
                id.GetText(),
                value.IsEmpty() ? "true" : "false",
                value.IsEmpty() ? "<empty>" : value.GetTypeName().c_str(),
                value.IsHolding<HdMaterialNetwork2>() ? "true" : "false",
                value.IsHolding<HdMaterialNetworkMap>() ? "true" : "false");
    }

    const HdMaterialNetwork2 *network = nullptr;
    std::unique_ptr<HdMaterialNetwork2> networkConverted;
    const bool alphaVolumeWitnessMaterial = IsAlphaVolumeWitnessMaterial(id);
    if (VolumeDiagnosticsEnabled()) {
      std::fprintf(stderr,
                   "HDCYCLES_VOLUME_DIAGNOSTICS material=%s alpha_volume_witness_material_match=%s\n",
                   id.GetText(),
                   alphaVolumeWitnessMaterial ? "true" : "false");
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s alpha_volume_witness_material_match=%s",
                id.GetText(),
                alphaVolumeWitnessMaterial ? "true" : "false");
    }
    if (value.IsHolding<HdMaterialNetwork2>()) {
      network = &value.UncheckedGet<HdMaterialNetwork2>();
      if (DisplacementDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network2_nodes=%zu network2_terminals=%zu\n",
                     id.GetText(),
                     network->nodes.size(),
                     network->terminals.size());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network2_nodes=%zu network2_terminals=%zu",
                  id.GetText(),
                  network->nodes.size(),
                  network->terminals.size());
        for (const auto &terminalEntry : network->terminals) {
          std::fprintf(stderr,
                       "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network2_terminal=%s\n",
                       id.GetText(),
                       terminalEntry.first.GetText());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network2_terminal=%s",
                    id.GetText(),
                    terminalEntry.first.GetText());
        }
      }
    }
    else if (value.IsHolding<HdMaterialNetworkMap>()) {
      const auto &networkOld = value.UncheckedGet<HdMaterialNetworkMap>();
      if (VolumeDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_VOLUME_DIAGNOSTICS material=%s network_map_contexts=%zu network_map_terminals=%zu\n",
                     id.GetText(),
                     networkOld.map.size(),
                     networkOld.terminals.size());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s network_map_contexts=%zu network_map_terminals=%zu",
                  id.GetText(),
                  networkOld.map.size(),
                  networkOld.terminals.size());
        for (const auto &networkEntry : networkOld.map) {
          std::fprintf(stderr,
                       "HDCYCLES_VOLUME_DIAGNOSTICS material=%s network_map_context=%s nodes=%zu relationships=%zu primvars=%zu\n",
                       id.GetText(),
                       networkEntry.first.GetText(),
                       networkEntry.second.nodes.size(),
                       networkEntry.second.relationships.size(),
                       networkEntry.second.primvars.size());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s network_map_context=%s nodes=%zu relationships=%zu primvars=%zu",
                    id.GetText(),
                    networkEntry.first.GetText(),
                    networkEntry.second.nodes.size(),
                    networkEntry.second.relationships.size(),
                     networkEntry.second.primvars.size());
        }
      }
      if (DisplacementDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network_map_contexts=%zu network_map_terminals=%zu\n",
                     id.GetText(),
                     networkOld.map.size(),
                     networkOld.terminals.size());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network_map_contexts=%zu network_map_terminals=%zu",
                  id.GetText(),
                  networkOld.map.size(),
                  networkOld.terminals.size());
        for (const auto &terminalEntry : networkOld.terminals) {
          std::fprintf(stderr,
                       "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network_map_terminal=%s\n",
                       id.GetText(),
                       terminalEntry.GetText());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network_map_terminal=%s",
                    id.GetText(),
                    terminalEntry.GetText());
        }
        for (const auto &networkEntry : networkOld.map) {
          std::fprintf(stderr,
                       "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network_map_context=%s nodes=%zu relationships=%zu primvars=%zu\n",
                       id.GetText(),
                       networkEntry.first.GetText(),
                       networkEntry.second.nodes.size(),
                       networkEntry.second.relationships.size(),
                       networkEntry.second.primvars.size());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network_map_context=%s nodes=%zu relationships=%zu primvars=%zu",
                    id.GetText(),
                    networkEntry.first.GetText(),
                    networkEntry.second.nodes.size(),
                    networkEntry.second.relationships.size(),
                    networkEntry.second.primvars.size());
          for (const auto &relationship : networkEntry.second.relationships) {
            const bool inputIsTerminal = std::find(networkOld.terminals.begin(),
                                                   networkOld.terminals.end(),
                                                   relationship.inputId) != networkOld.terminals.end();
            std::fprintf(stderr,
                         "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network_map_relationship context=%s inputId=%s inputName=%s outputId=%s outputName=%s inputIsTerminal=%s\n",
                         id.GetText(),
                         networkEntry.first.GetText(),
                         relationship.inputId.GetText(),
                         relationship.inputName.GetText(),
                         relationship.outputId.GetText(),
                         relationship.outputName.GetText(),
                         inputIsTerminal ? "true" : "false");
            std::fflush(stderr);
            TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s network_map_relationship context=%s inputId=%s inputName=%s outputId=%s outputName=%s inputIsTerminal=%s",
                      id.GetText(),
                      networkEntry.first.GetText(),
                      relationship.inputId.GetText(),
                      relationship.inputName.GetText(),
                      relationship.outputId.GetText(),
                      relationship.outputName.GetText(),
                      inputIsTerminal ? "true" : "false");
          }
        }
      }
      // In the case of only parameter updates, there is no need to waste time converting to a
      // HdMaterialNetwork2, as supporting HdMaterialNetworkMap for parameters only is trivial.
      if (!_nodes.empty() && !dirtyResource && !dome_material_has_texture(_shader)) {
        for (const auto &networkEntry : networkOld.map) {
          if (!UpdateParameters(networkEntry.second)) {
            rejectMaterial("parameter translation failed");
            break;
          }
        }
        _shader->tag_modified();
      }
      else {
        networkConverted = std::make_unique<HdMaterialNetwork2>();
#if PXR_VERSION >= 2205
        *networkConverted = HdConvertToHdMaterialNetwork2(networkOld);
#else
        HdMaterialNetwork2ConvertFromHdMaterialNetworkMap(networkOld, networkConverted.get());
#endif
        if (DisplacementDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s converted_network_nodes=%zu converted_network_terminals=%zu\n",
                       id.GetText(),
                       networkConverted->nodes.size(),
                       networkConverted->terminals.size());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s converted_network_nodes=%zu converted_network_terminals=%zu",
                    id.GetText(),
                    networkConverted->nodes.size(),
                    networkConverted->terminals.size());
          for (const auto &terminalEntry : networkConverted->terminals) {
            std::fprintf(stderr,
                         "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s converted_network_terminal=%s upstreamNode=%s upstreamOutput=%s\n",
                         id.GetText(),
                         terminalEntry.first.GetText(),
                         terminalEntry.second.upstreamNode.GetText(),
                         terminalEntry.second.upstreamOutputName.GetText());
            std::fflush(stderr);
            TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s converted_network_terminal=%s upstreamNode=%s upstreamOutput=%s",
                      id.GetText(),
                      terminalEntry.first.GetText(),
                      terminalEntry.second.upstreamNode.GetText(),
                      terminalEntry.second.upstreamOutputName.GetText());
          }
        }
        CyclesVolumeCompatibilityParameters volumeParameters;
        const bool volumeCompatibilityEligible =
            IsEmptyNetwork(*networkConverted) ||
            IsCyclesVolumeCompatibilityPlaceholder(*networkConverted);
        const bool cyclesVolumeCompatibilityMaterial =
            volumeCompatibilityEligible &&
            GetCyclesVolumeCompatibilityParameters(sceneDelegate, id, &volumeParameters);
        if (volumeCompatibilityEligible &&
            (cyclesVolumeCompatibilityMaterial || alphaVolumeWitnessMaterial))
        {
          if (!cyclesVolumeCompatibilityMaterial) {
            volumeParameters.density = GetAlphaVolumeWitnessDensity(sceneDelegate, id);
          }
          *networkConverted = MakeCyclesVolumeCompatibilityNetwork(id, volumeParameters);
          if (VolumeDiagnosticsEnabled()) {
            std::fprintf(stderr,
                         "HDCYCLES_VOLUME_DIAGNOSTICS material=%s volume_compatibility_network_synthesized=true explicit=%s density=%g emissionStrength=%g temperatureEnabled=%s temperature=%g nodes=%zu terminals=%zu\n",
                         id.GetText(),
                         cyclesVolumeCompatibilityMaterial ? "true" : "false",
                         volumeParameters.density,
                         volumeParameters.emissionStrength,
                         volumeParameters.useTemperature ? "true" : "false",
                         volumeParameters.temperature,
                         networkConverted->nodes.size(),
                         networkConverted->terminals.size());
            std::fflush(stderr);
            TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s volume_compatibility_network_synthesized=true explicit=%s density=%g emissionStrength=%g temperatureEnabled=%s temperature=%g nodes=%zu terminals=%zu",
                      id.GetText(),
                      cyclesVolumeCompatibilityMaterial ? "true" : "false",
                      volumeParameters.density,
                      volumeParameters.emissionStrength,
                      volumeParameters.useTemperature ? "true" : "false",
                      volumeParameters.temperature,
                      networkConverted->nodes.size(),
                      networkConverted->terminals.size());
          }
        }
        network = networkConverted.get();
      }
    }
    else {
      TF_RUNTIME_ERROR("Could not get a HdMaterialNetwork2.");
    }

    if (network) {
      if (VolumeDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_VOLUME_DIAGNOSTICS material=%s network_nodes=%zu terminals=%zu dirtyResource=%s\n",
                     id.GetText(),
                     network->nodes.size(),
                     network->terminals.size(),
                     dirtyResource ? "true" : "false");
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s network_nodes=%zu terminals=%zu dirtyResource=%s",
                  id.GetText(),
                  network->nodes.size(),
                  network->terminals.size(),
                  dirtyResource ? "true" : "false");
      }
      if (!_nodes.empty() && !dirtyResource && !dome_material_has_texture(_shader)) {
        if (!UpdateParameters(*network) || !ApplyMaterialSettings(_shader, *network)) {
          rejectMaterial("parameter or material setting translation failed");
        }
        _shader->tag_modified();
      }
      else {
        if (PopulateShaderGraph(*network)) {
          _shader->tag_modified();
        }
        else {
          rejectMaterial("shader graph translation failed");
        }
      }
    }
    }
    catch (const std::exception &exception) {
      rejectMaterial(exception.what());
    }
  }

  if (_shader->is_modified()) {
    publish_dome_material_graph(_shader, *_shader->graph, lock.scene);
    _shader->tag_update(lock.scene);
    static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();
  }

  *dirtyBits = DirtyBits::Clean;
}

bool HdCyclesMaterial::UpdateParameters(NodeDesc &nodeDesc,
                                        const std::map<TfToken, VtValue> &parameters,
                                        const SdfPath &nodePath)
{
  std::string ratWrap;
  bool authoredExtension = false;
  hdcycles_ramps::Parameters normalized;
  if (nodeDesc.strict_native) {
    try {
      normalized = hdcycles_ramps::Normalize(*nodeDesc.node->type, parameters);
    }
    catch (const std::exception &error) {
      TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                       "reason=invalid_houdini_ramp detail=%s",
                       GetId().GetText(), nodePath.GetText(), nodeDesc.runtime_type.c_str(), error.what());
      return false;
    }
  }
  for (const auto &param : nodeDesc.strict_native ? normalized : parameters) {
    // OpenUSD 25.05 synthesizes `typeName:<param>` metadata entries inside
    // HdMaterialNode2.parameters during HdMaterialNetworkMap conversion; they
    // describe USD attribute types, not Cycles shader sockets.
    if (param.first.GetString().rfind("typeName:", 0) == 0 ||
        param.first.GetString().rfind("colorSpace:", 0) == 0) {
      continue;
    }
    VtValue value = param.second;

    // See if the parameter name is in USDPreviewSurface terms, and needs to be converted
    const UsdToCyclesMapping *inputMapping = nodeDesc.mapping;
    std::string inputName = inputMapping ? inputMapping->parameterName(param.first, nullptr, &value) :
                                           param.first.GetString();
    if (nodeDesc.strict_native &&
        !hdcycles_catalog::DecodeCyclesAuthoringName(inputName, &inputName))
    {
      TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                       "reason=invalid_encoded_parameter authored=%s",
                       GetId().GetText(),
                       nodePath.GetText(),
                       nodeDesc.runtime_type.c_str(),
                       param.first.GetText());
      return false;
    }

    authoredExtension |= inputName == "extension" || inputName == "wrapS" || inputName == "wrapT";

    // Find the input to write the parameter value to
    const SocketType *input = nullptr;
    for (const SocketType &socket : nodeDesc.node->type->inputs) {
      if ((nodeDesc.strict_native && socket.name.string() == inputName) ||
          (!nodeDesc.strict_native &&
           (string_iequals(socket.name.string(), inputName) || socket.ui_name == inputName)))
      {
        input = &socket;
        break;
      }
    }

    if (!input) {
      TF_WARN("Could not find parameter '%s' on node '%s'",
              param.first.GetText(),
              nodePath.GetText());
      if (DisplacementDiagnosticsEnabled() && IsDisplacementParameter(param.first)) {
        std::fprintf(stderr,
                     "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s parameter_missing_socket node=%s authored=%s mapped=%s value=%s type=%s\n",
                     GetId().GetText(),
                     nodePath.GetText(),
                     param.first.GetText(),
                     inputName.c_str(),
                     DisplacementDiagnosticValue(value),
                     value.GetTypeName().c_str());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s parameter_missing_socket node=%s authored=%s mapped=%s value=%s type=%s",
                  GetId().GetText(),
                  nodePath.GetText(),
                  param.first.GetText(),
                  inputName.c_str(),
                  DisplacementDiagnosticValue(value),
                  value.GetTypeName().c_str());
      }
      if (nodeDesc.strict_native) {
        std::fprintf(stderr,
                     "HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                     "reason=missing_parameter_socket authored=%s decoded=%s\n",
                     GetId().GetText(),
                     nodePath.GetText(),
                     nodeDesc.runtime_type.c_str(),
                     param.first.GetText(),
                     inputName.c_str());
        std::fflush(stderr);
        TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                         "reason=missing_parameter_socket authored=%s decoded=%s",
                         GetId().GetText(),
                         nodePath.GetText(),
                         nodeDesc.runtime_type.c_str(),
                         param.first.GetText(),
                         inputName.c_str());
        return false;
      }
      continue;
    }

    if (DisplacementDiagnosticsEnabled() && IsDisplacementParameter(param.first)) {
      std::fprintf(stderr,
                   "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s parameter_apply node=%s authored=%s mapped=%s socket=%s value=%s type=%s\n",
                   GetId().GetText(),
                   nodePath.GetText(),
                   param.first.GetText(),
                   inputName.c_str(),
                   input->name.string().c_str(),
                   DisplacementDiagnosticValue(value),
                   value.GetTypeName().c_str());
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s parameter_apply node=%s authored=%s mapped=%s socket=%s value=%s type=%s",
                GetId().GetText(),
                nodePath.GetText(),
                param.first.GetText(),
                inputName.c_str(),
                input->name.string().c_str(),
                DisplacementDiagnosticValue(value),
                value.GetTypeName().c_str());
    }

    const auto colorMetadata = parameters.find(TfToken("colorSpace:" + param.first.GetString()));
    if (colorMetadata != parameters.end() && input->type == SocketType::COLOR) {
      const VtValue &metadata = colorMetadata->second;
      const std::string sourceName = metadata.IsHolding<TfToken>() ?
          metadata.UncheckedGet<TfToken>().GetString() :
          metadata.IsHolding<std::string>() ? metadata.UncheckedGet<std::string>() : std::string();
      if (!sourceName.empty() && sourceName != "data" && sourceName != "raw" &&
          sourceName != "identity") {
#ifdef HDCYCLES_HAS_USD_COLORSPACE
        const TfToken sourceSpace(sourceName);
        const TfToken targetSpace(ColorSpaceManager::get_scene_linear_interop_id());
        const VtValue rgb = VtValue::Cast<GfVec3f>(value);
        if (!GfColorSpace::IsValid(sourceSpace) || !GfColorSpace::IsValid(targetSpace) ||
            !rgb.IsHolding<GfVec3f>()) {
          TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s socket=%s "
                           "reason=unsupported_color_space source=%s target=%s",
                           GetId().GetText(), nodePath.GetText(), inputName.c_str(),
                           sourceName.c_str(), targetSpace.GetText());
          return false;
        }
        const GfColor authored(rgb.UncheckedGet<GfVec3f>(), GfColorSpace(sourceSpace));
        value = VtValue(GfColor(authored, GfColorSpace(targetSpace)).GetRGB());
#else
        TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s "
                         "reason=color_space_conversion_unavailable source=%s",
                         GetId().GetText(), nodePath.GetText(), sourceName.c_str());
        return false;
#endif
      }
    }
    if (nodeDesc.strict_native) {
      std::string diagnostic;
      if (!TrySetNodeValue(nodeDesc.node, *input, value, &diagnostic)) {
        std::fprintf(stderr,
                     "HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                     "socket=%s expectedType=%d actualType=%s reason=%s\n",
                     GetId().GetText(),
                     nodePath.GetText(),
                     nodeDesc.runtime_type.c_str(),
                     input->name.string().c_str(),
                     int(input->type),
                     value.GetTypeName().c_str(),
                     diagnostic.c_str());
        std::fflush(stderr);
        TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                         "socket=%s expectedType=%d actualType=%s reason=%s",
                         GetId().GetText(),
                         nodePath.GetText(),
                         nodeDesc.runtime_type.c_str(),
                         input->name.string().c_str(),
                         int(input->type),
                         value.GetTypeName().c_str(),
                         diagnostic.c_str());
        return false;
      }
    }
    else {
      SetNodeValue(nodeDesc.node, *input, value);
    }
    if (inputName == "filename" && nodeDesc.node->type->name == "image_texture") {
      std::string cyclesFilename = nodeDesc.node->get_string(*input).string();
      if (StartsWithCaseInsensitive(cyclesFilename, "op:")) {
        // The handle is created after every parameter (including colorspace,
        // interpolation and alpha mode) has been translated below.
        continue;
      }
      const std::string materializedFilename = MaterializeHoudiniFsTexture(cyclesFilename);
      if (materializedFilename != cyclesFilename) {
        cyclesFilename = materializedFilename;
        nodeDesc.node->set(*input, ustring(cyclesFilename));
      }
      ratWrap = HoudiniRatImageWrap(cyclesFilename);
      const std::string decodedFilename = ResolveHoudiniRatImage(cyclesFilename);
      if (decodedFilename != cyclesFilename) {
        cyclesFilename = decodedFilename;
        nodeDesc.node->set(*input, ustring(cyclesFilename));
      }
      if ((TfGetenvBool("CYCLES_TX_CACHE_ENABLE", std::getenv("CYCLES_TX_CACHE_DIR") != nullptr)) &&
          cyclesFilename.find("<UDIM>") == std::string::npos)
      {
        const cycles_houdini::TxCacheResult txRes =
            cycles_houdini::EnsureTxCached(cyclesFilename, "", true);
        if (txRes.used_tx) {
          if (txRes.cache_hit) {
            g_tx_cache_hits.fetch_add(1, std::memory_order_relaxed);
          }
          else {
            g_tx_cache_misses.fetch_add(1, std::memory_order_relaxed);
          }
          const std::string txPath = txRes.resolved_path.string();
          std::fprintf(stderr,
                       "HDCYCLES_TX_CACHE event=%s src=%s tx=%s hits=%llu misses=%llu\n",
                       txRes.cache_hit ? "hit" : "miss",
                       cyclesFilename.c_str(),
                       txPath.c_str(),
                       static_cast<unsigned long long>(GetHdCyclesTxCacheHits()),
                       static_cast<unsigned long long>(GetHdCyclesTxCacheMisses()));
          std::fflush(stderr);
          cyclesFilename = txPath;
          nodeDesc.node->set(*input, ustring(cyclesFilename));
        }
        else if (!txRes.error.empty()) {
          std::fprintf(stderr,
                       "HDCYCLES_TX_CACHE event=fallback src=%s error=%s\n",
                       cyclesFilename.c_str(),
                       txRes.error.c_str());
          std::fflush(stderr);
        }
      }
      SetImageTextureUdimTiles(nodeDesc.node, cyclesFilename, GetId(), nodePath);
      LogTextureFilenameDiagnostic(GetId(),
                                   nodePath,
                                   param.first,
                                   inputName,
                                   param.second,
                                   cyclesFilename);
    }

    if (DisplacementDiagnosticsEnabled() && IsDisplacementParameter(param.first)) {
      std::fprintf(stderr,
                   "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s parameter_applied node=%s authored=%s socket=%s\n",
                   GetId().GetText(),
                   nodePath.GetText(),
                   param.first.GetText(),
                   input->name.string().c_str());
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s parameter_applied node=%s authored=%s socket=%s",
                GetId().GetText(),
                nodePath.GetText(),
                param.first.GetText(),
                input->name.string().c_str());
    }

    if (param.first == TfToken("emissiveColor") &&
        inputName == CyclesMaterialTokens->emissionColor.GetString() &&
        IsNonzeroUsdPreviewEmission(value))
    {
      const SocketType *emissionStrengthInput = nullptr;
      for (const SocketType &socket : nodeDesc.node->type->inputs) {
        if (socket.ui_name == CyclesMaterialTokens->emissionStrength.GetString()) {
          emissionStrengthInput = &socket;
          break;
        }
      }
      if (emissionStrengthInput) {
        SetNodeValue(nodeDesc.node, *emissionStrengthInput, VtValue(1.0f));
      }
    }
  }
  if (nodeDesc.node->type == ImageTextureNode::get_node_type()) {
    auto *texture = static_cast<ImageTextureNode *>(nodeDesc.node);
    if (!authoredExtension && !ratWrap.empty()) {
      if (ratWrap == "black") texture->set_extension(EXTENSION_CLIP);
      else if (ratWrap == "clamp") texture->set_extension(EXTENSION_EXTEND);
      else if (ratWrap == "periodic") texture->set_extension(EXTENSION_REPEAT);
      else if (ratWrap == "mirror") texture->set_extension(EXTENSION_MIRROR);
    }
    if (StartsWithCaseInsensitive(texture->get_filename().string(), "op:")) {
      SetHoudiniOpImageHandle(_scene, texture);
    }
  }
  return true;
}

bool HdCyclesMaterial::UpdateParameters(const HdMaterialNetwork &network)
{
  for (const HdMaterialNode &nodeEntry : network.nodes) {
    const SdfPath &nodePath = nodeEntry.path;

    const auto nodeIt = _nodes.find(nodePath);
    if (nodeIt == _nodes.end()) {
      TF_RUNTIME_ERROR("Could not update parameters on missing node '%s'", nodePath.GetText());
      return false;
    }

    if (!UpdateParameters(nodeIt->second, nodeEntry.parameters, nodePath)) return false;
  }
  return true;
}

bool HdCyclesMaterial::UpdateParameters(const HdMaterialNetwork2 &network)
{
  for (const auto &nodeEntry : network.nodes) {
    const SdfPath &nodePath = nodeEntry.first;

    const auto nodeIt = _nodes.find(nodePath);
    if (nodeIt == _nodes.end()) {
      TF_RUNTIME_ERROR("Could not update parameters on missing node '%s'", nodePath.GetText());
      return false;
    }

    if (!UpdateParameters(nodeIt->second, nodeEntry.second.parameters, nodePath)) return false;
  }
  return true;
}

bool HdCyclesMaterial::UpdateConnections(NodeDesc &nodeDesc,
                                         const HdMaterialNode2 &matNode,
                                         const SdfPath &nodePath,
                                         ShaderGraph *shaderGraph)
{
  for (const auto &connection : matNode.inputConnections) {
    const TfToken &dstSocketName = connection.first;

    const UsdToCyclesMapping *inputMapping = nodeDesc.mapping;
    std::string inputName = inputMapping ? inputMapping->parameterName(dstSocketName, nullptr) :
                                           dstSocketName.GetString();
    if (nodeDesc.strict_native &&
        !hdcycles_catalog::DecodeCyclesAuthoringName(inputName, &inputName))
    {
      TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                       "reason=invalid_encoded_input authored=%s",
                       GetId().GetText(),
                       nodePath.GetText(),
                       nodeDesc.runtime_type.c_str(),
                       dstSocketName.GetText());
      return false;
    }

    // Find the input to connect to on the passed in node
    ShaderInput *input = nullptr;
    for (ShaderInput *in : nodeDesc.node->inputs) {
      if ((nodeDesc.strict_native && in->socket_type.name.string() == inputName) ||
          (!nodeDesc.strict_native &&
           string_iequals(in->socket_type.name.string(), inputName)))
      {
        input = in;
        break;
      }
    }

    if (!input) {
      TF_WARN("Ignoring connection on '%s.%s', input '%s' was not found",
              nodePath.GetText(),
              dstSocketName.GetText(),
              dstSocketName.GetText());
      if (nodeDesc.strict_native) {
        TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                         "reason=missing_connection_input authored=%s decoded=%s",
                         GetId().GetText(),
                         nodePath.GetText(),
                         nodeDesc.runtime_type.c_str(),
                         dstSocketName.GetText(),
                         inputName.c_str());
        return false;
      }
      continue;
    }

    // Now find the output to connect from
    const auto &connectedNodes = connection.second;
    if (connectedNodes.size() != 1) {
      if (nodeDesc.strict_native) {
        TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                         "socket=%s reason=expected_one_connection actual=%zu",
                         GetId().GetText(),
                         nodePath.GetText(),
                         nodeDesc.runtime_type.c_str(),
                         inputName.c_str(),
                         connectedNodes.size());
        return false;
      }
      if (connectedNodes.empty()) {
        continue;
      }
    }

    // TODO: Hydra allows multiple connections of the same input
    //       Unsure how to handle this in Cycles, so just use the first
    if (connectedNodes.size() > 1) {
      TF_WARN(
          "Ignoring multiple connections to '%s.%s'", nodePath.GetText(), dstSocketName.GetText());
    }

    const SdfPath &upstreamNodePath = connectedNodes.front().upstreamNode;
    const TfToken &upstreamOutputName = connectedNodes.front().upstreamOutputName;

    const auto srcNodeIt = _nodes.find(upstreamNodePath);
    if (srcNodeIt == _nodes.end()) {
      TF_WARN("Ignoring connection from '%s.%s' to '%s.%s', node '%s' was not found",
              upstreamNodePath.GetText(),
              upstreamOutputName.GetText(),
              nodePath.GetText(),
              dstSocketName.GetText(),
              upstreamNodePath.GetText());
      if (nodeDesc.strict_native) {
        TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                         "socket=%s reason=missing_upstream_node upstream=%s",
                         GetId().GetText(),
                         nodePath.GetText(),
                         nodeDesc.runtime_type.c_str(),
                         inputName.c_str(),
                         upstreamNodePath.GetText());
        return false;
      }
      continue;
    }

    const UsdToCyclesMapping *outputMapping = srcNodeIt->second.mapping;
    std::string outputName = outputMapping ? outputMapping->parameterName(upstreamOutputName, input) :
                                            upstreamOutputName.GetString();
    if (srcNodeIt->second.strict_native &&
        !hdcycles_catalog::DecodeCyclesAuthoringName(outputName, &outputName))
    {
      TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s runtimeType=%s "
                       "reason=invalid_encoded_output authored=%s",
                       GetId().GetText(),
                       upstreamNodePath.GetText(),
                       srcNodeIt->second.runtime_type.c_str(),
                       upstreamOutputName.GetText());
      return false;
    }

    ShaderOutput *output = nullptr;
    for (ShaderOutput *out : srcNodeIt->second.node->outputs) {
      if ((srcNodeIt->second.strict_native && out->socket_type.name.string() == outputName) ||
          (!srcNodeIt->second.strict_native &&
           string_iequals(out->socket_type.name.string(), outputName)))
      {
        output = out;
        break;
      }
    }

    if (!output) {
      TF_WARN("Ignoring connection from '%s.%s' to '%s.%s', output '%s' was not found",
              upstreamNodePath.GetText(),
              upstreamOutputName.GetText(),
              nodePath.GetText(),
              dstSocketName.GetText(),
              upstreamOutputName.GetText());
      if (nodeDesc.strict_native || srcNodeIt->second.strict_native) {
        TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s from=%s.%s to=%s.%s "
                         "reason=missing_connection_output",
                         GetId().GetText(),
                         upstreamNodePath.GetText(),
                         outputName.c_str(),
                         nodePath.GetText(),
                         inputName.c_str());
        return false;
      }
      continue;
    }

    if (dstSocketName == TfToken("normal") &&
        matNode.nodeTypeId == CyclesMaterialTokens->UsdPreviewSurface &&
        outputMapping == sUsdToCyles->findUsd(CyclesMaterialTokens->UsdUVTexture)) {
      // UsdPreviewSurface consumes a tangent-space normal. Cycles NormalMap
      // decodes the conventional texture scale/bias and builds the tangent frame.
      auto *normal = shaderGraph->create_node<NormalMapNode>();
      shaderGraph->connect(output, normal->input("Color"));
      shaderGraph->connect(normal->output("Normal"), input);
      continue;
    }
    if (dstSocketName == TfToken("emissiveColor") && matNode.nodeTypeId == CyclesMaterialTokens->UsdPreviewSurface) {
      static_cast<PrincipledBsdfNode *>(nodeDesc.node)->set_emission_strength(1.0f);
    }
    if (outputMapping && outputMapping->nodeType() == "image_texture" &&
        (upstreamOutputName == CyclesMaterialTokens->r ||
         upstreamOutputName == CyclesMaterialTokens->g ||
         upstreamOutputName == CyclesMaterialTokens->b)) {
      auto *split = shaderGraph->create_node<SeparateColorNode>();
      shaderGraph->connect(output, split->input("Color"));
      shaderGraph->connect(split->output(upstreamOutputName == CyclesMaterialTokens->r ? "Red" :
                                         upstreamOutputName == CyclesMaterialTokens->g ? "Green" : "Blue"), input);
      continue;
    }
    if (IsApprovedMaterialXScalarTextureBridge(
            inputMapping, dstSocketName, outputMapping, upstreamOutputName, input))
    {
      SeparateColorNode *const separateNode = shaderGraph->create_node<SeparateColorNode>();
      shaderGraph->connect(output, separateNode->input("Color"));
      shaderGraph->connect(separateNode->output("Red"), input);
      continue;
    }

    // Cycles inserts ConvertNode for scalar and float3 socket conversions.
    // Keep nonnumeric types exact: a closure or string mismatch is an error.
    const auto isNumeric = [](const SocketType::Type type) {
      return type == SocketType::FLOAT || type == SocketType::INT ||
             type == SocketType::COLOR || type == SocketType::VECTOR ||
             type == SocketType::POINT || type == SocketType::NORMAL;
    };
    if ((nodeDesc.strict_native || srcNodeIt->second.strict_native) &&
        output->socket_type.type != input->socket_type.type &&
        !(isNumeric(output->socket_type.type) && isNumeric(input->socket_type.type)))
    {
      TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s from=%s.%s to=%s.%s "
                       "reason=incompatible_socket_types outputType=%d inputType=%d",
                       GetId().GetText(),
                       upstreamNodePath.GetText(),
                       outputName.c_str(),
                       nodePath.GetText(),
                       inputName.c_str(),
                       int(output->socket_type.type),
                       int(input->socket_type.type));
      return false;
    }

    shaderGraph->connect(output, input);
  }
  return true;
}

bool HdCyclesMaterial::PopulateShaderGraph(const HdMaterialNetwork2 &networkMap)
{
  // Cycles 5.3 initializes native registrations during find/type_names.
  (void)DomeTextureNode::get_node_type();
  (void)OutlineNode::get_node_type();
  (void)ParallaxOcclusionNode::get_node_type();
  _nodes.clear();

  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  bool enable_true_displacement = false;
  auto reject_graph = [&](const char *reason) -> bool {
    std::fprintf(stderr,
                 "HDCYCLES_MATERIAL_REJECTED material=%s catalog=%s reason=%s\n",
                 GetId().GetText(),
                 "e85000dd3f261bb720e6083267ef70aa89247db632e5364bf5e1d95932eada84",
                 reason);
    std::fflush(stderr);
    TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s catalog=%s reason=%s",
                     GetId().GetText(),
                     "e85000dd3f261bb720e6083267ef70aa89247db632e5364bf5e1d95932eada84",
                     reason);
    _nodes.clear();
    graph.reset();
    return false;
  };

  // Iterate all the nodes first and build a complete but unconnected graph with parameters set
  for (const auto &nodeEntry : networkMap.nodes) {
    NodeDesc nodeDesc = {};
    const SdfPath &nodePath = nodeEntry.first;

    const auto nodeIt = _nodes.find(nodePath);
    // Create new node only if it does not exist yet
    if (nodeIt != _nodes.end()) {
      nodeDesc = nodeIt->second;
    }
    else {
      // E.g. cycles_principled_bsdf or UsdPreviewSurface
      const std::string &nodeTypeId = nodeEntry.second.nodeTypeId.GetString();

      std::string runtimeType;
      const hdcycles_catalog::NativeIdentifierStatus identifierStatus =
          hdcycles_catalog::ParseCyclesNodeIdentifier(nodeTypeId, &runtimeType);
      if (identifierStatus == hdcycles_catalog::NativeIdentifierStatus::Invalid) {
        TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED material=%s node=%s "
                         "reason=invalid_native_identifier nodeTypeId=%s",
                         GetId().GetText(),
                         nodePath.GetText(),
                         nodeTypeId.c_str());
        return reject_graph("invalid_native_identifier");
      }

      ustring cyclesType(nodeTypeId);
      if (identifierStatus == hdcycles_catalog::NativeIdentifierStatus::Valid) {
        nodeDesc.strict_native = true;
        nodeDesc.runtime_type = runtimeType;
        cyclesType = runtimeType;
        nodeDesc.mapping = sUsdToCyles->findCycles(cyclesType);
      }
      else {
        // Check if any remapping is needed (e.g. for USDPreviewSurface to Cycles nodes)
        nodeDesc.mapping = sUsdToCyles->findUsd(nodeEntry.second.nodeTypeId);
        if (nodeDesc.mapping) {
          cyclesType = nodeDesc.mapping->nodeType();
        }
      }

      if (DisplacementDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s node_create_attempt=%s nodeTypeId=%s cyclesType=%s\n",
                     GetId().GetText(),
                     nodePath.GetText(),
                     nodeTypeId.c_str(),
                     cyclesType.c_str());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s node_create_attempt=%s nodeTypeId=%s cyclesType=%s",
                  GetId().GetText(),
                  nodePath.GetText(),
                  nodeTypeId.c_str(),
                  cyclesType.c_str());
      }
      if (cyclesType == "displacement") {
        nodeDesc.node = graph->create_node<DisplacementNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (cyclesType == "image_texture") {
        nodeDesc.node = graph->create_node<ImageTextureNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (cyclesType == "mix" && (nodeTypeId.find("multiply") != std::string::npos ||
                                      nodeTypeId.find("add") != std::string::npos)) {
        auto *multiply = graph->create_node<MixNode>();
        multiply->set_mix_type(nodeTypeId.find("multiply") != std::string::npos ? NODE_MIX_MUL : NODE_MIX_ADD);
        multiply->set_fac(1.0f);
        nodeDesc.node = multiply;
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (cyclesType == "normal_map") {
        nodeDesc.node = graph->create_node<NormalMapNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (cyclesType == "bump") {
        nodeDesc.node = graph->create_node<BumpNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (cyclesType == "emission") {
        nodeDesc.node = graph->create_node<EmissionNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (cyclesType == "mix_closure") {
        nodeDesc.node = graph->create_node<MixClosureNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (cyclesType == "material_output") {
        nodeDesc.node = graph->create_node<MixClosureNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (cyclesType == "principled_volume") {
        nodeDesc.node = graph->create_node<PrincipledVolumeNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (nodeTypeId == "ND_standard_volume_surfaceshader") {
        nodeDesc.node = graph->create_node<PrincipledVolumeNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (cyclesType == "glass_bsdf") {
        nodeDesc.node = graph->create_node<GlassBsdfNode>();
        _nodes.emplace(nodePath, nodeDesc);
        if (NativeGlassDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_NATIVE_GLASS_DIAGNOSTICS event=ingested material=%s node=%s "
                       "nodeTypeId=%s cyclesType=glass_bsdf\n",
                       GetId().GetText(),
                       nodePath.GetText(),
                       nodeTypeId.c_str());
          std::fflush(stderr);
        }
      }
      else if (cyclesType == "principled_bsdf") {
        nodeDesc.node = graph->create_node<PrincipledBsdfNode>();
        _nodes.emplace(nodePath, nodeDesc);
        if (NativePrincipledDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_NATIVE_PRINCIPLED_DIAGNOSTICS event=ingested material=%s "
                       "node=%s nodeTypeId=%s cyclesType=principled_bsdf\n",
                       GetId().GetText(),
                       nodePath.GetText(),
                       nodeTypeId.c_str());
          std::fflush(stderr);
        }
      }
      else if (cyclesType == "principled_hair_bsdf") {
        nodeDesc.node = graph->create_node<PrincipledHairBsdfNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
      else if (cyclesType == "displacement") {
        nodeDesc.node = graph->create_node<DisplacementNode>();
        _nodes.emplace(nodePath, nodeDesc);
      }
#ifdef WITH_OSL
      else if (nodeTypeId == "CyclesOSLShader" || nodeTypeId == "osl_script" ||
               nodeTypeId == "cycles:osl" || nodeTypeId.rfind("cycles_osl_", 0) == 0)
      {
        nodeDesc.strict_native = false;
        std::string oslFile;
        if (nodeTypeId.rfind("cycles_osl_", 0) == 0) {
          const auto stem = nodeTypeId.substr(11);
          if (!stem.empty() && stem.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") == std::string::npos) {
            const auto search = TfGetenv("CYCLES_OSL_PATH");
#ifdef _WIN32
            constexpr char separator = ';';
#else
            constexpr char separator = ':';
#endif
            size_t begin = 0;
            while (begin < search.size()) {
              const auto end = search.find(separator, begin);
              const auto dir = search.substr(begin, end - begin);
              const auto file = std::filesystem::path(dir) / (stem + ".osl");
              std::error_code ec;
              if (!dir.empty() && std::filesystem::is_regular_file(file, ec)) {
                oslFile = file.string();
                break;
              }
              if (end == std::string::npos) break;
              begin = end + 1;
            }
          }
        }
        for (const char *pname : {"filepath", "file", "osl_file", "cycles:osl:filepath"}) {
          const auto pit = nodeEntry.second.parameters.find(TfToken(pname));
          if (pit != nodeEntry.second.parameters.end()) {
            if (pit->second.IsHolding<SdfAssetPath>()) {
              const SdfAssetPath &ap = pit->second.UncheckedGet<SdfAssetPath>();
              oslFile = ap.GetResolvedPath().empty() ? ap.GetAssetPath() : ap.GetResolvedPath();
              break;
            }
            if (pit->second.IsHolding<std::string>()) {
              oslFile = pit->second.UncheckedGet<std::string>();
              break;
            }
          }
        }
        std::string osoPath;
        std::string oslErr;
        OSLNode *oslNode = nullptr;
        if (!oslFile.empty() && _scene != nullptr && CompileOslFileCached(oslFile, osoPath, oslErr)) {
          oslNode = OSLShaderManager::osl_node(graph.get(), _scene, osoPath);
        }
        if (oslNode != nullptr) {
          nodeDesc.node = oslNode;
          _nodes.emplace(nodePath, nodeDesc);
          std::fprintf(stderr,
                       "HDCYCLES_OSL_NODE event=loaded material=%s node=%s oso=%s\n",
                       GetId().GetText(),
                       nodePath.GetText(),
                       osoPath.c_str());
          std::fflush(stderr);
        }
        else {
          std::fprintf(stderr,
                       "HDCYCLES_OSL_FALLBACK material=%s node=%s file=%s reason=%s\n",
                       GetId().GetText(),
                       nodePath.GetText(),
                       oslFile.c_str(),
                       oslErr.empty() ? "osl_node_create_failed" : oslErr.c_str());
          std::fflush(stderr);
          TF_WARN("HDCYCLES_OSL_FALLBACK material=%s node=%s file=%s reason=%s",
                  GetId().GetText(),
                  nodePath.GetText(),
                  oslFile.c_str(),
                  oslErr.empty() ? "osl_node_create_failed" : oslErr.c_str());
          PrincipledBsdfNode *fallbackNode = graph->create_node<PrincipledBsdfNode>();
          fallbackNode->set_base_color(make_float3(0.0f, 0.0f, 0.0f));
          fallbackNode->set_specular_ior_level(0.0f);
          fallbackNode->set_emission_color(make_float3(1.0f, 0.0f, 1.0f));
          fallbackNode->set_emission_strength(1.0f);
          fallbackNode->set_roughness(1.0f);
          nodeDesc.node = fallbackNode;
          nodeDesc.mapping = sUsdToCyles->findUsd(CyclesMaterialTokens->NDStandardSurfaceSurfaceShader);
          _nodes.emplace(nodePath, nodeDesc);
        }
      }
#endif
      // If it's a native Cycles' node-type, just do the lookup now.
      else if (const NodeType *nodeType = NodeType::find(cyclesType)) {
        nodeDesc.node = graph->create_node(nodeType);
        _nodes.emplace(nodePath, nodeDesc);
        if (DisplacementDiagnosticsEnabled() && cyclesType == "displacement") {
          std::fprintf(stderr,
                       "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s node_create_success=%s nodeTypeId=%s cyclesType=%s method=node_type_lookup\n",
                       GetId().GetText(),
                       nodePath.GetText(),
                       nodeTypeId.c_str(),
                       cyclesType.c_str());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s node_create_success=%s nodeTypeId=%s cyclesType=%s method=node_type_lookup",
                    GetId().GetText(),
                    nodePath.GetText(),
                    nodeTypeId.c_str(),
                    cyclesType.c_str());
        }
        if (VolumeDiagnosticsEnabled() && nodeDesc.strict_native) {
          std::fprintf(stderr,
                       "HDCYCLES_VOLUME_DIAGNOSTICS material=%s native_node=%s nodeTypeId=%s cyclesType=%s\n",
                       GetId().GetText(),
                       nodePath.GetText(),
                       nodeTypeId.c_str(),
                       cyclesType.c_str());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s native_node=%s nodeTypeId=%s cyclesType=%s",
                    GetId().GetText(),
                    nodePath.GetText(),
                    nodeTypeId.c_str(),
                    cyclesType.c_str());
        }
      }
      else if (cyclesType == "displacement" &&
               (nodeTypeId == "cycles_displacement" || nodeTypeId == "cycles:displacement" ||
                nodeTypeId == "displacement"))
      {
        nodeDesc.node = graph->create_node<DisplacementNode>();
        _nodes.emplace(nodePath, nodeDesc);
        if (DisplacementDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s node_create_success=%s nodeTypeId=%s cyclesType=%s method=direct_displacement_node\n",
                       GetId().GetText(),
                       nodePath.GetText(),
                       nodeTypeId.c_str(),
                       cyclesType.c_str());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s node_create_success=%s nodeTypeId=%s cyclesType=%s method=direct_displacement_node",
                    GetId().GetText(),
                    nodePath.GetText(),
                    nodeTypeId.c_str(),
                    cyclesType.c_str());
        }
      }
      else {
        if (DisplacementDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s node_create_failed=%s nodeTypeId=%s cyclesType=%s\n",
                       GetId().GetText(),
                       nodePath.GetText(),
                       nodeTypeId.c_str(),
                       cyclesType.c_str());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s node_create_failed=%s nodeTypeId=%s cyclesType=%s",
                    GetId().GetText(),
                    nodePath.GetText(),
                    nodeTypeId.c_str(),
                    cyclesType.c_str());
        }
        if (VolumeDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_VOLUME_DIAGNOSTICS material=%s node_create_failed=%s nodeTypeId=%s cyclesType=%s\n",
                       GetId().GetText(),
                       nodePath.GetText(),
                       nodeTypeId.c_str(),
                       cyclesType.c_str());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s node_create_failed=%s nodeTypeId=%s cyclesType=%s",
                    GetId().GetText(),
                    nodePath.GetText(),
                    nodeTypeId.c_str(),
                    cyclesType.c_str());
        }
        TF_RUNTIME_ERROR("Could not create node '%s'", nodePath.GetText());
        if (nodeDesc.strict_native) {
          return reject_graph("missing_native_node_type");
        }
        std::fprintf(stderr,
                     "HDCYCLES_SHADER_FALLBACK material=%s node=%s nodeTypeId=%s reason=unsupported_shader_node\n",
                     GetId().GetText(),
                     nodePath.GetText(),
                     nodeTypeId.c_str());
        std::fflush(stderr);
        TF_WARN("HDCYCLES_SHADER_FALLBACK material=%s node=%s nodeTypeId=%s reason=unsupported_shader_node",
                GetId().GetText(),
                nodePath.GetText(),
                nodeTypeId.c_str());
        PrincipledBsdfNode *fallbackNode = graph->create_node<PrincipledBsdfNode>();
        fallbackNode->set_base_color(make_float3(0.0f, 0.0f, 0.0f));
        fallbackNode->set_specular_ior_level(0.0f);
        fallbackNode->set_emission_color(make_float3(1.0f, 0.0f, 1.0f));
        fallbackNode->set_emission_strength(1.0f);
        fallbackNode->set_roughness(1.0f);
        nodeDesc.node = fallbackNode;
        nodeDesc.mapping = sUsdToCyles->findUsd(CyclesMaterialTokens->NDStandardSurfaceSurfaceShader);
        _nodes.emplace(nodePath, nodeDesc);
      }
      if (nodeDesc.node && nodeDesc.strict_native && NativeNodeDiagnosticsEnabled())
      {
        std::fprintf(stderr,
                     "HDCYCLES_NATIVE_NODE_DIAGNOSTICS event=ingested material=%s node=%s "
                     "nodeTypeId=%s cyclesType=%s backend=%s\n",
                     GetId().GetText(),
                     nodePath.GetText(),
                     nodeTypeId.c_str(),
                     cyclesType.c_str(),
                     _scene && _scene->shader_manager->use_osl() ? "OSL" : "SVM");
        std::fflush(stderr);
      }
    }

    if (!UpdateParameters(nodeDesc, nodeEntry.second.parameters, nodePath)) {
      return reject_graph("parameter_translation_failed");
    }
  }

  // Now that all nodes have been constructed, iterate the network again and build up any
  // connections between nodes
  for (const auto &nodeEntry : networkMap.nodes) {
    const SdfPath &nodePath = nodeEntry.first;

    const auto nodeIt = _nodes.find(nodePath);
    if (nodeIt == _nodes.end()) {
      TF_RUNTIME_ERROR("Could not find node '%s' to connect", nodePath.GetText());
      return reject_graph("connection_node_missing");
    }

    if (!UpdateConnections(nodeIt->second, nodeEntry.second, nodePath, graph.get())) {
      return reject_graph("connection_translation_failed");
    }
  }

  // Finally connect the terminals to the graph output (Surface, Volume, Displacement)
  for (const auto &terminalEntry : networkMap.terminals) {
    const TfToken &terminalName = terminalEntry.first;
    const HdMaterialConnection2 &connection = terminalEntry.second;

    const auto nodeIt = _nodes.find(connection.upstreamNode);
    if (nodeIt == _nodes.end()) {
      if (DisplacementDiagnosticsEnabled() && IsDisplacementTerminal(terminalName)) {
        std::fprintf(stderr,
                     "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s terminal_upstream_node_missing=%s upstreamOutput=%s\n",
                     GetId().GetText(),
                     connection.upstreamNode.GetText(),
                     connection.upstreamOutputName.GetText());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s terminal_upstream_node_missing=%s upstreamOutput=%s",
                  GetId().GetText(),
                  connection.upstreamNode.GetText(),
                  connection.upstreamOutputName.GetText());
      }
      TF_RUNTIME_ERROR("Could not find terminal node '%s'", connection.upstreamNode.GetText());
      return reject_graph("terminal_node_missing");
    }

    ShaderNode *const node = nodeIt->second.node;

    const char *inputName = nullptr;
    const char *outputName = nullptr;
    std::string outputNameStorage;
    if (terminalName == HdMaterialTerminalTokens->surface ||
        terminalName == CyclesMaterialTokens->cyclesSurface)
    {
      inputName = "Surface";
      // Legacy mapped nodes retain their compatibility default. Catalog-native nodes are
      // resolved by exact socket type below rather than guessing a renderer socket name.
      if (nodeIt->second.strict_native) {
        outputName = nullptr;
      }
      else if (node->type->name == "add_closure" || node->type->name == "mix_closure") {
        outputName = "Closure";
      }
      else if (node->type->name == "emission") {
        outputName = "Emission";
      }
      else {
        outputName = "BSDF";
      }
    }
    else if (terminalName == HdMaterialTerminalTokens->displacement ||
             terminalName == CyclesMaterialTokens->cyclesDisplacement)
    {
      inputName = "Displacement";
      outputName = nodeIt->second.strict_native ? nullptr : "Displacement";
    }
    else if (terminalName == HdMaterialTerminalTokens->volume ||
             terminalName == CyclesMaterialTokens->cyclesVolume)
    {
      inputName = "Volume";
      outputName = nodeIt->second.strict_native ? nullptr : "Volume";
    }

    if (VolumeDiagnosticsEnabled()) {
      std::fprintf(stderr,
                   "HDCYCLES_VOLUME_DIAGNOSTICS material=%s terminal=%s upstreamNode=%s upstreamOutput=%s input=%s output=%s\n",
                   GetId().GetText(),
                   terminalName.GetText(),
                   connection.upstreamNode.GetText(),
                   connection.upstreamOutputName.GetText(),
                   inputName ? inputName : "<null>",
                   outputName ? outputName : "<null>");
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s terminal=%s upstreamNode=%s upstreamOutput=%s input=%s output=%s",
                GetId().GetText(),
                terminalName.GetText(),
                connection.upstreamNode.GetText(),
                connection.upstreamOutputName.GetText(),
                inputName ? inputName : "<null>",
                outputName ? outputName : "<null>");
    }
    if (DisplacementDiagnosticsEnabled() && IsDisplacementTerminal(terminalName)) {
      std::fprintf(stderr,
                   "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s terminal=%s upstreamNode=%s upstreamOutput=%s input=%s output=%s\n",
                   GetId().GetText(),
                   terminalName.GetText(),
                   connection.upstreamNode.GetText(),
                   connection.upstreamOutputName.GetText(),
                   inputName ? inputName : "<null>",
                   outputName ? outputName : "<null>");
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s terminal=%s upstreamNode=%s upstreamOutput=%s input=%s output=%s",
                GetId().GetText(),
                terminalName.GetText(),
                connection.upstreamNode.GetText(),
                connection.upstreamOutputName.GetText(),
                inputName ? inputName : "<null>",
                outputName ? outputName : "<null>");
    }

    if (!connection.upstreamOutputName.IsEmpty()) {
      outputNameStorage = connection.upstreamOutputName.GetString();
      if (nodeIt->second.strict_native &&
          !hdcycles_catalog::DecodeCyclesAuthoringName(outputNameStorage, &outputNameStorage))
      {
        return reject_graph("invalid_terminal_output_name");
      }
      outputName = outputNameStorage.c_str();
    }

    ShaderInput *const input = inputName ? graph->output()->input(inputName) : nullptr;
    if (!input) {
      if (VolumeDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_VOLUME_DIAGNOSTICS material=%s terminal_input_missing=%s requestedInput=%s\n",
                     GetId().GetText(),
                     terminalName.GetText(),
                     inputName ? inputName : "<null>");
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s terminal_input_missing=%s requestedInput=%s",
                  GetId().GetText(),
                  terminalName.GetText(),
                  inputName ? inputName : "<null>");
      }
      if (DisplacementDiagnosticsEnabled() && IsDisplacementTerminal(terminalName)) {
        std::fprintf(stderr,
                     "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s terminal_input_missing=%s requestedInput=%s\n",
                     GetId().GetText(),
                     terminalName.GetText(),
                     inputName ? inputName : "<null>");
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s terminal_input_missing=%s requestedInput=%s",
                  GetId().GetText(),
                  terminalName.GetText(),
                  inputName ? inputName : "<null>");
      }
      TF_RUNTIME_ERROR("Could not find terminal input '%s.%s'",
                       connection.upstreamNode.GetText(),
                       inputName ? inputName : "<null>");
      return reject_graph("terminal_input_missing");
    }

    if (!connection.upstreamOutputName.IsEmpty() && nodeIt->second.mapping) {
      outputNameStorage = nodeIt->second.mapping->parameterName(connection.upstreamOutputName, input, nullptr);
      outputName = outputNameStorage.c_str();
    }

    ShaderOutput *output = nullptr;
    if (nodeIt->second.strict_native) {
      if (!outputName) {
        for (ShaderOutput *candidate : node->outputs) {
          if (candidate->socket_type.type == input->socket_type.type) {
            if (output) {
              return reject_graph("ambiguous_terminal_output");
            }
            output = candidate;
          }
        }
        if (output) {
          outputNameStorage = output->socket_type.name.string();
          outputName = outputNameStorage.c_str();
        }
      }
      else {
        for (ShaderOutput *candidate : node->outputs) {
          if (candidate->socket_type.name.string() == outputName) {
            output = candidate;
            break;
          }
        }
      }
    }
    else {
      output = outputName ? node->output(outputName) : nullptr;
#ifdef WITH_OSL
      if (auto *oslNode = dynamic_cast<OSLNode *>(node);
          !output && oslNode != nullptr && !node->outputs.empty()) {
        for (ShaderOutput *candidate : node->outputs) {
          if (outputName && candidate->socket_type.name.string() == outputName) {
            output = candidate;
            break;
          }
        }
        // Custom file-backed OSL shaders expose BSDF/Ci while USD connects
        // outputs:surface or outputs:out. Fall back for single-output custom OSL
        // shaders, while still rejecting explicitly unknown outputs on built-in nodes.
        const bool customOsl = (!oslNode->filepath.empty() || !oslNode->bytecode_hash.empty()) &&
                               node->outputs.size() == 1;
        if (!output && (!outputName || !*outputName || customOsl)) {
          output = node->outputs[0];
        }
      }
#endif
    }
    if (!output) {
      if (VolumeDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_VOLUME_DIAGNOSTICS material=%s terminal_output_missing=%s requestedOutput=%s node=%s\n",
                     GetId().GetText(),
                     terminalName.GetText(),
                     outputName ? outputName : "<null>",
                     connection.upstreamNode.GetText());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS material=%s terminal_output_missing=%s requestedOutput=%s node=%s",
                  GetId().GetText(),
                  terminalName.GetText(),
                  outputName ? outputName : "<null>",
                  connection.upstreamNode.GetText());
      }
      if (DisplacementDiagnosticsEnabled() && IsDisplacementTerminal(terminalName)) {
        std::fprintf(stderr,
                     "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s terminal_output_missing=%s requestedOutput=%s node=%s\n",
                     GetId().GetText(),
                     terminalName.GetText(),
                     outputName ? outputName : "<null>",
                     connection.upstreamNode.GetText());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s terminal_output_missing=%s requestedOutput=%s node=%s",
                  GetId().GetText(),
                  terminalName.GetText(),
                  outputName ? outputName : "<null>",
                  connection.upstreamNode.GetText());
      }
      TF_RUNTIME_ERROR("Could not find terminal output '%s.%s'",
                       connection.upstreamNode.GetText(),
                       outputName ? outputName : "<null>");
      return reject_graph("terminal_output_missing");
    }

    if (nodeIt->second.strict_native && output->socket_type.type != input->socket_type.type) {
      return reject_graph("terminal_socket_type_mismatch");
    }

    graph->connect(output, input);
    if (IsDisplacementTerminal(terminalName)) {
      const auto upstreamNodeEntry = networkMap.nodes.find(connection.upstreamNode);
      if (upstreamNodeEntry != networkMap.nodes.end() &&
          IsControlledNativeDisplacementNodeType(upstreamNodeEntry->second.nodeTypeId) &&
          node->type->name == "displacement")
      {
        enable_true_displacement = true;
      }
    }
    if (VolumeDiagnosticsEnabled()) {
      std::fprintf(stderr,
                   "HDCYCLES_VOLUME_DIAGNOSTICS material=%s terminal_connected=%s input=%s output=%s shader_node=%s\n",
                   GetId().GetText(),
                   terminalName.GetText(),
                   inputName ? inputName : "<null>",
                   outputName ? outputName : "<null>",
                   node->type->name.c_str());
      std::fflush(stderr);
    }
    if (DisplacementDiagnosticsEnabled() && IsDisplacementTerminal(terminalName)) {
      std::fprintf(stderr,
                   "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s terminal_connected=%s input=%s output=%s\n",
                   GetId().GetText(),
                   terminalName.GetText(),
                   inputName ? inputName : "<null>",
                   outputName ? outputName : "<null>");
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s terminal_connected=%s input=%s output=%s",
                GetId().GetText(),
                terminalName.GetText(),
                 inputName ? inputName : "<null>",
                 outputName ? outputName : "<null>");
    }
    const auto upstreamNetworkNodeIt = networkMap.nodes.find(connection.upstreamNode);
    if (IsDisplacementTerminal(terminalName) &&
        upstreamNetworkNodeIt != networkMap.nodes.end() &&
        IsControlledNativeDisplacementNodeType(upstreamNetworkNodeIt->second.nodeTypeId))
    {
      const DisplacementMethod beforeMethod = _shader->get_displacement_method();
      enable_true_displacement = true;
      const DisplacementMethod afterMethod = _shader->get_displacement_method();
      if (DisplacementDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s shader_displacement_method_propagated terminal=%s upstreamNode=%s nodeTypeId=%s before=%s after=%s\n",
                     GetId().GetText(),
                     terminalName.GetText(),
                     connection.upstreamNode.GetText(),
                     upstreamNetworkNodeIt->second.nodeTypeId.GetText(),
                     DisplacementMethodName(beforeMethod),
                     DisplacementMethodName(afterMethod));
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS material=%s shader_displacement_method_propagated terminal=%s upstreamNode=%s nodeTypeId=%s before=%s after=%s",
                  GetId().GetText(),
                  terminalName.GetText(),
                  connection.upstreamNode.GetText(),
                  upstreamNetworkNodeIt->second.nodeTypeId.GetText(),
                  DisplacementMethodName(beforeMethod),
                  DisplacementMethodName(afterMethod));
      }
    }
  }

  AddHdCyclesIdentityOutputs(graph.get());

  _shader->set_displacement_method(enable_true_displacement ? DISPLACE_TRUE : DISPLACE_BUMP);
  if (!ApplyMaterialSettings(_shader, networkMap)) return reject_graph("invalid_native_material_setting");
  expand_parallax_occlusion(graph.get());
  if (!expand_outline(graph.get(), _scene)) {
    return reject_graph("outline_requires_raycast_supported_device");
  }
  _shader->set_graph(std::move(graph));
  return true;
}

void HdCyclesMaterial::Finalize(HdRenderParam *renderParam)
{
  static_cast<HdCyclesSession *>(renderParam)->sceneSyncErrors.Clear(GetId().GetString());
  if (!_shader) {
    return;
  }

  const SceneLock lock(renderParam);
  const bool keep_nodes = static_cast<const HdCyclesSession *>(renderParam)->keep_nodes;

  _nodes.clear();
  forget_dome_material_graph(_shader, lock.scene);

  if (!keep_nodes) {
    lock.scene->delete_node(_shader);
  }
  _shader = nullptr;
}

void HdCyclesMaterial::Initialize(HdRenderParam *renderParam)
{
  if (_shader) {
    return;
  }

  const SceneLock lock(renderParam);

  _shader = lock.scene->create_node<Shader>();
  _shader->name = GetId().GetString();
  _shader->set_graph(make_unique<ShaderGraph>());
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
