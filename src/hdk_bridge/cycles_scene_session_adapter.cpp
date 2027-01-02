/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/cycles_scene_session_adapter.h"

#include "houdini/direct_ipr_trace.h"
#include "houdini/material_graph_translator.h"
#include "houdini/render_output_validation.h"
#include "houdini/scene_viewer_frame_store.h"
#include "houdini/volume_snapshot_openvdb.h"

#include "device/device.h"
#include "integrator/denoiser.h"
#include "integrator/path_trace_tile.h"
#include "scene/background.h"
#include "scene/attribute.h"
#include "scene/camera.h"
#include "scene/film.h"
#include "scene/hair.h"
#include "scene/light.h"
#include "scene/mesh.h"
#include "scene/object.h"
#include "scene/pass.h"
#include "scene/pointcloud.h"
#include "scene/image.h"
#include "scene/image_vdb.h"
#include "scene/integrator.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "scene/volume.h"
#include "session/buffers.h"
#include "session/output_driver.h"
#include "session/session.h"
#include "util/array.h"
#include "util/image.h"
#include "util/log.h"
#include "util/murmurhash.h"
#include "util/path.h"
#include "util/set.h"
#include "util/transform.h"
#include "util/thread.h"
#include "util/types.h"
#include "util/unique_ptr.h"

#include <OpenImageIO/imagebuf.h>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <functional>
#include <iomanip>
#include <map>
#include <mutex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <thread>
#include <type_traits>
#include <unordered_map>
#include <unordered_set>
#include <utility>

namespace ccl::houdini {
namespace {

struct AovSpec {
  /* Owned rather than pointed at. The Cryptomatte entries are generated from the layer grammar
   * instead of typed out, so their names need storage with the table's own lifetime. */
  std::string name;
  PassType type;
  int channels;
  std::array<std::string, 4> channel_names;
};

struct CryptomatteGroup {
  /* The grammar's type word, not a whole token: the tokens are built from it and a layer. */
  const char *type_token;
  const char *layer_name;
  CryptomatteType type;
};

const std::array<CryptomatteGroup, 3> &cryptomatte_groups()
{
  static const std::array<CryptomatteGroup, 3> groups = {{
      {"object", "CryptoObject", CRYPT_OBJECT},
      {"material", "CryptoMaterial", CRYPT_MATERIAL},
      {"asset", "CryptoAsset", CRYPT_ASSET},
  }};
  return groups;
}

const std::vector<AovSpec> &aov_specs()
{
  static const std::vector<AovSpec> specs = [] {
    struct LiteralAovSpec {
      const char *name;
      PassType type;
      int channels;
      std::array<const char *, 4> channel_names;
    };
    static const std::array<LiteralAovSpec, 23> literals = {{
      {"combined", PASS_COMBINED, 4, {"Combined.R", "Combined.G", "Combined.B", "Combined.A"}},
      {"depth", PASS_DEPTH, 1, {"Depth.Z", nullptr, nullptr, nullptr}},
      {"normal", PASS_NORMAL, 3, {"Normal.X", "Normal.Y", "Normal.Z", nullptr}},
      {"position", PASS_POSITION, 3, {"Position.X", "Position.Y", "Position.Z", nullptr}},
      {"object_id", PASS_OBJECT_ID, 1, {"ObjectID.ID", nullptr, nullptr, nullptr}},
      {"uv", PASS_UV, 3, {"UV.U", "UV.V", "UV.W", nullptr}},
      {"motion", PASS_MOTION, 4, {"Motion.X", "Motion.Y", "Motion.Z", "Motion.W"}},
      {"mist", PASS_MIST, 1, {"Mist.Z", nullptr, nullptr, nullptr}},
      {"diffuse_color",
       PASS_DIFFUSE_COLOR,
       3,
       {"DiffuseColor.R", "DiffuseColor.G", "DiffuseColor.B", nullptr}},
      {"diffuse_direct",
       PASS_DIFFUSE_DIRECT,
       3,
       {"DiffuseDirect.R", "DiffuseDirect.G", "DiffuseDirect.B", nullptr}},
      {"diffuse_indirect",
       PASS_DIFFUSE_INDIRECT,
       3,
       {"DiffuseIndirect.R", "DiffuseIndirect.G", "DiffuseIndirect.B", nullptr}},
      {"glossy_direct",
       PASS_GLOSSY_DIRECT,
       3,
       {"GlossyDirect.R", "GlossyDirect.G", "GlossyDirect.B", nullptr}},
      {"glossy_indirect",
       PASS_GLOSSY_INDIRECT,
       3,
       {"GlossyIndirect.R", "GlossyIndirect.G", "GlossyIndirect.B", nullptr}},
      {"transmission_direct",
       PASS_TRANSMISSION_DIRECT,
       3,
       {"TransmissionDirect.R", "TransmissionDirect.G", "TransmissionDirect.B", nullptr}},
      {"transmission_indirect",
       PASS_TRANSMISSION_INDIRECT,
       3,
       {"TransmissionIndirect.R", "TransmissionIndirect.G", "TransmissionIndirect.B", nullptr}},
      {"emission", PASS_EMISSION, 3, {"Emission.R", "Emission.G", "Emission.B", nullptr}},
      {"background",
       PASS_BACKGROUND,
       3,
       {"Background.R", "Background.G", "Background.B", nullptr}},
      {"volume_direct",
       PASS_VOLUME_DIRECT,
       3,
       {"VolumeDirect.R", "VolumeDirect.G", "VolumeDirect.B", nullptr}},
      {"volume_indirect",
       PASS_VOLUME_INDIRECT,
       3,
       {"VolumeIndirect.R", "VolumeIndirect.G", "VolumeIndirect.B", nullptr}},
      {"denoising_normal",
       PASS_DENOISING_NORMAL,
       3,
       {"DenoisingNormal.X", "DenoisingNormal.Y", "DenoisingNormal.Z", nullptr}},
      {"denoising_albedo",
       PASS_DENOISING_ALBEDO,
       3,
       {"DenoisingAlbedo.R", "DenoisingAlbedo.G", "DenoisingAlbedo.B", nullptr}},
      {"denoising_depth",
       PASS_DENOISING_DEPTH,
       1,
       {"DenoisingDepth.Z", nullptr, nullptr, nullptr}},
      {"sample_count", PASS_SAMPLE_COUNT, 1, {"SampleCount.N", nullptr, nullptr, nullptr}},
    }};
    std::vector<AovSpec> built;
    built.reserve(literals.size() +
                  cryptomatte_groups().size() * static_cast<size_t>(kMaxCryptomatteDepth));
    for (const LiteralAovSpec &literal : literals) {
      AovSpec spec;
      spec.name = literal.name;
      spec.type = literal.type;
      spec.channels = literal.channels;
      for (size_t channel = 0; channel < spec.channel_names.size(); ++channel) {
        spec.channel_names[channel] = literal.channel_names[channel] ?
                                          literal.channel_names[channel] :
                                          "";
      }
      built.push_back(std::move(spec));
    }
    /* Every layer the grammar allows, whether or not any render asks for it. This table only
     * answers lookups; which tokens are legal to ask for is the snapshot's validation to
     * decide, and it derives the depth from the same grammar. */
    for (const CryptomatteGroup &group : cryptomatte_groups()) {
      for (int layer = 0; layer < kMaxCryptomatteDepth; ++layer) {
        const std::string exr_layer = std::string(group.layer_name) +
                                      static_cast<char>('0' + layer / 10) +
                                      static_cast<char>('0' + layer % 10);
        built.push_back(AovSpec{cryptomatte_aov_token(group.type_token, layer),
                                PASS_CRYPTOMATTE,
                                4,
                                {{exr_layer + ".R",
                                  exr_layer + ".G",
                                  exr_layer + ".B",
                                  exr_layer + ".A"}}});
      }
    }
    return built;
  }();
  return specs;
}

const AovSpec &aov_spec(const std::string &name)
{
  const std::vector<AovSpec> &specs = aov_specs();
  const auto found = std::find_if(
      specs.begin(), specs.end(), [&name](const AovSpec &spec) { return name == spec.name; });
  if (found == specs.end()) {
    throw std::invalid_argument("Direct Cycles render AOV is unsupported: " + name);
  }
  return *found;
}

const CryptomatteGroup *cryptomatte_group(const std::string &aov)
{
  CryptomatteAovLayer parsed;
  if (!parse_cryptomatte_aov(aov, &parsed)) {
    return nullptr;
  }
  const auto &groups = cryptomatte_groups();
  const auto found = std::find_if(groups.begin(), groups.end(), [&parsed](const auto &group) {
    return parsed.type == group.type_token;
  });
  return found == groups.end() ? nullptr : &*found;
}

bool has_aov(const std::vector<std::string> &aovs, const std::string &name)
{
  return std::find(aovs.begin(), aovs.end(), name) != aovs.end();
}

struct CryptomattePair {
  float id;
  float coverage;
};

/* Ranks are ordered across the whole pixel rather than inside one layer: rank 0 is the largest
 * coverage anywhere in it. The kernel writes ids in hit order, so this sort is what makes layer
 * 00 the two strongest ids, layer 01 the next two, and so on. `values` holds `depth * 4` floats,
 * the type's layers laid end to end. */
void sort_cryptomatte_pixel_impl(float *values, const int depth)
{
  const size_t ranks = static_cast<size_t>(depth) * 2;
  std::array<CryptomattePair, static_cast<size_t>(kMaxCryptomatteDepth) * 2> pairs = {};
  for (size_t rank = 0; rank < ranks; ++rank) {
    pairs[rank] = {values[rank * 2], values[rank * 2 + 1]};
  }
  std::stable_sort(pairs.begin(),
                   pairs.begin() + static_cast<std::ptrdiff_t>(ranks),
                   [](const auto &left, const auto &right) {
                     return left.coverage > right.coverage;
                   });
  for (size_t rank = 0; rank < ranks; ++rank) {
    values[rank * 2] = pairs[rank].id;
    values[rank * 2 + 1] = pairs[rank].coverage;
  }
}

std::array<float, 8> sort_cryptomatte_depth_two_pixel_impl(std::array<float, 8> values)
{
  sort_cryptomatte_pixel_impl(values.data(), 2);
  return values;
}

bool get_render_pass_pixels(const OutputDriver::Tile &tile,
                            const std::string &aov,
                            const int channels,
                            const bool prefer_denoised,
                            const int cryptomatte_depth,
                            float *pixels)
{
  if (prefer_denoised && aov == "combined") {
    if (const auto *path_trace_tile = dynamic_cast<const PathTraceTile *>(&tile)) {
      if (path_trace_tile->get_pass_pixels(
              PASS_COMBINED, PassMode::DENOISED, channels, pixels))
      {
        return true;
      }
    }
  }
  const CryptomatteGroup *group = cryptomatte_group(aov);
  if (!group || channels != 4) {
    if (const auto *path_trace_tile = dynamic_cast<const PathTraceTile *>(&tile)) {
      const AovSpec &description = aov_spec(aov);
      if (path_trace_tile->get_pass_pixels(
              description.type, PassMode::NOISY, channels, pixels))
      {
        return true;
      }
    }
    return tile.get_pass_pixels(aov, channels, pixels);
  }

  /* Every layer of this type has to be read before any one of them can be answered: the ranks
   * are ordered across the whole set, so which two ids belong in the requested layer depends on
   * the ids in all the others. */
  CryptomatteAovLayer requested;
  parse_cryptomatte_aov(aov, &requested);
  if (cryptomatte_depth > kMaxCryptomatteDepth || requested.layer >= cryptomatte_depth) {
    return false;
  }
  const size_t pixel_count = static_cast<size_t>(tile.size.x) * static_cast<size_t>(tile.size.y);
  std::vector<vector<float>> layers(static_cast<size_t>(cryptomatte_depth));
  for (int layer = 0; layer < cryptomatte_depth; ++layer) {
    layers[layer].resize(pixel_count * 4);
    if (!tile.get_pass_pixels(
            cryptomatte_aov_token(group->type_token, layer), 4, layers[layer].data()))
    {
      return false;
    }
  }
  std::array<float, static_cast<size_t>(kMaxCryptomatteDepth) * 4> ranks = {};
  for (size_t pixel = 0; pixel < pixel_count; ++pixel) {
    const size_t offset = pixel * 4;
    for (int layer = 0; layer < cryptomatte_depth; ++layer) {
      std::copy_n(layers[layer].begin() + static_cast<std::ptrdiff_t>(offset),
                  4,
                  ranks.begin() + static_cast<std::ptrdiff_t>(layer) * 4);
    }
    sort_cryptomatte_pixel_impl(ranks.data(), cryptomatte_depth);
    /* Layer N carries ranks 2N and 2N+1, which is four floats in. The depth-two code stepped
     * two floats per layer instead, so layer 01 answered with ranks 1 and 2: rank 1 appeared in
     * both layers and rank 3 in neither, double-counting one id's coverage in any consumer that
     * sums the ranks. */
    std::copy_n(ranks.begin() + static_cast<std::ptrdiff_t>(requested.layer) * 4,
                4,
                pixels + offset);
  }
  return true;
}

std::string json_escape(const std::string &value)
{
  std::ostringstream escaped;
  for (const unsigned char character : value) {
    switch (character) {
      case '\"': escaped << "\\\""; break;
      case '\\': escaped << "\\\\"; break;
      case '\b': escaped << "\\b"; break;
      case '\f': escaped << "\\f"; break;
      case '\n': escaped << "\\n"; break;
      case '\r': escaped << "\\r"; break;
      case '\t': escaped << "\\t"; break;
      default:
        if (character < 0x20) {
          escaped << "\\u" << std::hex << std::setw(4) << std::setfill('0')
                  << static_cast<int>(character) << std::dec;
        }
        else {
          escaped << static_cast<char>(character);
        }
    }
  }
  return escaped.str();
}

std::string cryptomatte_manifest(const std::set<std::string> &names)
{
  std::ostringstream manifest;
  manifest << '{';
  bool first = true;
  for (const std::string &name : names) {
    if (!first) {
      manifest << ',';
    }
    first = false;
    const uint32_t hash = util_murmur_hash3(name.data(), static_cast<int>(name.size()), 0);
    manifest << '\"' << json_escape(name) << "\":\"" << std::hex << std::setw(8)
             << std::setfill('0') << hash << std::dec << '\"';
  }
  manifest << '}';
  return manifest.str();
}

uint32_t rotate_left(const uint32_t value, const unsigned int count)
{
  return (value << count) | (value >> (32u - count));
}

std::string sha1_hex(const std::string &value)
{
  std::vector<uint8_t> message(value.begin(), value.end());
  const uint64_t bit_length = static_cast<uint64_t>(message.size()) * 8u;
  message.push_back(0x80u);
  while ((message.size() % 64u) != 56u) {
    message.push_back(0u);
  }
  for (int shift = 56; shift >= 0; shift -= 8) {
    message.push_back(static_cast<uint8_t>((bit_length >> shift) & 0xffu));
  }

  uint32_t h0 = 0x67452301u;
  uint32_t h1 = 0xefcdab89u;
  uint32_t h2 = 0x98badcfeu;
  uint32_t h3 = 0x10325476u;
  uint32_t h4 = 0xc3d2e1f0u;
  for (size_t chunk = 0; chunk < message.size(); chunk += 64u) {
    std::array<uint32_t, 80> words{};
    for (size_t index = 0; index < 16; ++index) {
      const size_t offset = chunk + index * 4u;
      words[index] = (static_cast<uint32_t>(message[offset]) << 24u) |
                     (static_cast<uint32_t>(message[offset + 1]) << 16u) |
                     (static_cast<uint32_t>(message[offset + 2]) << 8u) |
                     static_cast<uint32_t>(message[offset + 3]);
    }
    for (size_t index = 16; index < words.size(); ++index) {
      words[index] = rotate_left(
          words[index - 3] ^ words[index - 8] ^ words[index - 14] ^ words[index - 16], 1u);
    }

    uint32_t a = h0;
    uint32_t b = h1;
    uint32_t c = h2;
    uint32_t d = h3;
    uint32_t e = h4;
    for (size_t index = 0; index < words.size(); ++index) {
      uint32_t function = 0;
      uint32_t constant = 0;
      if (index < 20) {
        function = (b & c) | ((~b) & d);
        constant = 0x5a827999u;
      }
      else if (index < 40) {
        function = b ^ c ^ d;
        constant = 0x6ed9eba1u;
      }
      else if (index < 60) {
        function = (b & c) | (b & d) | (c & d);
        constant = 0x8f1bbcdcu;
      }
      else {
        function = b ^ c ^ d;
        constant = 0xca62c1d6u;
      }
      const uint32_t temporary =
          rotate_left(a, 5u) + function + e + constant + words[index];
      e = d;
      d = c;
      c = rotate_left(b, 30u);
      b = a;
      a = temporary;
    }
    h0 += a;
    h1 += b;
    h2 += c;
    h3 += d;
    h4 += e;
  }

  std::ostringstream digest;
  digest << std::hex << std::setfill('0') << std::setw(8) << h0 << std::setw(8) << h1
         << std::setw(8) << h2 << std::setw(8) << h3 << std::setw(8) << h4;
  return digest.str();
}

std::map<std::string, std::string> build_cryptomatte_exr_metadata(
    Scene *scene, const std::vector<std::string> &aovs)
{
  std::map<std::string, std::string> metadata;
  for (const CryptomatteGroup &group : cryptomatte_groups()) {
    if (!has_aov(aovs, cryptomatte_aov_token(group.type_token, 0))) {
      continue;
    }
    std::set<std::string> names;
    if (group.type == CRYPT_OBJECT) {
      for (const Object *object : scene->objects) {
        if (!object->name.empty()) {
          names.insert(object->name.string());
        }
      }
    }
    else if (group.type == CRYPT_ASSET) {
      for (const Object *object : scene->objects) {
        if (!object->get_asset_name().empty()) {
          names.insert(object->get_asset_name().string());
        }
      }
    }
    else {
      for (const Shader *shader : scene->shaders) {
        if (!shader->name.empty()) {
          names.insert(shader->name.string());
        }
      }
    }
    const std::string layer(group.layer_name);
    const std::string identifier = sha1_hex(layer).substr(0, 7);
    const std::string prefix = "cryptomatte/" + identifier + "/";
    metadata[prefix + "name"] = layer;
    metadata[prefix + "hash"] = "MurmurHash3_32";
    metadata[prefix + "conversion"] = "uint32_to_float32";
    metadata[prefix + "manifest"] = cryptomatte_manifest(names);
  }
  return metadata;
}

void ensure_cycles_runtime_initialized()
{
  static std::once_flag initialized;
  std::call_once(initialized, [] {
    log_init(nullptr);
    const char *runtime_root = std::getenv("CYCLES_HOUDINI_ROOT");
    const char *user_path = std::getenv("CYCLES_HOUDINI_USER_PATH");
#ifdef _WIN32
    std::string default_user_path;
    if (!user_path || user_path[0] == '\0') {
      if (const char *local_app_data = std::getenv("LOCALAPPDATA")) {
        if (local_app_data[0] != '\0') {
          default_user_path = path_join(local_app_data, path_join("Cycles", "Houdini"));
          user_path = default_user_path.c_str();
        }
      }
    }
    if (!user_path || user_path[0] == '\0') {
      throw std::runtime_error(
          "Direct Cycles requires an absolute writable user path. Set "
          "CYCLES_HOUDINI_USER_PATH or restore the Windows LOCALAPPDATA environment variable.");
    }
    if (path_is_relative(user_path)) {
      throw std::runtime_error("Direct Cycles user path must be absolute: " +
                               std::string(user_path));
    }
    if (runtime_root && runtime_root[0] != '\0' && path_is_relative(runtime_root)) {
      throw std::runtime_error("Direct Cycles runtime root must be absolute: " +
                               std::string(runtime_root));
    }
#endif
    path_init(runtime_root ? runtime_root : "", user_path ? user_path : "");
#ifdef _WIN32
    const std::string cache_probe = path_cache_get(path_join(
        "kernels",
        ".cycles-houdini-write-test-" +
            std::to_string(std::hash<std::thread::id>{}(std::this_thread::get_id()))));
    if (!path_write_text(cache_probe, "Direct Cycles cache validation\n")) {
      throw std::runtime_error("Direct Cycles cannot write to its kernel cache directory: " +
                               path_cache_get());
    }
    if (!path_remove(cache_probe)) {
      throw std::runtime_error("Direct Cycles cannot remove its kernel cache validation file: " +
                               cache_probe);
    }
#endif
  });
}

DeviceType cycles_device_type(const DirectDeviceType type)
{
  switch (type) {
    case DirectDeviceType::CUDA:
      return DEVICE_CUDA;
    case DirectDeviceType::OPTIX: return DEVICE_OPTIX;
    case DirectDeviceType::HIP:
    case DirectDeviceType::HIPRT: return DEVICE_HIP;
    case DirectDeviceType::METAL: return DEVICE_METAL;
    case DirectDeviceType::ONEAPI: return DEVICE_ONEAPI;
    case DirectDeviceType::CPU: return DEVICE_CPU;
  }
  throw std::invalid_argument("Unsupported direct Cycles device type");
}

DirectDeviceType direct_device_type(const DeviceInfo &info)
{
  switch (info.type) {
    case DEVICE_CUDA: return DirectDeviceType::CUDA;
    case DEVICE_OPTIX: return DirectDeviceType::OPTIX;
    case DEVICE_HIP: return info.use_hardware_raytracing ? DirectDeviceType::HIPRT : DirectDeviceType::HIP;
    case DEVICE_METAL: return DirectDeviceType::METAL;
    case DEVICE_ONEAPI: return DirectDeviceType::ONEAPI;
    case DEVICE_CPU: return DirectDeviceType::CPU;
    default: throw std::runtime_error("Direct Cycles Session reported an unsupported device");
  }
}

AvailableDevice available_device(const DeviceInfo &info)
{
  return {direct_device_type(info), info.id, info.description};
}

DeviceInfo find_exact_device(const AvailableDevice &requested)
{
  const DeviceType type = cycles_device_type(requested.type);
  const vector<DeviceInfo> devices = Device::available_devices(DEVICE_MASK(type));
  for (DeviceInfo device : devices) {
    if (device.type == type && device.id == requested.id && device.meets_driver_requirement) {
      if (requested.type == DirectDeviceType::HIPRT && !device.use_hardware_raytracing) continue;
      if (requested.type == DirectDeviceType::HIP) device.use_hardware_raytracing = false;
      return device;
    }
  }
  throw std::invalid_argument(std::string("Requested direct Cycles ") +
                              direct_device_type_name(requested.type) + " device '" +
                              requested.id + "' is unavailable at Session creation");
}

Transform cycles_transform(const TransformSnapshot &snapshot)
{
  const std::array<float, 12> m = cycles_affine_transform(snapshot);
  return make_transform(
      m[0], m[1], m[2], m[3], m[4], m[5], m[6], m[7], m[8], m[9], m[10], m[11]);
}

Transform cycles_camera_transform(const TransformSnapshot &snapshot)
{
  const std::array<float, 12> m = cycles_camera_affine_transform(snapshot);
  return make_transform(
      m[0], m[1], m[2], m[3], m[4], m[5], m[6], m[7], m[8], m[9], m[10], m[11]);
}

float3 cycles_float3(const Float3 &value)
{
  return make_float3(value.x, value.y, value.z);
}

bool has_exr_extension(const std::string &path)
{
  if (path.size() < 4) {
    return false;
  }
  std::string extension = path.substr(path.size() - 4);
  std::transform(extension.begin(), extension.end(), extension.begin(), [](const unsigned char c) {
    return static_cast<char>(std::tolower(c));
  });
  return extension == ".exr";
}

/* The part of an AOV's qualified channel name that names the layer: "Combined.R" -> "Combined".
 * Every entry in the AOV table is qualified this way, so the split is total. */
std::string aov_layer_name(const AovSpec &description)
{
  const std::string qualified(description.channel_names[0]);
  const size_t separator = qualified.find('.');
  return separator == std::string::npos ? qualified : qualified.substr(0, separator);
}

/* The channel's own name inside its layer: "Combined.R" -> "R". A multi-part EXR names the
 * layer once, on the part, so repeating it on every channel would produce "Combined.Combined.R"
 * in readers that qualify by part. A single flat part has no part name to carry the layer, so
 * that path keeps the qualified form. */
std::string aov_bare_channel_name(const AovSpec &description, const int channel)
{
  const std::string qualified(description.channel_names[channel]);
  const size_t separator = qualified.find('.');
  return separator == std::string::npos ? qualified : qualified.substr(separator + 1);
}

/* One AOV's resolved EXR settings: what the snapshot asked for, with the render-wide values
 * filled in for everything it left alone. */
struct ResolvedAovOutput {
  std::string aov;
  const AovSpec *description = nullptr;
  TypeDesc format = TypeDesc::FLOAT;
  std::string compression;
  bool separate_file = false;
  std::string separate_path;
};

std::vector<ResolvedAovOutput> resolve_aov_outputs(const std::vector<std::string> &aovs,
                                                   const std::vector<AovOutputSnapshot> &overrides,
                                                   const std::string &compression)
{
  std::vector<ResolvedAovOutput> resolved;
  resolved.reserve(aovs.size());
  for (const std::string &aov : aovs) {
    ResolvedAovOutput entry;
    entry.aov = aov;
    entry.description = &aov_spec(aov);
    entry.compression = compression;
    const auto found = std::find_if(overrides.begin(),
                                    overrides.end(),
                                    [&aov](const AovOutputSnapshot &candidate) {
                                      return candidate.aov == aov;
                                    });
    if (found != overrides.end()) {
      /* Depth is the one pass half precision cannot hold. A ray that hits nothing writes the
       * 1e10 no-hit distance, which is past half's 65504 ceiling and reads back as +inf, and
       * half's 11-bit mantissa would step a distance of a few hundred units by a whole unit
       * anyway. So a half request on Depth is kept at float rather than written broken; the
       * codec and the separate layer are still honoured. */
      if (found->bit_depth == "half" && aov != "depth") {
        entry.format = TypeDesc::HALF;
      }
      if (!found->compression.empty()) {
        entry.compression = found->compression;
      }
      entry.separate_file = found->separate_file;
      entry.separate_path = found->output_path;
    }
    resolved.push_back(std::move(entry));
  }
  return resolved;
}

class MultiLayerExrOutputDriver final : public OutputDriver {
 public:
  using ErrorFunction = std::function<void(const string &)>;

  MultiLayerExrOutputDriver(string filepath,
                            std::vector<std::string> aovs,
                            std::vector<AovOutputSnapshot> aov_outputs,
                            string compression,
                            const bool use_denoise,
                            std::map<std::string, std::string> metadata,
                            ErrorFunction error)
      : filepath_(std::move(filepath)),
        outputs_(resolve_aov_outputs(aovs, aov_outputs, compression)),
        cryptomatte_depth_(cryptomatte_aov_depth(aovs)),
        /* A flat single part can carry only one compression codec and one set of qualified
         * channel names, which is exactly the file this driver has always written. Promote to
         * multi-part only when an AOV actually asked for settings of its own, so a render that
         * asked for nothing keeps its existing layout. */
        multi_part_(!aov_outputs.empty()),
        use_denoise_(use_denoise),
        metadata_(std::move(metadata)),
        error_(std::move(error))
  {
  }

  ~MultiLayerExrOutputDriver() override
  {
    remove_full_buffer();
  }

  void begin_render()
  {
    wrote_successfully_ = false;
    written_paths_.clear();
    remove_full_buffer();
  }

  void set_full_buffer_path(const string_view path)
  {
    full_buffer_path_ = path;
  }

  void finish_render(Session &session, const bool cancelled)
  {
    if (!full_buffer_path_.empty()) {
      if (!cancelled && !session.progress.get_cancel() && !session.progress.get_error()) {
        /* Cycles assembles its render tiles on disk. Once its render thread is idle, read
         * the full buffer through Cycles so denoising and pass conversion happen intact. */
        session.device_free();
        session.process_full_buffer_from_disk(full_buffer_path_);
      }
      remove_full_buffer();
    }
  }

  void write_render_tile(const Tile &tile) override
  {
    if (!(tile.size == tile.full_size)) {
      return;
    }

    const int width = tile.size.x;
    const int height = tile.size.y;
    const size_t pixel_count = static_cast<size_t>(width) * static_cast<size_t>(height);

    /* Read and validate every pass once. The main file and any separate layers are then written
     * from the same pixels, so a separate layer can never disagree with its copy in the main
     * file. */
    std::vector<vector<float>> pass_pixels(outputs_.size());
    for (size_t index = 0; index < outputs_.size(); ++index) {
      const ResolvedAovOutput &entry = outputs_[index];
      pass_pixels[index].resize(pixel_count * static_cast<size_t>(entry.description->channels));
      if (!get_render_pass_pixels(tile,
                                  entry.aov,
                                  entry.description->channels,
                                  use_denoise_,
                                  cryptomatte_depth_,
                                  pass_pixels[index].data()))
      {
        fail("Cycles did not provide the '" + entry.aov + "' pass for EXR output");
        return;
      }
      try {
        if (cryptomatte_group(entry.aov)) {
          validate_cryptomatte_render_pixels(pass_pixels[index].data(), pixel_count);
        }
        else {
          validate_finite_render_pixels(pass_pixels[index].data(), pass_pixels[index].size());
        }
      }
      catch (const std::exception &error) {
        fail(error.what());
        return;
      }
    }

    try {
      RenderOutputTransaction transaction;
      const std::string staged_main = transaction.stage(filepath_);
      if (!(multi_part_ ? write_multi_part(staged_main, width, height, pass_pixels) :
                          write_flat(staged_main, width, height, pass_pixels)))
      {
        return;
      }

      for (size_t index = 0; index < outputs_.size(); ++index) {
        const ResolvedAovOutput &entry = outputs_[index];
        if (!entry.separate_file) {
          continue;
        }
        const std::string staged_layer = transaction.stage(entry.separate_path);
        if (!write_separate_layer(entry, staged_layer, width, height, pass_pixels[index])) {
          return;
        }
      }
      transaction.commit();
    }
    catch (const std::exception &error) {
      fail(error.what());
      return;
    }
    /* Only a complete published frame counts as freshly written. */
    written_paths_.push_back(filepath_);
    for (const ResolvedAovOutput &entry : outputs_) {
      if (entry.separate_file) {
        written_paths_.push_back(entry.separate_path);
      }
    }
    wrote_successfully_ = true;
  }

  bool wrote_successfully() const
  {
    return wrote_successfully_;
  }

  /* Every file this driver wrote, main file first. The caller validates each one on disk. */
  const std::vector<std::string> &written_paths() const
  {
    return written_paths_;
  }

 private:
  void remove_full_buffer()
  {
    if (!full_buffer_path_.empty()) {
      path_remove(full_buffer_path_);
      full_buffer_path_.clear();
    }
  }

  ImageSpec part_spec(const ResolvedAovOutput &entry, const int width, const int height) const
  {
    const AovSpec &description = *entry.description;
    ImageSpec spec(width, height, description.channels, entry.format);
    spec.attribute("compression", entry.compression);
    spec.attribute("oiio:subimagename", aov_layer_name(description));
    apply_metadata(spec);
    spec.channelnames.clear();
    for (int channel = 0; channel < description.channels; ++channel) {
      spec.channelnames.emplace_back(aov_bare_channel_name(description, channel));
    }
    return spec;
  }

  void apply_metadata(ImageSpec &spec) const
  {
    /* Cryptomatte manifests identify themselves by a hash of the layer name, so repeating them
     * on every part costs a few bytes and guarantees a reader finds them wherever it looks. */
    for (const auto &[name, value] : metadata_) {
      spec.attribute(name, value);
    }
  }

  /* Writes the render buffer into the currently open subimage of `output`, bottom row first:
   * Cycles hands back a bottom-up image and EXR stores top-down, so the buffer is walked from
   * its last row with a negative row stride rather than copied into a flipped temporary.
   *
   * `spec` is the *file* spec, which may ask for half floats. The pixels in memory are always
   * 32-bit, so the wrapper describes them as float and the conversion is left to the write. */
  bool write_buffer(ImageOutput *output,
                    const ImageSpec &spec,
                    const float *pixels,
                    const int width,
                    const int height,
                    const int channels,
                    const std::string &path) const
  {
    ImageSpec buffer_spec(spec);
    buffer_spec.format = TypeDesc::FLOAT;
    const OIIO::stride_t row_stride = -static_cast<OIIO::stride_t>(width) *
                                      static_cast<OIIO::stride_t>(channels) *
                                      static_cast<OIIO::stride_t>(sizeof(float));
    OIIO::ImageBuf image(buffer_spec,
                         const_cast<float *>(pixels) +
                             static_cast<size_t>(height - 1) * static_cast<size_t>(width) *
                                 static_cast<size_t>(channels),
                         AutoStride,
                         row_stride,
                         AutoStride);
    image.set_write_format(spec.format);
    if (!image.write(output)) {
      fail("OpenImageIO failed to write EXR output '" + path + "': " + image.geterror());
      return false;
    }
    return true;
  }

  bool write_flat(const std::string &path,
                  const int width,
                  const int height,
                  const std::vector<vector<float>> &pass_pixels) const
  {
    int total_channels = 0;
    for (const ResolvedAovOutput &entry : outputs_) {
      total_channels += entry.description->channels;
    }
    ImageSpec spec(width, height, total_channels, TypeDesc::FLOAT);
    spec.attribute("compression", outputs_.empty() ? std::string("zip") : outputs_[0].compression);
    apply_metadata(spec);
    spec.channelnames.clear();
    for (const ResolvedAovOutput &entry : outputs_) {
      for (int channel = 0; channel < entry.description->channels; ++channel) {
        spec.channelnames.emplace_back(entry.description->channel_names[channel]);
      }
    }

    vector<float> pixels(pixel_buffer_size(width, height, total_channels));
    const size_t pixel_count = static_cast<size_t>(width) * static_cast<size_t>(height);
    int channel_offset = 0;
    for (size_t index = 0; index < outputs_.size(); ++index) {
      const int channels = outputs_[index].description->channels;
      for (size_t pixel = 0; pixel < pixel_count; ++pixel) {
        for (int channel = 0; channel < channels; ++channel) {
          pixels[pixel * static_cast<size_t>(total_channels) + channel_offset + channel] =
              pass_pixels[index][pixel * static_cast<size_t>(channels) + channel];
        }
      }
      channel_offset += channels;
    }

    unique_ptr<ImageOutput> output(ImageOutput::create(path));
    if (!output) {
      fail("OpenImageIO could not create EXR output '" + path + "'");
      return false;
    }
    if (!output->open(path, spec)) {
      fail("OpenImageIO could not open EXR output '" + path + "': " + output->geterror());
      return false;
    }
    const bool wrote = write_buffer(
        output.get(), spec, pixels.data(), width, height, total_channels, path);
    return close_output(output.get(), path) && wrote;
  }

  bool write_multi_part(const std::string &path,
                        const int width,
                        const int height,
                        const std::vector<vector<float>> &pass_pixels) const
  {
    std::vector<ImageSpec> specs;
    specs.reserve(outputs_.size());
    for (const ResolvedAovOutput &entry : outputs_) {
      specs.push_back(part_spec(entry, width, height));
    }

    unique_ptr<ImageOutput> output(ImageOutput::create(path));
    if (!output) {
      fail("OpenImageIO could not create EXR output '" + path + "'");
      return false;
    }
    if (!output->supports("multiimage")) {
      fail("OpenImageIO cannot write a multi-part EXR for '" + path +
           "', which per-AOV bit depth and compression require");
      return false;
    }
    if (!output->open(path, static_cast<int>(specs.size()), specs.data())) {
      fail("OpenImageIO could not open multi-part EXR output '" + path +
           "': " + output->geterror());
      return false;
    }
    for (size_t index = 0; index < outputs_.size(); ++index) {
      if (index > 0 &&
          !output->open(path, specs[index], ImageOutput::AppendSubimage))
      {
        fail("OpenImageIO could not append the '" + outputs_[index].aov + "' part to '" +
             path + "': " + output->geterror());
        output->close();
        return false;
      }
      if (!write_buffer(output.get(),
                        specs[index],
                        pass_pixels[index].data(),
                        width,
                        height,
                        outputs_[index].description->channels,
                        path))
      {
        output->close();
        return false;
      }
    }
    return close_output(output.get(), path);
  }

  bool write_separate_layer(const ResolvedAovOutput &entry,
                            const std::string &path,
                            const int width,
                            const int height,
                            const vector<float> &pixels) const
  {
    const AovSpec &description = *entry.description;
    /* A separate layer is a single flat part, so its channels keep the qualified names: there is
     * no part name to carry the layer, exactly as in the flat main file. */
    ImageSpec spec(width, height, description.channels, entry.format);
    spec.attribute("compression", entry.compression);
    apply_metadata(spec);
    spec.channelnames.clear();
    for (int channel = 0; channel < description.channels; ++channel) {
      spec.channelnames.emplace_back(description.channel_names[channel]);
    }

    unique_ptr<ImageOutput> output(ImageOutput::create(path));
    if (!output) {
      fail("OpenImageIO could not create the '" + entry.aov + "' layer output '" +
           path + "'");
      return false;
    }
    if (!output->open(path, spec)) {
      fail("OpenImageIO could not open the '" + entry.aov + "' layer output '" +
           path + "': " + output->geterror());
      return false;
    }
    const bool wrote = write_buffer(output.get(),
                                    spec,
                                    pixels.data(),
                                    width,
                                    height,
                                    description.channels,
                                    path);
    return close_output(output.get(), path) && wrote;
  }

  bool close_output(ImageOutput *output, const std::string &path) const
  {
    if (!output->close()) {
      fail("OpenImageIO failed to close EXR output '" + path + "': " + output->geterror());
      return false;
    }
    return true;
  }

  static size_t pixel_buffer_size(const int width, const int height, const int channels)
  {
    return static_cast<size_t>(width) * static_cast<size_t>(height) *
           static_cast<size_t>(channels);
  }

  void fail(const string &message) const
  {
    if (error_) {
      error_(message);
    }
  }

  string filepath_;
  std::vector<ResolvedAovOutput> outputs_;
  /* Read once from the AOV set, because answering any Cryptomatte layer means reading them
   * all. */
  int cryptomatte_depth_ = 0;
  bool multi_part_ = false;
  bool use_denoise_ = false;
  std::map<std::string, std::string> metadata_;
  ErrorFunction error_;
  string full_buffer_path_;
  bool wrote_successfully_ = false;
  std::vector<std::string> written_paths_;
};

/* Cycles calls output drivers from its render thread. The sink intentionally keeps that threading
 * model visible to the Houdini-facing owner instead of importing IMG APIs into this adapter. */
class IprOutputDriver final : public OutputDriver {
 public:
  IprOutputDriver(std::shared_ptr<IprTileSink> sink,
                  std::string display_aov,
                  const RenderSettingsSnapshot &render)
      : sink_(std::move(sink)), display_aov_(std::move(display_aov)), render_(render)
  {
  }

  void begin()
  {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!closed_) {
      return;
    }
    closed_ = false;
    const IprTileRect region{render_.region.enabled ? render_.region.x : 0,
                             render_.region.enabled ? render_.region.y : 0,
                             render_.region.enabled ? render_.region.width : render_.width,
                             render_.region.enabled ? render_.region.height : render_.height};
    render_cycle_camera_generation_.store(sink_->camera_generation(), std::memory_order_release);
    render_cycle_generation_.store(
        sink_->begin(render_.width, render_.height, region, {display_aov_}),
        std::memory_order_release);
  }

  void invalidate_camera_generation(const uint64_t generation)
  {
    render_cycle_generation_.store(0, std::memory_order_release);
    render_cycle_camera_generation_.store(generation, std::memory_order_release);
    std::lock_guard<std::mutex> lock(mutex_);
    if (!closed_ && !sink_->invalidate_camera_generation(generation)) {
      throw std::runtime_error("Direct Cycles Scene Viewer lost ownership during camera update");
    }
  }

  void begin_camera_generation(const uint64_t generation, const RenderSettingsSnapshot &render)
  {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) {
      throw std::logic_error("Direct Cycles camera update cannot begin on a closed IPR output");
    }
    render_ = render;
    display_aov_ = render.display_aov;
    const IprTileRect region{render_.region.enabled ? render_.region.x : 0,
                             render_.region.enabled ? render_.region.y : 0,
                             render_.region.enabled ? render_.region.width : render_.width,
                             render_.region.enabled ? render_.region.height : render_.height};
    const uint64_t render_cycle_generation =
        sink_->begin(render_.width, render_.height, region, {display_aov_});
    render_cycle_camera_generation_.store(generation, std::memory_order_release);
    render_cycle_generation_.store(render_cycle_generation, std::memory_order_release);
  }

  void write_render_tile(const Tile &tile) override
  {
    update_render_tile(tile);
    /* A final tile ends a Cycles sampling cycle, not the persistent Houdini IPR display. Keep the
     * sink open so an overlapping or subsequent same-Session camera reset cannot be closed by the
     * retiring cycle. Restart, cancel, and shutdown own the terminal sink callbacks. */
  }

  bool update_render_tile(const Tile &tile) override
  {
    std::lock_guard<std::mutex> lock(mutex_);
    const uint64_t render_cycle_generation =
        render_cycle_generation_.load(std::memory_order_acquire);
    const uint64_t camera_generation =
        render_cycle_camera_generation_.load(std::memory_order_acquire);
    if (closed_ || render_cycle_generation == 0) {
      return false;
    }
    /* IPR disables auto-tiling, so a tile smaller than the render extent is a resolution-divider
     * pass covering the whole extent. Cycles reports such a tile at its divided size (see
     * `PathTrace::get_render_tile_effective_size()`); its pass reads hold exactly that many
     * pixels. Publishing it at its own size would stamp a miniature into the lower-left corner of
     * the retained frame, so it is expanded to the full extent instead. */
    const bool reduced_resolution = !(tile.size == tile.full_size);
    if (reduced_resolution) {
      const std::string detail = std::to_string(tile.size.x) + "x" + std::to_string(tile.size.y) +
                                 "->" + std::to_string(tile.full_size.x) + "x" +
                                 std::to_string(tile.full_size.y) + " at " +
                                 std::to_string(tile.offset.x) + "," +
                                 std::to_string(tile.offset.y);
      if (!(tile.offset.x == 0 && tile.offset.y == 0)) {
        emit_direct_ipr_trace({0, camera_generation, "tile_reduced_rejected", detail.c_str()});
        return false;
      }
      emit_direct_ipr_trace({0, camera_generation, "tile_reduced_expanded", detail.c_str()});
    }
    const IprTileRect rect{tile.offset.x + (render_.region.enabled ? render_.region.x : 0),
                           tile.offset.y + (render_.region.enabled ? render_.region.y : 0),
                           reduced_resolution ? tile.full_size.x : tile.size.x,
                           reduced_resolution ? tile.full_size.y : tile.size.y};
    const size_t pixel_count = static_cast<size_t>(tile.size.x) * static_cast<size_t>(tile.size.y);
    {
      const AovSpec &description = aov_spec(display_aov_);
      vector<float> source(pixel_count * static_cast<size_t>(description.channels));
      if (!get_render_pass_pixels(tile,
                                  display_aov_,
                                  description.channels,
                                  render_.use_denoise,
                                  cryptomatte_aov_depth(render_.aovs),
                                  source.data()))
      {
        return false;
      }
      vector<float> rgba(pixel_count * 4, 1.0f);
      for (size_t pixel = 0; pixel < pixel_count; ++pixel) {
        if (description.channels == 1) {
          const float value = source[pixel];
          rgba[pixel * 4] = value;
          rgba[pixel * 4 + 1] = value;
          rgba[pixel * 4 + 2] = value;
        }
        else {
          for (int channel = 0; channel < description.channels; ++channel) {
            rgba[pixel * 4 + static_cast<size_t>(channel)] =
                source[pixel * static_cast<size_t>(description.channels) + channel];
          }
        }
        if (description.channels < 4) {
          rgba[pixel * 4 + 3] = 1.0f;
        }
      }
      if (reduced_resolution) {
        const std::vector<float> expanded = expand_reduced_resolution_rgba(
            rgba.data(), tile.size.x, tile.size.y, tile.full_size.x, tile.full_size.y);
        sink_->update(render_cycle_generation,
                      camera_generation,
                      display_aov_,
                      rect,
                      expanded.data(),
                      expanded.size());
      }
      else {
        sink_->update(render_cycle_generation,
                      camera_generation,
                      display_aov_,
                      rect,
                      rgba.data(),
                      rgba.size());
      }
    }
    return true;
  }

  void cancel()
  {
    render_cycle_generation_.store(0, std::memory_order_release);
    render_cycle_camera_generation_.store(0, std::memory_order_release);
    std::lock_guard<std::mutex> lock(mutex_);
    if (!closed_) {
      sink_->cancel();
      closed_ = true;
    }
  }

  void finish()
  {
    render_cycle_generation_.store(0, std::memory_order_release);
    render_cycle_camera_generation_.store(0, std::memory_order_release);
    std::lock_guard<std::mutex> lock(mutex_);
    if (!closed_) {
      sink_->end();
      closed_ = true;
    }
  }

 private:
  std::shared_ptr<IprTileSink> sink_;
  std::string display_aov_;
  RenderSettingsSnapshot render_;
  std::atomic<uint64_t> render_cycle_generation_{0};
  std::atomic<uint64_t> render_cycle_camera_generation_{0};
  std::mutex mutex_;
  bool closed_ = true;
};

Shader *create_material_shader(Scene *scene, const MaterialSnapshot &material)
{
  unique_ptr<ShaderGraph> graph = build_native_material_graph(material);

  Shader *shader = scene->create_node<Shader>();
  shader->name = material.source_path;
  shader->set_graph(std::move(graph));
  shader->tag_update(scene);
  return shader;
}

Shader *find_scene_shader(Scene *scene, const std::string &name)
{
  for (Shader *shader : scene->shaders) {
    if (shader && shader->name.string() == name) {
      return shader;
    }
  }
  return nullptr;
}

void refresh_material_shaders(Scene *scene, const HoudiniSceneSnapshot &snapshot)
{
  std::unordered_set<std::string> desired_paths;
  for (const MaterialSnapshot &material : snapshot.materials) {
    desired_paths.insert(material.source_path);
  }
  std::vector<Shader *> reusable_shaders;
  for (Shader *shader : scene->shaders) {
    if (!shader) {
      continue;
    }
    const std::string name = shader->name.string();
    if (name.rfind("/mat/", 0) == 0 && desired_paths.find(name) == desired_paths.end()) {
      reusable_shaders.push_back(shader);
    }
  }
  for (const MaterialSnapshot &material : snapshot.materials) {
    Shader *shader = find_scene_shader(scene, material.source_path);
    if (!shader) {
      if (reusable_shaders.empty()) {
        create_material_shader(scene, material);
        continue;
      }
      shader = reusable_shaders.back();
      reusable_shaders.pop_back();
      shader->name = material.source_path;
    }
    shader->set_graph(build_native_material_graph(material));
    shader->tag_update(scene);
  }
}

Shader *resolve_material(const GeometrySnapshot &geometry,
                         Scene *scene,
                         const std::vector<Shader *> &ordered_materials,
                         const std::unordered_map<std::string, Shader *> &materials_by_path)
{
  if (geometry.material_slot.empty()) {
    return ordered_materials.empty() ? scene->default_surface : ordered_materials.front();
  }

  const auto path_it = materials_by_path.find(geometry.material_slot);
  if (path_it != materials_by_path.end()) {
    return path_it->second;
  }

  constexpr const char *prefix = "material_slot_";
  if (geometry.material_slot.rfind(prefix, 0) == 0) {
    try {
      const size_t index = static_cast<size_t>(std::stoul(geometry.material_slot.substr(14)));
      if (index < ordered_materials.size()) {
        return ordered_materials[index];
      }
    }
    catch (const std::exception &) {
      /* Report the same actionable error below. */
    }
  }

  throw std::invalid_argument("Direct Cycles geometry material slot '" + geometry.material_slot +
                               "' does not identify a snapshot material");
}

array<Node *> resolve_geometry_shaders(
    const GeometrySnapshot &geometry,
    Scene *scene,
    const std::vector<std::string> &material_paths,
    const char *family,
    const std::vector<Shader *> &ordered_materials,
    const std::unordered_map<std::string, Shader *> &materials_by_path)
{
  array<Node *> used_shaders;
  if (material_paths.empty()) {
    used_shaders.push_back_slow(
        resolve_material(geometry, scene, ordered_materials, materials_by_path));
    return used_shaders;
  }

  for (const std::string &material_path : material_paths) {
    const auto material = materials_by_path.find(material_path);
    if (material == materials_by_path.end()) {
      throw std::invalid_argument(std::string("Direct Cycles ") + family +
                                  " references missing material '" + material_path + "'");
    }
    used_shaders.push_back_slow(material->second);
  }
  return used_shaders;
}

Mesh *add_mesh(Scene *scene,
               const GeometrySnapshot &geometry,
               const std::vector<Shader *> &ordered_materials,
               const std::unordered_map<std::string, Shader *> &materials_by_path)
{
  if (geometry.family != GeometryFamily::Mesh || !geometry.mesh) {
    throw std::invalid_argument("Direct Cycles Session adapter currently requires mesh geometry");
  }

  const MeshSnapshot &source = *geometry.mesh;
  const bool subdivision = source.subdivision_scheme != MeshSubdivisionScheme::None;
  vector<float3> vertices;
  vertices.reserve(source.points.size());
  for (const Float3 &point : source.points) {
    vertices.push_back(cycles_float3(point));
  }

  Mesh *mesh = scene->create_node<Mesh>();
  array<float3> vertex_array;
  vertex_array = vertices;
  mesh->resize_mesh(static_cast<int>(vertices.size()), 0);
  std::copy(vertex_array.begin(), vertex_array.end(), mesh->get_position_for_write());
  if (!subdivision) {
    mesh->resize_mesh(static_cast<int>(vertices.size()), static_cast<int>(source.triangles.size()));

    int *triangles = mesh->get_triangles().data();
    /* Cycles reads per-point normals only on smooth triangles; without them a
     * triangle is shaded flat, as Houdini does for a mesh with no N. */
    const bool smooth = source.normals.has_value();
    for (size_t index = 0; index < source.triangles.size(); ++index) {
      triangles[index * 3] = source.triangles[index][0];
      triangles[index * 3 + 1] = source.triangles[index][1];
      triangles[index * 3 + 2] = source.triangles[index][2];
      mesh->get_shader()[index] = source.triangle_material_indices.empty() ?
                                      0 :
                                      source.triangle_material_indices[index];
      mesh->get_smooth()[index] = smooth;
    }
    mesh->tag_triangles_modified();
    mesh->tag_shader_modified();
    mesh->tag_smooth_modified();
  }
  else {
    mesh->set_subdivision_type(source.subdivision_scheme == MeshSubdivisionScheme::Bilinear ?
                                   Mesh::SUBDIVISION_LINEAR :
                                   Mesh::SUBDIVISION_CATMULL_CLARK);
    mesh->set_subd_adaptive_space(Mesh::SUBDIVISION_ADAPTIVE_SPACE_OBJECT);
    mesh->resize_subd_faces(static_cast<int>(source.subdivision_num_corners.size()),
                            static_cast<int>(source.subdivision_face_corners.size()));
    std::copy(source.subdivision_face_corners.begin(),
              source.subdivision_face_corners.end(),
              mesh->get_subd_face_corners().data());
    std::copy(source.subdivision_start_corners.begin(),
              source.subdivision_start_corners.end(),
              mesh->get_subd_start_corner().data());
    std::copy(source.subdivision_num_corners.begin(),
              source.subdivision_num_corners.end(),
              mesh->get_subd_num_corners().data());
    std::copy(source.subdivision_material_indices.begin(),
              source.subdivision_material_indices.end(),
              mesh->get_subd_shader().data());
    std::fill(mesh->get_subd_smooth().begin(), mesh->get_subd_smooth().end(), true);
    int ptex_offset = 0;
    for (size_t face = 0; face < source.subdivision_num_corners.size(); ++face) {
      mesh->get_subd_ptex_offset()[face] = ptex_offset;
      ptex_offset += source.subdivision_num_corners[face] == 4 ? 1 :
                                                                  source.subdivision_num_corners[face];
    }
    mesh->tag_subd_face_corners_modified();
    mesh->tag_subd_start_corner_modified();
    mesh->tag_subd_num_corners_modified();
    mesh->tag_subd_shader_modified();
    mesh->tag_subd_smooth_modified();
    mesh->tag_subd_ptex_offset_modified();
    mesh->set_subd_dicing_rate(1.0f);
    mesh->set_subd_max_level(source.subdivision_level);
  }

  AttributeSet &attributes = subdivision ? mesh->subd_attributes : mesh->attributes;
  if (source.normals) {
    Attribute *attribute = source.normals->domain == MeshAttributeDomain::Vertex ?
                               attributes.add(ATTR_STD_VERTEX_NORMAL) :
                               attributes.add(ATTR_STD_CORNER_NORMAL);
    packed_normal *values = attribute->data_for_write<packed_normal>();
    for (size_t index = 0; index < source.normals->values.size(); ++index) {
      values[index] = packed_normal(cycles_float3(source.normals->values[index]));
    }
  }
  if (source.uv) {
    Attribute *attribute = attributes.add(ATTR_STD_UV);
    float2 *values = attribute->data_for_write<float2>();
    for (size_t index = 0; index < source.uv->values.size(); ++index) {
      values[index] = make_float2(source.uv->values[index].x, source.uv->values[index].y);
    }
  }
  if (source.color) {
    AttributeElement element = ATTR_ELEMENT_VERTEX;
    switch (source.color->domain) {
      case MeshAttributeDomain::Vertex:
        element = ATTR_ELEMENT_VERTEX;
        break;
      case MeshAttributeDomain::Corner:
        element = ATTR_ELEMENT_CORNER;
        break;
      case MeshAttributeDomain::Face:
        element = ATTR_ELEMENT_FACE;
        break;
    }
    Attribute *attribute = attributes.add(ustring("Cd"), TypeColor, element);
    packed_float3 *values = attribute->data_for_write<packed_float3>();
    for (size_t index = 0; index < source.color->values.size(); ++index) {
      values[index] = cycles_float3(source.color->values[index]);
    }
  }

  auto used_shaders = resolve_geometry_shaders(
      geometry, scene, source.material_paths, "mesh", ordered_materials, materials_by_path);
  mesh->set_used_shaders(used_shaders);

  return mesh;
}

Hair *add_curves(Scene *scene,
                 const GeometrySnapshot &geometry,
                 const std::vector<Shader *> &ordered_materials,
                 const std::unordered_map<std::string, Shader *> &materials_by_path)
{
  if (geometry.family != GeometryFamily::Curves || !geometry.curves) {
    throw std::invalid_argument("Direct Cycles Session adapter requires curves geometry");
  }

  const CurvesSnapshot &source = *geometry.curves;
  vector<float3> keys;
  keys.reserve(source.keys.size());
  for (const Float3 &key : source.keys) {
    keys.push_back(cycles_float3(key));
  }

  Hair *hair = scene->create_node<Hair>();
  hair->curve_shape = CURVE_THICK_LINEAR;
  hair->resize_curves(static_cast<int>(source.first_key.size()), static_cast<int>(keys.size()));
  array<float3> key_array;
  key_array = keys;
  std::copy(key_array.begin(), key_array.end(), hair->get_position_for_write());
  vector<float> radii(source.radii.begin(), source.radii.end());
  array<float> radius_array;
  radius_array = radii;
  std::copy(radius_array.begin(), radius_array.end(), hair->get_radius_for_write());
  std::copy(source.first_key.begin(), source.first_key.end(), hair->get_curve_first_key().data());
  std::fill(hair->get_curve_shader().begin(), hair->get_curve_shader().end(), 0);
  if (!source.curve_material_indices.empty()) {
    std::copy(source.curve_material_indices.begin(),
              source.curve_material_indices.end(),
              hair->get_curve_shader().data());
  }
  hair->tag_curve_first_key_modified();
  hair->tag_curve_shader_modified();
  auto used_shaders = resolve_geometry_shaders(
      geometry, scene, source.material_paths, "curves", ordered_materials, materials_by_path);
  hair->set_used_shaders(used_shaders);
  return hair;
}

PointCloud *add_points(Scene *scene,
                       const GeometrySnapshot &geometry,
                       const std::vector<Shader *> &ordered_materials,
                       const std::unordered_map<std::string, Shader *> &materials_by_path)
{
  if (geometry.family != GeometryFamily::Points || !geometry.points) {
    throw std::invalid_argument("Direct Cycles Session adapter requires points geometry");
  }

  const PointsSnapshot &source = *geometry.points;
  vector<float3> positions;
  positions.reserve(source.positions.size());
  for (const Float3 &position : source.positions) {
    positions.push_back(cycles_float3(position));
  }

  PointCloud *points = scene->create_node<PointCloud>();
  points->resize(static_cast<int>(positions.size()));
  array<float3> position_array;
  position_array = positions;
  std::copy(position_array.begin(), position_array.end(), points->get_position_for_write());
  vector<float> radii(source.radii.begin(), source.radii.end());
  array<float> radius_array;
  radius_array = radii;
  std::copy(radius_array.begin(), radius_array.end(), points->get_radius_for_write());
  if (!source.motion_positions.empty()) {
    points->set_motion_steps(static_cast<uint>(source.motion_positions.size() + 1));
    points->set_use_motion_blur(true);
    Attribute *motion = points->attributes.find(ATTR_STD_POSITION);
    Attribute *motion_radius = points->attributes.find(ATTR_STD_RADIUS);
    motion->add_motion(points);
    motion_radius->add_motion(points);
    for (size_t step = 0; step < source.motion_positions.size(); ++step) {
      auto *motion_values = motion->data_for_write<packed_float3>(step + 1);
      auto *motion_radii = motion_radius->data_for_write<float>(step + 1);
      for (size_t index = 0; index < source.positions.size(); ++index) {
        const Float3 &position = source.motion_positions[step][index];
        motion_values[index] = make_float3(position.x, position.y, position.z);
        motion_radii[index] = source.motion_radii[step][index];
      }
    }
  }
  std::fill(points->get_shader().begin(), points->get_shader().end(), 0);
  if (!source.point_material_indices.empty()) {
    std::copy(source.point_material_indices.begin(),
              source.point_material_indices.end(),
              points->get_shader().data());
  }
  points->tag_shader_modified();
  auto used_shaders = resolve_geometry_shaders(
      geometry, scene, source.material_paths, "points", ordered_materials, materials_by_path);
  points->set_used_shaders(used_shaders);
  return points;
}

AttributeStandard volume_attribute(const VolumeGridSemantic semantic)
{
  switch (semantic) {
    case VolumeGridSemantic::Density:
      return ATTR_STD_VOLUME_DENSITY;
    case VolumeGridSemantic::Color:
      return ATTR_STD_VOLUME_COLOR;
    case VolumeGridSemantic::Temperature:
      return ATTR_STD_VOLUME_TEMPERATURE;
    case VolumeGridSemantic::Flame:
      return ATTR_STD_VOLUME_FLAME;
    case VolumeGridSemantic::Velocity:
      return ATTR_STD_VOLUME_VELOCITY;
    case VolumeGridSemantic::VelocityX:
      return ATTR_STD_VOLUME_VELOCITY_X;
    case VolumeGridSemantic::VelocityY:
      return ATTR_STD_VOLUME_VELOCITY_Y;
    case VolumeGridSemantic::VelocityZ:
      return ATTR_STD_VOLUME_VELOCITY_Z;
    case VolumeGridSemantic::Named:
      return ATTR_STD_NONE;
  }
  throw std::invalid_argument("Direct Cycles volume semantic is unsupported");
}

bool is_velocity_field(const VolumeGridSemantic semantic)
{
  return semantic == VolumeGridSemantic::Velocity || semantic == VolumeGridSemantic::VelocityX ||
         semantic == VolumeGridSemantic::VelocityY || semantic == VolumeGridSemantic::VelocityZ;
}

bool is_vector_grid(const openvdb::GridBase &grid)
{
  return grid.isType<openvdb::Vec3fGrid>() || grid.isType<openvdb::Vec3dGrid>() ||
         grid.isType<openvdb::Vec3IGrid>();
}

/* The Cycles standard volume attribute a named field stands for, or ATTR_STD_NONE. Cycles
 * reserves more volume names than the snapshot's semantics ("heat"); a shader asking for one
 * requests the standard attribute, so the field must be stored as it. */
AttributeStandard named_field_standard(const VolumeGridSnapshot &entry)
{
  const AttributeStandard standard = Attribute::name_standard(ustring(entry.name));
  if (standard < ATTR_STD_VOLUME_DENSITY || standard > ATTR_STD_VOLUME_VELOCITY_Z) {
    return ATTR_STD_NONE;
  }
  const bool standard_is_vector = standard == ATTR_STD_VOLUME_COLOR ||
                                  standard == ATTR_STD_VOLUME_VELOCITY;
  return standard_is_vector == is_vector_grid(*volume_snapshot_grid(entry)) ? standard :
                                                                               ATTR_STD_NONE;
}

bool volume_field_is_read(Scene *scene, Volume *volume, const VolumeGridSnapshot &entry)
{
  if (entry.semantic != VolumeGridSemantic::Named) {
    return volume->need_attribute(scene, volume_attribute(entry.semantic));
  }
  const AttributeStandard standard = named_field_standard(entry);
  return standard != ATTR_STD_NONE ? volume->need_attribute(scene, standard) :
                                     volume->need_attribute(scene, ustring(entry.name));
}

void add_volume_field(Scene *scene, Volume *volume, const VolumeGridSnapshot &entry)
{
  const openvdb::GridBase::ConstPtr grid = volume_snapshot_grid(entry);
  Attribute *attribute = nullptr;
  const AttributeStandard standard = entry.semantic == VolumeGridSemantic::Named ?
                                         named_field_standard(entry) :
                                         volume_attribute(entry.semantic);
  if (standard != ATTR_STD_NONE) {
    attribute = volume->attributes.add(standard);
  }
  else {
    /* A shader reads a named field as float or float3 by the grid's channel count. */
    attribute = volume->attributes.add(
        ustring(entry.name), is_vector_grid(*grid) ? TypeVector : TypeFloat, ATTR_ELEMENT_VOXEL);
  }
  attribute->data_voxel_for_write() = scene->image_manager->add_image(
      make_unique<VDBImageLoader>(grid, grid->getName()), ImageParams());
}

/* Houdini velocity is in units per second; Cycles advects a voxel by velocity times the
 * fraction of the shutter, so scale by the shutter's length in seconds (Blender does the same
 * for velocity given per second). */
float volume_velocity_scale(const RenderSettingsSnapshot &render)
{
  return (render.shutter_close - render.shutter_open) / render.frames_per_second;
}

Volume *add_volume(Scene *scene,
                   const GeometrySnapshot &geometry,
                   const std::vector<Shader *> &ordered_materials,
                   const std::unordered_map<std::string, Shader *> &materials_by_path,
                   const RenderSettingsSnapshot &render)
{
  if (geometry.family != GeometryFamily::Volume || !geometry.volume) {
    throw std::invalid_argument("Direct Cycles Session adapter requires VDB volume geometry");
  }
  Volume *volume = scene->create_node<Volume>();
  volume->set_velocity_scale(
      geometry.volume->velocity_motion_enabled ? volume_velocity_scale(render) : 0.0f);
  /* The shaders' attribute requests decide which fields reach the GPU, as in Blender: a Pyro
   * sim's unread fields cost no device memory. Shaders are compiled (Shader::tag_update)
   * before geometry is built, both at creation and after an IPR material edit. */
  auto used_shaders = resolve_geometry_shaders(
      geometry, scene, {}, "volume", ordered_materials, materials_by_path);
  volume->set_used_shaders(used_shaders);
  bool added_field = false;
  for (const VolumeGridSnapshot &entry : geometry.volume->grids) {
    const bool needed =
        (is_velocity_field(entry.semantic) && geometry.volume->velocity_motion_enabled) ||
        volume_field_is_read(scene, volume, entry);
    if (needed) {
      add_volume_field(scene, volume, entry);
      added_field = true;
    }
  }
  if (!added_field) {
    /* A material that reads no field is uniform fog; the volume's bounds still come from its
     * fields, so keep one, preferring density. */
    const auto density = std::find_if(
        geometry.volume->grids.begin(), geometry.volume->grids.end(),
        [](const VolumeGridSnapshot &entry) { return entry.semantic == VolumeGridSemantic::Density; });
    add_volume_field(scene,
                     volume,
                     density != geometry.volume->grids.end() ? *density :
                                                              geometry.volume->grids.front());
  }
  if (geometry.volume->velocity_motion_enabled) {
    /* A Pyro sim written as Houdini volumes splits velocity into vel.x/y/z. Cycles blurs with
     * one vector field and builds it from the three, as Blender asks it to, while the grids
     * are still held by their loaders. */
    volume->merge_grids(scene);
  }
  return volume;
}

Geometry *add_geometry(Scene *scene,
                       const GeometrySnapshot &geometry,
                       const std::vector<Shader *> &ordered_materials,
                       const std::unordered_map<std::string, Shader *> &materials_by_path,
                       const RenderSettingsSnapshot &render)
{
  switch (geometry.family) {
    case GeometryFamily::Mesh:
      return add_mesh(scene, geometry, ordered_materials, materials_by_path);
    case GeometryFamily::Curves:
      return add_curves(scene, geometry, ordered_materials, materials_by_path);
    case GeometryFamily::Points:
      return add_points(scene, geometry, ordered_materials, materials_by_path);
    case GeometryFamily::Volume:
      return add_volume(scene, geometry, ordered_materials, materials_by_path, render);
    case GeometryFamily::Instances:
      throw std::invalid_argument(
          "Direct Cycles Session adapter supports mesh, curves, and points geometry only");
  }
  throw std::invalid_argument("Direct Cycles Session adapter received an invalid geometry family");
}

void add_object(Scene *scene, Geometry *geometry, const ObjectSnapshot &source)
{
  Object *object = scene->create_node<Object>();
  object->name = source.source_path;
  object->set_geometry(geometry);
  object->set_tfm(cycles_transform(source.object_to_world));
  object->set_visibility(source.visibility);
  object->set_pass_id(source.pass_id);
  object->set_receiver_light_set(source.receiver_light_set);
  object->set_asset_name(ustring(source.asset_name.empty() ? source.source_path : source.asset_name));
  if (!source.motion.empty()) {
    array<Transform> motion;
    motion.resize(source.motion.size());
    for (size_t index = 0; index < source.motion.size(); ++index) {
      motion[index] = cycles_transform(source.motion[index]);
    }
    object->set_motion(motion);
  }
}

void add_light(Scene *scene, const LightSnapshot &source)
{
  Light *light = nullptr;
  switch (source.family) {
    case LightFamily::Point: {
      PointLight *point = scene->create_node<PointLight>();
      point->set_radius(source.radius);
      light = point;
      break;
    }
    case LightFamily::Sun: {
      SunLight *sun = scene->create_node<SunLight>();
      sun->set_angle(source.angle);
      light = sun;
      break;
    }
    case LightFamily::Area: {
      AreaLight *area = scene->create_node<AreaLight>();
      area->set_sizeu(source.size_u);
      area->set_sizev(source.size_v);
      light = area;
      break;
    }
    case LightFamily::Spot: {
      SpotLight *spot = scene->create_node<SpotLight>();
      spot->set_radius(source.radius);
      spot->set_angle(source.angle);
      spot->set_smooth(source.smooth);
      light = spot;
      break;
    }
  }
  if (!light) {
    throw std::invalid_argument("Direct Cycles Session adapter received an invalid light family");
  }
  light->name = source.source_path;
  light->set_strength(cycles_float3(source.color) * source.intensity);
  light->set_normalize(source.normalize);
  light->set_use_mis(true);
  light->set_is_enabled(source.enabled && source.intensity > 0.0f);

  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  EmissionNode *emission = graph->create_node<EmissionNode>();
  emission->set_color(one_float3());
  emission->set_strength(1.0f);
  graph->connect(emission->output("Emission"), graph->output()->input("Surface"));
  Shader *shader = scene->create_node<Shader>();
  shader->name = source.source_path + ":shader";
  shader->set_graph(std::move(graph));
  shader->tag_update(scene);

  array<Node *> used_shaders;
  used_shaders.push_back_slow(shader);
  light->set_used_shaders(used_shaders);

  Object *object = scene->create_node<Object>();
  object->name = source.source_path;
  object->set_geometry(light);
  object->set_tfm(cycles_transform(source.light_to_world));
  object->set_pass_id(source.pass_id);
  object->set_lightgroup(ustring(source.light_group));
  object->set_light_set_membership(source.light_set == 0 ?
                                       LIGHT_LINK_MASK_ALL :
                                       uint64_t(1) << source.light_set);
}

/* Euler angles (radians, applied X then Y then Z as Cycles' transform_euler does) that
 * turn a Houdini world direction into the lookup direction of the dome's texture.
 * A Houdini environment light is Y-up with -Z at the image centre and +X at u = 0.75.
 * Cycles' latitude-longitude lookup is Z-up with +X at the centre and -Y at u = 0.75. So
 * the dome's own rotation is undone, then its axes are renamed to Cycles'. */
float3 dome_texture_rotation(const TransformSnapshot &light_to_world)
{
  /* Rows of Houdini's row-vector matrix are the dome's world axes; as a column-vector
   * matrix they map a world direction into the dome's local frame. */
  float axes[3][3];
  for (int row = 0; row < 3; ++row) {
    const float x = light_to_world.matrix[row * 4 + 0];
    const float y = light_to_world.matrix[row * 4 + 1];
    const float z = light_to_world.matrix[row * 4 + 2];
    const float length = std::sqrt(x * x + y * y + z * z);
    const float inverse = length > 0.0f ? 1.0f / length : 0.0f;
    axes[row][0] = x * inverse;
    axes[row][1] = y * inverse;
    axes[row][2] = z * inverse;
  }
  /* Map the dome's local (x, y, z) to Cycles' (-z, -x, y). */
  float m[3][3];
  for (int column = 0; column < 3; ++column) {
    m[0][column] = -axes[2][column];
    m[1][column] = -axes[0][column];
    m[2][column] = axes[1][column];
  }
  /* Decompose m = Rz(c) * Ry(b) * Rx(a). */
  const float b = std::asin(std::clamp(-m[2][0], -1.0f, 1.0f));
  float a = 0.0f;
  float c = 0.0f;
  if (std::fabs(m[2][0]) < 0.9999f) {
    a = std::atan2(m[2][1], m[2][2]);
    c = std::atan2(m[1][0], m[0][0]);
  }
  else {
    c = std::atan2(-m[0][1], m[1][1]);
  }
  return make_float3(a, b, c);
}

void configure_environment(Scene *scene, const std::optional<EnvironmentSnapshot> &source)
{
  if (!source) {
    scene->background->set_use_shader(false);
    scene->background->tag_update(scene);
    return;
  }

  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  BackgroundNode *background = graph->create_node<BackgroundNode>();
  background->set_color(cycles_float3(source->color));
  background->set_strength(source->strength);
  if (!source->texture_path.empty()) {
    /* A textured dome: the latitude-longitude image, tinted by the dome color. */
    EnvironmentTextureNode *texture = graph->create_node<EnvironmentTextureNode>();
    texture->set_filename(ustring(source->texture_path));
    texture->set_projection(NODE_ENVIRONMENT_EQUIRECTANGULAR);
    texture->tex_mapping.type = TextureMapping::POINT;
    texture->tex_mapping.rotation = dome_texture_rotation(source->light_to_world);
    MixNode *tint = graph->create_node<MixNode>();
    tint->set_mix_type(NODE_MIX_MUL);
    tint->set_fac(1.0f);
    tint->set_color2(cycles_float3(source->color));
    graph->connect(texture->output("Color"), tint->input("Color1"));
    graph->connect(tint->output("Color"), background->input("Color"));
  }
  graph->connect(background->output("Background"), graph->output()->input("Surface"));

  Shader *shader = find_scene_shader(scene, source->source_path);
  if (!shader) {
    shader = scene->background->get_shader();
    if (shader) {
      shader->name = source->source_path;
    }
  }
  if (!shader) {
    shader = scene->create_node<Shader>();
    shader->name = source->source_path;
  }
  shader->set_graph(std::move(graph));
  shader->tag_update(scene);
  scene->background->set_shader(shader);
  scene->background->set_use_shader(source->enabled);
  scene->background->tag_update(scene);
}

void configure_camera(Scene *scene,
                      const std::optional<CameraSnapshot> &source,
                      const RenderSettingsSnapshot &render)
{
  Camera *camera = scene->camera;
  camera->set_full_width(render.width);
  camera->set_full_height(render.height);
  if (source) {
    camera->set_matrix(cycles_camera_transform(source->camera_to_world));
    camera->set_nearclip(source->near_clip);
    camera->set_farclip(source->far_clip);
    camera->set_focaldistance(source->focal_distance);
    camera->set_aperturesize(source->aperture_size);
    if (source->projection == CameraProjection::Orthographic) {
      camera->set_camera_type(CAMERA_ORTHOGRAPHIC);
      const float half_width = source->orthographic_width * 0.5f;
      const float half_height = half_width * static_cast<float>(render.height) /
                                static_cast<float>(render.width);
      camera->set_viewplane_left(-half_width);
      camera->set_viewplane_right(half_width);
      camera->set_viewplane_bottom(-half_height);
      camera->set_viewplane_top(half_height);
    }
    else {
      camera->set_camera_type(CAMERA_PERSPECTIVE);
      camera->set_fov(
          cycles_vertical_fov_radians(source->fov_radians, render.width, render.height));
      camera->compute_auto_viewplane();
    }
    if (render.motion_blur && !source->motion.empty()) {
      array<Transform> motion;
      motion.resize(source->motion.size());
      for (size_t index = 0; index < source->motion.size(); ++index) {
        motion[index] = cycles_camera_transform(source->motion[index]);
      }
      camera->set_motion(motion);
    }
    else {
      array<Transform> motion;
      camera->set_motion(motion);
    }
  }
  if (render.motion_blur) {
    camera->set_shuttertime(render.shutter_close - render.shutter_open);
    camera->set_motion_position(MOTION_POSITION_CENTER);
    scene->integrator->set_motion_blur(true);
  }
  else {
    camera->set_shuttertime(0.0f);
    camera->set_motion_position(MOTION_POSITION_CENTER);
    scene->integrator->set_motion_blur(false);
  }
  if (!source) {
    camera->set_camera_type(CAMERA_PERSPECTIVE);
    camera->compute_auto_viewplane();
  }
}

void populate_scene_geometry(Scene *scene,
                             const HoudiniSceneSnapshot &snapshot,
                             const bool reuse_existing_materials = false)
{
  std::vector<Shader *> ordered_materials;
  std::unordered_map<std::string, Shader *> materials_by_path;
  ordered_materials.reserve(snapshot.materials.size());
  for (const MaterialSnapshot &material : snapshot.materials) {
    Shader *shader = nullptr;
    if (reuse_existing_materials) {
      shader = find_scene_shader(scene, material.source_path);
      if (!shader) {
        throw std::invalid_argument("Direct Cycles IPR geometry rebuild could not reuse material '" +
                                    material.source_path + "'");
      }
    }
    else {
      shader = create_material_shader(scene, material);
    }
    if (!materials_by_path.emplace(material.source_path, shader).second) {
      throw std::invalid_argument("Direct Cycles snapshot contains a duplicate material path '" +
                                  material.source_path + "'");
    }
    ordered_materials.push_back(shader);
  }

  std::unordered_map<std::string, Geometry *> geometry_by_id;
  for (const GeometrySnapshot &geometry : snapshot.geometry) {
    Geometry *cycles_geometry = add_geometry(
        scene, geometry, ordered_materials, materials_by_path, snapshot.render);
    if (snapshot.objects.empty()) {
      ObjectSnapshot legacy_object;
      legacy_object.source_path = geometry.source_path;
      legacy_object.object_to_world = geometry.object_to_world;
      add_object(scene, cycles_geometry, legacy_object);
    }
    else if (!geometry_by_id.emplace(geometry.geometry_id, cycles_geometry).second) {
      throw std::invalid_argument("Direct Cycles snapshot contains duplicate geometry ID '" +
                                  geometry.geometry_id + "'");
    }
  }
  for (const ObjectSnapshot &object : snapshot.objects) {
    const auto geometry = geometry_by_id.find(object.geometry_id);
    if (geometry == geometry_by_id.end()) {
      throw std::invalid_argument("Direct Cycles object references missing geometry ID '" +
                                  object.geometry_id + "'");
    }
    add_object(scene, geometry->second, object);
  }
}

void rebuild_scene_geometry(Scene *scene,
                            const HoudiniSceneSnapshot &snapshot,
                            const bool reuse_existing_materials = true)
{
  set<Object *> geometry_objects;
  for (Object *object : scene->objects) {
    Geometry *geometry = object->get_geometry();
    if (!geometry || !geometry->is_light()) {
      geometry_objects.insert(object);
    }
  }
  scene->delete_nodes(geometry_objects);

  set<Geometry *> geometry_nodes;
  for (Geometry *geometry : scene->geometry) {
    if (!geometry->is_light()) {
      geometry_nodes.insert(geometry);
    }
  }
  scene->delete_nodes(geometry_nodes);
  populate_scene_geometry(scene, snapshot, reuse_existing_materials);
}

void rebuild_scene_lights(Scene *scene, const HoudiniSceneSnapshot &snapshot)
{
  const auto update_existing_light = [scene](const LightSnapshot &source) {
    Object *object = nullptr;
    Light *light = nullptr;
    for (Object *candidate : scene->objects) {
      Geometry *geometry = candidate->get_geometry();
      if (candidate->name.string() == source.source_path && geometry && geometry->is_light()) {
        object = candidate;
        light = static_cast<Light *>(geometry);
        break;
      }
    }
    if (!light ||
        (source.family == LightFamily::Point &&
         (dynamic_cast<PointLight *>(light) == nullptr ||
          dynamic_cast<SpotLight *>(light) != nullptr)) ||
        (source.family == LightFamily::Sun && dynamic_cast<SunLight *>(light) == nullptr) ||
        (source.family == LightFamily::Area && dynamic_cast<AreaLight *>(light) == nullptr) ||
        (source.family == LightFamily::Spot && dynamic_cast<SpotLight *>(light) == nullptr))
    {
      return false;
    }
    if (source.family == LightFamily::Point) {
      static_cast<PointLight *>(light)->set_radius(source.radius);
    }
    else if (source.family == LightFamily::Sun) {
      static_cast<SunLight *>(light)->set_angle(source.angle);
    }
    else if (source.family == LightFamily::Area) {
      AreaLight *area = static_cast<AreaLight *>(light);
      area->set_sizeu(source.size_u);
      area->set_sizev(source.size_v);
    }
    else if (source.family == LightFamily::Spot) {
      SpotLight *spot = static_cast<SpotLight *>(light);
      spot->set_radius(source.radius);
      spot->set_angle(source.angle);
      spot->set_smooth(source.smooth);
    }
    light->set_strength(cycles_float3(source.color) * source.intensity);
    light->set_normalize(source.normalize);
    light->set_is_enabled(source.enabled && source.intensity > 0.0f);
    light->tag_update(scene);
    object->set_tfm(cycles_transform(source.light_to_world));
    object->set_pass_id(source.pass_id);
    object->set_lightgroup(ustring(source.light_group));
    object->set_light_set_membership(source.light_set == 0 ?
                                         LIGHT_LINK_MASK_ALL :
                                         uint64_t(1) << source.light_set);
    object->tag_update(scene);
    return true;
  };

  size_t existing_light_count = 0;
  for (Geometry *geometry : scene->geometry) {
    existing_light_count += geometry->is_light() ? 1 : 0;
  }
  if (existing_light_count == snapshot.lights.size() &&
      std::all_of(snapshot.lights.begin(), snapshot.lights.end(), update_existing_light))
  {
    configure_environment(scene, snapshot.environment);
    return;
  }

  set<Object *> light_objects;
  for (Object *object : scene->objects) {
    Geometry *geometry = object->get_geometry();
    if (geometry && geometry->is_light()) {
      light_objects.insert(object);
    }
  }
  scene->delete_nodes(light_objects);

  set<Geometry *> light_nodes;
  for (Geometry *geometry : scene->geometry) {
    if (geometry->is_light()) {
      light_nodes.insert(geometry);
    }
  }
  scene->delete_nodes(light_nodes);
  for (const LightSnapshot &light : snapshot.lights) {
    add_light(scene, light);
  }
  configure_environment(scene, snapshot.environment);
}

void configure_scene_render_settings(Scene *scene,
                                     const HoudiniSceneSnapshot &snapshot,
                                     const DeviceInfo *device = nullptr)
{
  const vector<Pass *> &existing_passes = scene->passes;
  scene->delete_nodes(set<Pass *>(existing_passes.begin(), existing_passes.end()));
  configure_camera(scene, snapshot.camera, snapshot.render);
  /* Cycles defaults use_adaptive_sampling to true and reads threshold 0 as "automatic", so
   * the toggle must be set explicitly for Adaptive Sampling off to render every sample. */
  scene->integrator->set_use_adaptive_sampling(snapshot.render.use_adaptive_sampling);
  scene->integrator->set_adaptive_threshold(snapshot.render.use_adaptive_sampling ?
                                                snapshot.render.adaptive_threshold :
                                                0.0f);
  scene->integrator->set_adaptive_min_samples(snapshot.render.adaptive_min_samples);
  scene->integrator->set_max_bounce(snapshot.render.max_bounces);
  scene->integrator->set_max_diffuse_bounce(snapshot.render.max_diffuse_bounces);
  scene->integrator->set_max_glossy_bounce(snapshot.render.max_glossy_bounces);
  scene->integrator->set_max_transmission_bounce(snapshot.render.max_transmission_bounces);
  scene->integrator->set_max_volume_bounce(snapshot.render.max_volume_bounces);
  scene->integrator->set_volume_step_rate(snapshot.render.volume_step_rate);
  scene->integrator->set_volume_max_steps(snapshot.render.volume_max_steps);
  scene->integrator->set_transparent_max_bounce(snapshot.render.transparent_max_bounces);
  scene->integrator->set_sample_clamp_direct(snapshot.render.sample_clamp_direct);
  scene->integrator->set_sample_clamp_indirect(snapshot.render.sample_clamp_indirect);
  scene->integrator->set_seed(snapshot.render.seed);
  scene->integrator->set_use_light_tree(snapshot.render.use_light_tree);
  // Tile files serialize the type even when denoising is disabled. The disk
  // reader accepts only concrete algorithms. The use flag below controls execution.
  DenoiserType denoiser_type = DENOISER_OPENIMAGEDENOISE;
  if (snapshot.render.use_denoise) {
    if (!device) {
      throw std::logic_error("Direct Cycles denoising requires an active render device");
    }
    denoiser_type = Denoiser::automatic_viewport_denoiser_type(*device);
    if (denoiser_type == DENOISER_NONE) {
      throw std::runtime_error("Direct Cycles denoising is unavailable on the active device");
    }
  }
  scene->integrator->set_use_denoise(snapshot.render.use_denoise);
  scene->integrator->set_denoiser_type(denoiser_type);
  scene->integrator->set_denoise_use_gpu(denoiser_type == DENOISER_OPTIX ||
                                         (device && device->type != DEVICE_CPU));
  scene->integrator->set_denoiser_passes(DENOISER_PASS_ALBEDO |
      (denoiser_type != DENOISER_OPTIX ? DENOISER_PASS_NORMAL : DENOISER_PASS_NONE));
  scene->film->set_exposure(snapshot.render.exposure);
  scene->film->set_filter_type(snapshot.render.pixel_filter == "gaussian" ? FILTER_GAUSSIAN :
                               snapshot.render.pixel_filter == "blackman_harris" ?
                                                                FILTER_BLACKMAN_HARRIS :
                                                                FILTER_BOX);
  scene->film->set_filter_width(snapshot.render.pixel_filter_width);
  /* The mist range is only validated when the pass is enabled, so leave Film at its socket
   * defaults otherwise rather than forwarding values no contract has checked. */
  if (has_aov(snapshot.render.aovs, "mist")) {
    scene->film->set_mist_start(snapshot.render.mist_start);
    scene->film->set_mist_depth(snapshot.render.mist_depth);
    scene->film->set_mist_falloff(snapshot.render.mist_falloff);
  }
  scene->background->set_transparent(snapshot.render.transparent_background);

  CryptomatteType cryptomatte_types = CRYPT_NONE;
  for (const CryptomatteGroup &group : cryptomatte_groups()) {
    if (has_aov(snapshot.render.aovs, cryptomatte_aov_token(group.type_token, 0))) {
      cryptomatte_types = static_cast<CryptomatteType>(cryptomatte_types | group.type);
    }
  }
  scene->film->set_cryptomatte_passes(cryptomatte_types);
  /* One depth for every enabled type, taken from the layers the AOV set asked for. `validate()`
   * has already proven the count is the same across those types, which is what lets a single
   * Film setting serve them all. */
  const int cryptomatte_depth = cryptomatte_aov_depth(snapshot.render.aovs);
  scene->film->set_cryptomatte_depth(cryptomatte_depth);

  for (const std::string &aov : snapshot.render.aovs) {
    if (cryptomatte_group(aov)) {
      continue;
    }
    const AovSpec &description = aov_spec(aov);
    Pass *pass = scene->create_node<Pass>();
    pass->set_name(ustring(description.name));
    pass->set_type(description.type);
    /* Pass defaults to DENOISED. Always retain the kernel-written noisy pass; when denoising is
     * active Cycles adds its denoised result and the output driver selects it explicitly. */
    pass->set_mode(PassMode::NOISY);
  }
  /* Cycles assigns Cryptomatte offsets in object/material/asset order, independently of the
   * artist's EXR channel order. Always create the native passes in that canonical order. */
  for (const CryptomatteGroup &group : cryptomatte_groups()) {
    if (!has_aov(snapshot.render.aovs, cryptomatte_aov_token(group.type_token, 0))) {
      continue;
    }
    for (int layer = 0; layer < cryptomatte_depth; ++layer) {
      Pass *pass = scene->create_node<Pass>();
      pass->set_name(ustring(cryptomatte_aov_token(group.type_token, layer)));
      pass->set_type(PASS_CRYPTOMATTE);
      pass->set_mode(PassMode::NOISY);
    }
  }
}

void build_scene(Session *session, const HoudiniSceneSnapshot &snapshot)
{
  Scene *scene = session->scene.get();
  populate_scene_geometry(scene, snapshot);
  for (const LightSnapshot &light : snapshot.lights) {
    add_light(scene, light);
  }
  configure_environment(scene, snapshot.environment);
  configure_scene_render_settings(scene, snapshot, &session->device->info);
}

BufferParams buffer_params(const RenderSettingsSnapshot &render)
{
  BufferParams params;
  params.width = render.region.enabled ? render.region.width : render.width;
  params.height = render.region.enabled ? render.region.height : render.height;
  params.full_x = render.region.enabled ? render.region.x : 0;
  params.full_y = render.region.enabled ? render.region.y : 0;
  params.full_width = render.width;
  params.full_height = render.height;
  params.window_width = params.width;
  params.window_height = params.height;
  return params;
}

bool same_ipr_configuration(const RenderSettingsSnapshot &left,
                            const RenderSettingsSnapshot &right)
{
  return left.width == right.width && left.height == right.height && left.samples == right.samples &&
         left.time_limit == right.time_limit &&
         left.use_adaptive_sampling == right.use_adaptive_sampling &&
         left.adaptive_threshold == right.adaptive_threshold &&
         left.adaptive_min_samples == right.adaptive_min_samples &&
         left.max_bounces == right.max_bounces &&
         left.max_diffuse_bounces == right.max_diffuse_bounces &&
         left.max_glossy_bounces == right.max_glossy_bounces &&
         left.max_transmission_bounces == right.max_transmission_bounces &&
         left.max_volume_bounces == right.max_volume_bounces &&
         left.volume_step_rate == right.volume_step_rate &&
         left.volume_max_steps == right.volume_max_steps &&
         left.transparent_max_bounces == right.transparent_max_bounces &&
         left.use_denoise == right.use_denoise &&
         left.aovs == right.aovs && left.display_aov == right.display_aov &&
         left.exposure == right.exposure &&
         /* Mist range is a Film socket, so an edit is an incremental update, not a buffer rebuild;
          * it stays out of same_ipr_buffer_configuration deliberately. */
         left.mist_start == right.mist_start && left.mist_depth == right.mist_depth &&
         left.mist_falloff == right.mist_falloff &&
         left.transparent_background == right.transparent_background &&
         left.sample_clamp_direct == right.sample_clamp_direct &&
         left.sample_clamp_indirect == right.sample_clamp_indirect &&
         left.pixel_filter == right.pixel_filter &&
         left.pixel_filter_width == right.pixel_filter_width && left.seed == right.seed &&
         left.use_light_tree == right.use_light_tree &&
         left.motion_blur == right.motion_blur && left.shutter_open == right.shutter_open &&
         left.shutter_close == right.shutter_close && left.motion_samples == right.motion_samples &&
         left.frames_per_second == right.frames_per_second &&
         left.region.enabled == right.region.enabled && left.region.x == right.region.x &&
         left.region.y == right.region.y && left.region.width == right.region.width &&
         left.region.height == right.region.height;
}

bool same_ipr_buffer_configuration(const RenderSettingsSnapshot &left,
                                   const RenderSettingsSnapshot &right)
{
  return left.width == right.width && left.height == right.height && left.aovs == right.aovs &&
         /* The light tree is a kernel feature; switching it takes the restart path rather than
          * reloading kernels under a live Session. */
         left.use_light_tree == right.use_light_tree &&
         left.motion_blur == right.motion_blur &&
         left.shutter_open == right.shutter_open && left.shutter_close == right.shutter_close &&
         left.motion_samples == right.motion_samples && left.region.enabled == right.region.enabled &&
         left.region.x == right.region.x && left.region.y == right.region.y &&
         left.region.width == right.region.width && left.region.height == right.region.height;
}

/* Deliberately conservative: camera is the only live-mutable native node today. This fingerprint
 * covers every non-camera top-level collection and the values used by the current direct adapter;
 * any change in that input causes the caller to take the restart path. */
uint64_t non_camera_fingerprint(const HoudiniSceneSnapshot &snapshot)
{
  uint64_t hash = 1469598103934665603ull;
  const auto add = [&hash](const auto &value) {
    const auto bytes = reinterpret_cast<const unsigned char *>(&value);
    for (size_t index = 0; index < sizeof(value); ++index) {
      hash = (hash ^ bytes[index]) * 1099511628211ull;
    }
  };
  const auto add_string = [&add](const std::string &value) {
    const size_t size = value.size();
    add(size);
    for (const char character : value) {
      add(character);
    }
  };
  // Frame time is already reflected in the extracted, evaluated scene data.
  add(snapshot.geometry.size());
  for (const GeometrySnapshot &geometry : snapshot.geometry) {
    add_string(geometry.source_path); add(geometry.family); add_string(geometry.material_slot);
    for (float value : geometry.object_to_world.matrix) add(value);
    add_string(geometry.geometry_id); add_string(geometry.display_sop_path); add_string(geometry.render_sop_path);
    if (geometry.mesh) {
      add(geometry.mesh->subdivision_scheme); add(geometry.mesh->subdivision_level);
      add(geometry.mesh->points.size()); add(geometry.mesh->triangles.size());
      for (const Float3 &point : geometry.mesh->points) { add(point.x); add(point.y); add(point.z); }
      for (const auto &triangle : geometry.mesh->triangles) for (int index : triangle) add(index);
      for (const std::string &path : geometry.mesh->material_paths) add_string(path);
      for (int index : geometry.mesh->source_primitive_indices) add(index);
      for (int index : geometry.mesh->triangle_material_indices) add(index);
      add(geometry.mesh->subdivision_face_corners.size());
      for (int index : geometry.mesh->subdivision_face_corners) add(index);
      add(geometry.mesh->subdivision_start_corners.size());
      for (int index : geometry.mesh->subdivision_start_corners) add(index);
      add(geometry.mesh->subdivision_num_corners.size());
      for (int index : geometry.mesh->subdivision_num_corners) add(index);
      add(geometry.mesh->subdivision_source_primitive_indices.size());
      for (int index : geometry.mesh->subdivision_source_primitive_indices) add(index);
      add(geometry.mesh->subdivision_material_indices.size());
      for (int index : geometry.mesh->subdivision_material_indices) add(index);
      const auto add_float3_attribute = [&add](const std::optional<MeshFloat3AttributeSnapshot> &attribute) {
        add(static_cast<bool>(attribute));
        if (!attribute) return;
        add(attribute->domain); add(attribute->values.size());
        for (const Float3 &value : attribute->values) { add(value.x); add(value.y); add(value.z); }
      };
      add_float3_attribute(geometry.mesh->normals);
      add(static_cast<bool>(geometry.mesh->uv));
      if (geometry.mesh->uv) {
        add(geometry.mesh->uv->domain); add(geometry.mesh->uv->values.size());
        for (const Float2 &value : geometry.mesh->uv->values) { add(value.x); add(value.y); }
      }
      add_float3_attribute(geometry.mesh->color);
    }
    if (geometry.curves) {
      add(geometry.curves->keys.size()); add(geometry.curves->first_key.size());
      for (const Float3 &key : geometry.curves->keys) { add(key.x); add(key.y); add(key.z); }
      for (float radius : geometry.curves->radii) add(radius);
      for (int index : geometry.curves->first_key) add(index);
      for (const std::string &path : geometry.curves->material_paths) add_string(path);
      for (int index : geometry.curves->curve_material_indices) add(index);
    }
    if (geometry.points) {
      add(geometry.points->positions.size());
      for (const Float3 &point : geometry.points->positions) { add(point.x); add(point.y); add(point.z); }
      for (float radius : geometry.points->radii) add(radius);
      add(geometry.points->ids.size());
      for (int64_t id : geometry.points->ids) add(id);
      add(geometry.points->motion_positions.size());
      for (const auto &sample : geometry.points->motion_positions) {
        add(sample.size());
        for (const Float3 &point : sample) { add(point.x); add(point.y); add(point.z); }
      }
      add(geometry.points->motion_radii.size());
      for (const auto &sample : geometry.points->motion_radii) {
        add(sample.size());
        for (float radius : sample) add(radius);
      }
      for (const std::string &path : geometry.points->material_paths) add_string(path);
      for (int index : geometry.points->point_material_indices) add(index);
    }
    if (geometry.volume) {
      add(geometry.volume->velocity_motion_enabled);
      add(geometry.volume->grids.size());
      for (const VolumeGridSnapshot &grid : geometry.volume->grids) { add(grid.semantic); add_string(grid.name); add(grid.grid.get()); }
    }
  }
  add(snapshot.objects.size());
  for (const ObjectSnapshot &object : snapshot.objects) {
    add_string(object.source_path); add_string(object.geometry_id); add(object.visibility);
    add(object.pass_id); add(object.receiver_light_set); add_string(object.asset_name);
    for (float value : object.object_to_world.matrix) add(value);
    for (const TransformSnapshot &motion : object.motion) for (float value : motion.matrix) add(value);
  }
  add(snapshot.materials.size());
  for (const MaterialSnapshot &material : snapshot.materials) {
    add_string(material.source_path); add_string(material.output_node_type);
    add(material.base_color.x); add(material.base_color.y); add(material.base_color.z);
    add(material.metallic); add(material.roughness);
    if (material.graph) {
      add_string(material.graph->source_path); add_string(material.graph->catalog_hash);
      add_string(material.graph->renderer_identity); add(material.graph->nodes.size()); add(material.graph->edges.size());
      for (const MaterialNodeSnapshot &node : material.graph->nodes) {
        add_string(node.node_id); add_string(node.operator_type); add_string(node.cycles_node_type);
        for (const MaterialInputSnapshot &input : node.inputs) {
          add_string(input.socket); add(input.type);
          std::visit([&add, &add_string](const auto &value) {
            using Value = std::decay_t<decltype(value)>;
            if constexpr (std::is_same_v<Value, std::string>) add_string(value);
            else if constexpr (std::is_same_v<Value, Float3>) { add(value.x); add(value.y); add(value.z); }
            else if constexpr (std::is_same_v<Value, TransformSnapshot>) { for (const float element : value.matrix) add(element); }
            else if constexpr (std::is_same_v<Value, std::vector<int>>) { add(value.size()); for (const int item : value) add(item); }
            else if constexpr (std::is_same_v<Value, std::vector<float>>) { add(value.size()); for (const float sample : value) add(sample); }
            else if constexpr (std::is_same_v<Value, std::vector<Float3>>) { add(value.size()); for (const Float3 &sample : value) { add(sample.x); add(sample.y); add(sample.z); } }
            else add(value);
          }, input.value);
        }
      }
      for (const MaterialEdgeSnapshot &edge : material.graph->edges) { add_string(edge.source_node_id); add_string(edge.source_socket); add_string(edge.target_node_id); add_string(edge.target_socket); }
      const auto add_terminal = [&add, &add_string](const std::optional<MaterialTerminalSnapshot> &terminal) {
        add(static_cast<bool>(terminal));
        if (terminal) { add_string(terminal->node_id); add_string(terminal->socket); }
      };
      add_terminal(material.graph->surface);
      add_terminal(material.graph->volume);
      add_terminal(material.graph->displacement);
    }
  }
  add(snapshot.lights.size());
  for (const LightSnapshot &light : snapshot.lights) {
    add_string(light.source_path); add(light.enabled); add(light.family); add(light.intensity); add(light.radius);
    add(light.size_u); add(light.size_v); add(light.angle); add(light.smooth);
    add_string(light.light_group); add(light.light_set); add(light.pass_id);
    add(light.normalize);
    add(light.color.x); add(light.color.y); add(light.color.z);
    for (float value : light.light_to_world.matrix) add(value);
  }
  add(static_cast<bool>(snapshot.environment));
  if (snapshot.environment) { add_string(snapshot.environment->source_path); add(snapshot.environment->enabled); add(snapshot.environment->strength); add(snapshot.environment->color.x); add(snapshot.environment->color.y); add(snapshot.environment->color.z); add_string(snapshot.environment->texture_path); for (const float value : snapshot.environment->light_to_world.matrix) { add(value); } }
  return hash;
}

uint64_t geometry_object_fingerprint(HoudiniSceneSnapshot snapshot)
{
  snapshot.materials.clear();
  snapshot.lights.clear();
  snapshot.environment.reset();
  return non_camera_fingerprint(snapshot);
}

uint64_t material_fingerprint(HoudiniSceneSnapshot snapshot)
{
  snapshot.geometry.clear();
  snapshot.objects.clear();
  snapshot.lights.clear();
  snapshot.environment.reset();
  return non_camera_fingerprint(snapshot);
}

uint64_t light_environment_fingerprint(HoudiniSceneSnapshot snapshot)
{
  snapshot.geometry.clear();
  snapshot.objects.clear();
  snapshot.materials.clear();
  return non_camera_fingerprint(snapshot);
}

}  // namespace

namespace testing {

std::array<float, 8> sort_cryptomatte_depth_two_pixel(std::array<float, 8> values)
{
  return sort_cryptomatte_depth_two_pixel_impl(values);
}

std::vector<bool> aov_outputs_written_as_half(const std::vector<std::string> &aovs,
                                              const std::vector<AovOutputSnapshot> &overrides)
{
  std::vector<bool> half;
  for (const ResolvedAovOutput &entry : resolve_aov_outputs(aovs, overrides, "zip")) {
    half.push_back(entry.format == TypeDesc::HALF);
  }
  return half;
}

std::map<std::string, std::string> cryptomatte_exr_metadata(
    Scene *scene, const HoudiniSceneSnapshot &snapshot)
{
  if (!scene) {
    throw std::invalid_argument("Direct Cycles Cryptomatte metadata test seam requires a Scene");
  }
  snapshot.validate();
  return build_cryptomatte_exr_metadata(scene, snapshot.render.aovs);
}

void populate_cycles_scene_geometry(Scene *scene, const HoudiniSceneSnapshot &snapshot)
{
  if (!scene) {
    throw std::invalid_argument("Direct Cycles scene adapter test seam requires a Scene");
  }
  snapshot.validate();
  populate_scene_geometry(scene, snapshot);
}

void rebuild_cycles_scene_geometry(Scene *scene, const HoudiniSceneSnapshot &snapshot)
{
  if (!scene) {
    throw std::invalid_argument("Direct Cycles scene adapter test seam requires a Scene");
  }
  snapshot.validate(true);
  rebuild_scene_geometry(scene, snapshot);
}

void rebuild_cycles_scene_materials(Scene *scene, const HoudiniSceneSnapshot &snapshot)
{
  if (!scene) {
    throw std::invalid_argument("Direct Cycles scene adapter test seam requires a Scene");
  }
  snapshot.validate(true);
  refresh_material_shaders(scene, snapshot);
  rebuild_scene_geometry(scene, snapshot, true);
}

void populate_cycles_scene_lights(Scene *scene, const HoudiniSceneSnapshot &snapshot)
{
  if (!scene) {
    throw std::invalid_argument("Direct Cycles scene adapter test seam requires a Scene");
  }
  snapshot.validate();
  for (const LightSnapshot &light : snapshot.lights) {
    add_light(scene, light);
  }
}

void rebuild_cycles_scene_lights(Scene *scene, const HoudiniSceneSnapshot &snapshot)
{
  if (!scene) {
    throw std::invalid_argument("Direct Cycles scene adapter test seam requires a Scene");
  }
  snapshot.validate(true);
  rebuild_scene_lights(scene, snapshot);
}

uint64_t cycles_light_environment_fingerprint(const HoudiniSceneSnapshot &snapshot)
{
  return light_environment_fingerprint(snapshot);
}

void configure_cycles_scene_render_settings(Scene *scene, const HoudiniSceneSnapshot &snapshot)
{
  if (!scene) {
    throw std::invalid_argument("Direct Cycles scene adapter test seam requires a Scene");
  }
  snapshot.validate();
  configure_scene_render_settings(scene, snapshot);
}

bool is_camera_only_ipr_update(const HoudiniSceneSnapshot &current,
                               const HoudiniSceneSnapshot &candidate)
{
  return same_ipr_configuration(current.render, candidate.render) &&
         non_camera_fingerprint(current) == non_camera_fingerprint(candidate);
}

bool is_live_ipr_render_settings_update(const RenderSettingsSnapshot &current,
                                        const RenderSettingsSnapshot &candidate)
{
  return same_ipr_buffer_configuration(current, candidate);
}

}  // namespace testing

class NativeCyclesSceneSessionAdapter::Impl {
 public:
  ~Impl()
  {
    /* VDB image loaders can reference snapshot-owned grids. Destroy Cycles Sessions before the
     * snapshots that supplied those grids, including when the host unloads without Cancel. */
    ipr_session_.reset();
    session_.reset();
  }

  void create(const HoudiniSceneSnapshot &snapshot, const DeviceInfo &device)
  {
    snapshot.validate();
    if (!has_exr_extension(snapshot.render.output_path)) {
      throw std::invalid_argument(
          "Direct Cycles final render requires an explicit .exr output path");
    }
    ensure_render_output_parent_directory(snapshot.render.output_path);
    /* A separate layer's directory has to exist before the frame renders, exactly like the main
     * output's: discovering it is missing once the pixels are in hand would throw away the
     * render. */
    for (const AovOutputSnapshot &aov_output : snapshot.render.aov_outputs) {
      if (aov_output.separate_file) {
        ensure_render_output_parent_directory(aov_output.output_path);
      }
    }

    SessionParams session_params;
    session_params.device = device;
    session_params.denoise_device = device;
    session_params.headless = true;
    session_params.background = true;
    session_params.samples = snapshot.render.samples;
    session_params.time_limit = snapshot.render.time_limit;
    session_params.temp_dir = std::filesystem::temp_directory_path().string();

    SceneParams scene_params;
    scene_params.background = true;
    scene_params.shadingsystem = SHADINGSYSTEM_SVM;

    unique_ptr<Session> candidate = make_unique<Session>(session_params, scene_params);
    if (candidate->device->have_error()) {
      throw std::runtime_error("Direct Cycles device creation failed: " +
                               candidate->device->error_message());
    }

    build_scene(candidate.get(), snapshot);
    Session *candidate_ptr = candidate.get();
    auto output_driver = make_unique<MultiLayerExrOutputDriver>(
        snapshot.render.output_path,
        snapshot.render.aovs,
        snapshot.render.aov_outputs,
        snapshot.render.exr_compression,
        snapshot.render.use_denoise,
        build_cryptomatte_exr_metadata(candidate->scene.get(), snapshot.render.aovs),
        [candidate_ptr](const string &message) {
          candidate_ptr->progress.set_error(message);
        });
    MultiLayerExrOutputDriver *candidate_output_driver = output_driver.get();
    candidate->full_buffer_written_cb = [candidate_output_driver](const string_view path) {
      candidate_output_driver->set_full_buffer_path(path);
    };
    candidate->set_output_driver(std::move(output_driver));
    candidate->reset(session_params, buffer_params(snapshot.render));
    session_ = std::move(candidate);
    output_driver_ = candidate_output_driver;
    output_path_ = snapshot.render.output_path;
    cancel_requested_ = false;
  }

  void create_ipr(const HoudiniSceneSnapshot &snapshot,
                  const DeviceInfo &device,
                  std::shared_ptr<IprTileSink> tile_sink)
  {
    snapshot.validate();
    if (!tile_sink) {
      throw std::invalid_argument("Direct Cycles IPR requires a progressive tile sink");
    }

    SessionParams session_params;
    session_params.device = device;
    session_params.denoise_device = device;
    /* IPR publishes CPU tiles to the host instead of using a Cycles GL display driver. It is
     * headless in Cycles' display sense, but not a background/offline render. */
    session_params.headless = true;
    session_params.background = false;
    /* Like Blender's viewport, interactive IPR renders the viewport extent as one tile. The tile
     * sink then treats any tile smaller than the extent as a resolution-divider pass. */
    session_params.use_auto_tile = false;
    session_params.samples = snapshot.render.samples;
    session_params.time_limit = snapshot.render.time_limit;

    SceneParams scene_params;
    scene_params.background = false;
    scene_params.shadingsystem = SHADINGSYSTEM_SVM;

    unique_ptr<Session> candidate = make_unique<Session>(session_params, scene_params);
    if (candidate->device->have_error()) {
      throw std::runtime_error("Direct Cycles IPR device creation failed: " +
                               candidate->device->error_message());
    }
    build_scene(candidate.get(), snapshot);
    auto output_driver = make_unique<IprOutputDriver>(
        tile_sink, snapshot.render.display_aov, snapshot.render);
    IprOutputDriver *candidate_output_driver = output_driver.get();
    candidate->set_output_driver(std::move(output_driver));
    candidate->reset(session_params, buffer_params(snapshot.render));

    candidate_output_driver->begin();
    ipr_session_ = std::move(candidate);
    ipr_output_driver_ = candidate_output_driver;
    ipr_tile_sink_ = std::move(tile_sink);
    ipr_params_ = session_params;
    ipr_snapshot_ = snapshot;
    ipr_render_ = snapshot.render;
    ++ipr_generation_;
  }

  unique_ptr<Session> session_;
  MultiLayerExrOutputDriver *output_driver_ = nullptr;
  std::string output_path_;
  std::atomic_bool cancel_requested_{false};
  unique_ptr<Session> ipr_session_;
  IprOutputDriver *ipr_output_driver_ = nullptr;
  std::shared_ptr<IprTileSink> ipr_tile_sink_;
  SessionParams ipr_params_;
  HoudiniSceneSnapshot ipr_snapshot_;
  RenderSettingsSnapshot ipr_render_;
  uint64_t ipr_generation_ = 0;
};

NativeCyclesSceneSessionAdapter::NativeCyclesSceneSessionAdapter() : impl_(new Impl())
{
  ensure_cycles_runtime_initialized();
}

NativeCyclesSceneSessionAdapter::~NativeCyclesSceneSessionAdapter() = default;

std::vector<AvailableDevice> NativeCyclesSceneSessionAdapter::available_devices()
{
  /* Initialize the portable runtime before discovery and advertise only real, usable devices. */
  ensure_cycles_runtime_initialized();
  std::vector<AvailableDevice> result;
  const vector<DeviceInfo> devices = Device::available_devices(DEVICE_MASK_ALL);
  for (const DeviceInfo &device : devices) {
    if (!device.meets_driver_requirement || device.id.empty()) continue;
    if (device.type == DEVICE_HIP) {
      DeviceInfo software = device;
      software.use_hardware_raytracing = false;
      result.push_back(available_device(software));
      if (device.use_hardware_raytracing) result.push_back(available_device(device));
    }
    else if (device.type == DEVICE_CPU || device.type == DEVICE_CUDA || device.type == DEVICE_OPTIX ||
             device.type == DEVICE_METAL || device.type == DEVICE_ONEAPI) {
      result.push_back(available_device(device));
    }
  }
  return result;
}

void NativeCyclesSceneSessionAdapter::create_scene_and_session(
    const HoudiniSceneSnapshot &snapshot, const AvailableDevice &device)
{
  if (impl_->session_ || impl_->ipr_session_) {
    throw std::logic_error("Direct Cycles adapter must be reset before Session creation");
  }
  impl_->create(snapshot, find_exact_device(device));
}

void NativeCyclesSceneSessionAdapter::update_scene(const HoudiniSceneSnapshot &snapshot)
{
  if (!impl_->session_) {
    throw std::logic_error("Direct Cycles adapter has no Session to update");
  }
  const DeviceInfo device = impl_->session_->device->info;
  /* Impl::create installs its candidate only after all scene construction succeeds, so a bad
   * update leaves the currently ready Session usable. */
  impl_->create(snapshot, device);
}

void NativeCyclesSceneSessionAdapter::reset_session()
{
  if (impl_->ipr_output_driver_) {
    impl_->ipr_output_driver_->cancel();
  }
  impl_->session_.reset();
  impl_->output_driver_ = nullptr;
  impl_->output_path_.clear();
  impl_->cancel_requested_ = false;
  impl_->ipr_session_.reset();
  impl_->ipr_output_driver_ = nullptr;
  impl_->ipr_tile_sink_.reset();
  impl_->ipr_snapshot_ = {};
  impl_->ipr_render_ = {};
}

void NativeCyclesSceneSessionAdapter::render_session()
{
  if (!impl_->session_) {
    throw std::logic_error("Direct Cycles adapter has no Session to render");
  }
  impl_->cancel_requested_ = false;
  impl_->output_driver_->begin_render();
  impl_->session_->start();
}

void NativeCyclesSceneSessionAdapter::cancel_session()
{
  if (impl_->session_) {
    impl_->cancel_requested_ = true;
    impl_->session_->cancel(true);
  }
}

void NativeCyclesSceneSessionAdapter::wait_for_session()
{
  if (!impl_->session_) {
    throw std::logic_error("Direct Cycles adapter has no Session to wait for");
  }
  impl_->session_->wait();
  impl_->output_driver_->finish_render(*impl_->session_, impl_->cancel_requested_);
  if (impl_->session_->progress.get_error()) {
    throw std::runtime_error("Direct Cycles render failed: " +
                             impl_->session_->progress.get_error_message());
  }
  if (impl_->cancel_requested_) {
    return;
  }
  const bool wrote_successfully = impl_->output_driver_ &&
                                  impl_->output_driver_->wrote_successfully();
  validate_written_render_output(impl_->output_path_, wrote_successfully);
  if (!wrote_successfully) {
    return;
  }
  /* Every separate AOV layer is a promised deliverable, so each one is checked on disk the same
   * way the main file is. The first path is the main output, already validated above. */
  const std::vector<std::string> &written_paths = impl_->output_driver_->written_paths();
  for (size_t index = 1; index < written_paths.size(); ++index) {
    validate_written_render_output(written_paths[index], true);
  }
}

void NativeCyclesSceneSessionAdapter::start_ipr_session(
    const HoudiniSceneSnapshot &snapshot,
    const AvailableDevice &device,
    std::shared_ptr<IprTileSink> tile_sink)
{
  if (impl_->session_ || impl_->ipr_session_) {
    throw std::logic_error("Direct Cycles adapter must be reset before IPR Session creation");
  }
  impl_->create_ipr(snapshot, find_exact_device(device), std::move(tile_sink));
  impl_->ipr_session_->start();
}

void NativeCyclesSceneSessionAdapter::pause_ipr_session()
{
  if (!impl_->ipr_session_) {
    throw std::logic_error("Direct Cycles adapter has no IPR Session to pause");
  }
  impl_->ipr_session_->set_pause(true);
}

void NativeCyclesSceneSessionAdapter::resume_ipr_session()
{
  if (!impl_->ipr_session_) {
    throw std::logic_error("Direct Cycles adapter has no IPR Session to resume");
  }
  impl_->ipr_session_->set_pause(false);
}

IprUpdateResult NativeCyclesSceneSessionAdapter::apply_ipr_scene_update(
    const HoudiniSceneSnapshot &snapshot, const IprUpdateKind kind)
{
  if (!impl_->ipr_session_) {
    throw std::logic_error("Direct Cycles adapter has no IPR Session to update");
  }
  snapshot.validate(kind != IprUpdateKind::Device);
  if (kind == IprUpdateKind::Device) {
    return IprUpdateResult::RestartRequired;
  }
  if (kind == IprUpdateKind::Camera &&
      !testing::is_camera_only_ipr_update(impl_->ipr_snapshot_, snapshot))
  {
    return IprUpdateResult::RestartRequired;
  }
  if (kind != IprUpdateKind::Passes &&
      !same_ipr_configuration(impl_->ipr_snapshot_.render, snapshot.render)) {
    return IprUpdateResult::RestartRequired;
  }
  if (kind == IprUpdateKind::Passes) {
    if (!testing::is_live_ipr_render_settings_update(impl_->ipr_snapshot_.render,
                                                     snapshot.render)) {
      return IprUpdateResult::RestartRequired;
    }
    HoudiniSceneSnapshot effective = snapshot;
    effective.render.width = impl_->ipr_render_.width;
    effective.render.height = impl_->ipr_render_.height;
    {
      const thread_scoped_lock scene_lock(impl_->ipr_session_->scene->mutex);
      configure_scene_render_settings(
          impl_->ipr_session_->scene.get(), effective, &impl_->ipr_session_->device->info);
      impl_->ipr_session_->scene->scene_updated_while_loading_kernels = true;
    }
    impl_->ipr_params_.samples = snapshot.render.samples;
    impl_->ipr_params_.time_limit = snapshot.render.time_limit;
    impl_->ipr_session_->reset(impl_->ipr_params_, buffer_params(effective.render));
    if (impl_->ipr_render_.display_aov != effective.render.display_aov ||
        impl_->ipr_render_.use_denoise != effective.render.use_denoise)
    {
      /* Session::reset rebuilds Cycles' internal passes. The driver must also switch between
       * noisy and denoised output modes without surrendering the viewport. */
      impl_->ipr_output_driver_->begin_camera_generation(
          impl_->ipr_tile_sink_->camera_generation(), effective.render);
    }
    impl_->ipr_snapshot_ = snapshot;
    impl_->ipr_render_ = effective.render;
    return IprUpdateResult::Incremental;
  }
  const bool content_update = kind == IprUpdateKind::Object ||
                              kind == IprUpdateKind::Geometry ||
                              kind == IprUpdateKind::Material ||
                              kind == IprUpdateKind::Light;
  if (!content_update && kind != IprUpdateKind::Camera) {
    /* Device and output changes remain explicit restart boundaries. */
    return IprUpdateResult::RestartRequired;
  }

  if (content_update) {
    const bool geometry_changed =
        geometry_object_fingerprint(impl_->ipr_snapshot_) != geometry_object_fingerprint(snapshot);
    const bool materials_changed =
        material_fingerprint(impl_->ipr_snapshot_) != material_fingerprint(snapshot);
    const bool lights_changed = light_environment_fingerprint(impl_->ipr_snapshot_) !=
                                light_environment_fingerprint(snapshot);
    {
      const thread_scoped_lock scene_lock(impl_->ipr_session_->scene->mutex);
      if (materials_changed) {
        refresh_material_shaders(impl_->ipr_session_->scene.get(), snapshot);
      }
      if (geometry_changed || materials_changed) {
        rebuild_scene_geometry(impl_->ipr_session_->scene.get(), snapshot, true);
      }
      if (lights_changed) {
        rebuild_scene_lights(impl_->ipr_session_->scene.get(), snapshot);
      }
      configure_camera(impl_->ipr_session_->scene.get(), snapshot.camera, impl_->ipr_render_);
      if (direct_ipr_trace_enabled()) {
        char details[256];
        std::snprintf(details, sizeof(details),
                      "frame=%g ortho_width=%g geometry=%d materials=%d lights=%d",
                      double(snapshot.frame),
                      2.0 * impl_->ipr_session_->scene->camera->get_viewplane_right(),
                      int(geometry_changed || materials_changed), int(materials_changed), int(lights_changed));
        emit_direct_ipr_trace({0, 0, "content_applied", details});
      }
      impl_->ipr_session_->scene->scene_updated_while_loading_kernels = true;
    }
    impl_->ipr_session_->reset(impl_->ipr_params_, buffer_params(impl_->ipr_render_));
    impl_->ipr_snapshot_ = snapshot;
    return IprUpdateResult::SessionPreservingRebuild;
  }

  {
    const thread_scoped_lock scene_lock(impl_->ipr_session_->scene->mutex);
    configure_camera(impl_->ipr_session_->scene.get(), snapshot.camera, impl_->ipr_render_);
    impl_->ipr_session_->scene->scene_updated_while_loading_kernels = true;
  }
  impl_->ipr_session_->reset(impl_->ipr_params_, buffer_params(impl_->ipr_render_));
  impl_->ipr_snapshot_ = snapshot;
  return IprUpdateResult::Incremental;
}

IprUpdateResult NativeCyclesSceneSessionAdapter::apply_ipr_camera_update(
    const CameraSnapshot &camera,
    const uint64_t generation,
    const int image_width,
    const int image_height)
{
  if (!impl_->ipr_session_) {
    throw std::logic_error("Direct Cycles adapter has no IPR Session to update");
  }
  RenderSettingsSnapshot render = impl_->ipr_render_;
  render.width = image_width > 0 ? image_width : render.width;
  render.height = image_height > 0 ? image_height : render.height;
  impl_->ipr_output_driver_->invalidate_camera_generation(generation);
  const uint64_t lock_wait_started = direct_ipr_monotonic_microseconds();
  uint64_t lock_acquired = lock_wait_started;
  uint64_t lock_released = lock_wait_started;
  {
    const thread_scoped_lock scene_lock(impl_->ipr_session_->scene->mutex);
    lock_acquired = direct_ipr_monotonic_microseconds();
    configure_camera(impl_->ipr_session_->scene.get(), camera, render);
    impl_->ipr_session_->scene->scene_updated_while_loading_kernels = true;
  }
  lock_released = direct_ipr_monotonic_microseconds();
  emit_direct_ipr_trace({0,
                         generation,
                         "camera_scene_lock_wait",
                         camera.source_path.c_str(),
                         lock_acquired - lock_wait_started});
  emit_direct_ipr_trace({0,
                         generation,
                         "camera_scene_lock_hold",
                         camera.source_path.c_str(),
                         lock_released - lock_acquired});
  const uint64_t reset_started = direct_ipr_monotonic_microseconds();
  impl_->ipr_session_->reset(impl_->ipr_params_, buffer_params(render));
  emit_direct_ipr_trace({0,
                         generation,
                         "camera_session_reset",
                         camera.source_path.c_str(),
                         direct_ipr_monotonic_microseconds() - reset_started});
  impl_->ipr_output_driver_->begin_camera_generation(generation, render);
  impl_->ipr_snapshot_.camera = camera;
  impl_->ipr_render_ = render;
  return IprUpdateResult::Incremental;
}

void NativeCyclesSceneSessionAdapter::restart_ipr_session(const HoudiniSceneSnapshot &snapshot)
{
  if (!impl_->ipr_session_) {
    throw std::logic_error("Direct Cycles adapter has no IPR Session to restart");
  }
  snapshot.validate();
  const DeviceInfo device = impl_->ipr_session_->device->info;
  impl_->ipr_session_->cancel(true);
  impl_->ipr_session_->wait();
  /* Keep the retained Scene Viewer sink's ownership alive across this replacement Session.
   * IprOutputDriver::finish() leaves that ownership intact so create_ipr() can begin the next
   * generation on the same persistent viewer. Actual IPR cancel/reset paths still call
   * IprOutputDriver::cancel() and release ownership synchronously. */
  std::shared_ptr<IprTileSink> tile_sink = impl_->ipr_tile_sink_;
  HoudiniSceneSnapshot effective = snapshot;
  effective.render.width = impl_->ipr_render_.width;
  effective.render.height = impl_->ipr_render_.height;
  impl_->ipr_session_.reset();
  impl_->ipr_output_driver_ = nullptr;
  impl_->create_ipr(effective, device, std::move(tile_sink));
  impl_->ipr_snapshot_ = snapshot;
  impl_->ipr_render_ = effective.render;
  impl_->ipr_session_->start();
}

void NativeCyclesSceneSessionAdapter::cancel_ipr_session()
{
  if (!impl_->ipr_session_) {
    throw std::logic_error("Direct Cycles adapter has no IPR Session to cancel");
  }
  impl_->ipr_session_->cancel(true);
  impl_->ipr_session_->wait();
  if (impl_->ipr_output_driver_) {
    impl_->ipr_output_driver_->cancel();
  }
}

AvailableDevice NativeCyclesSceneSessionAdapter::active_device() const
{
  const Session *session = impl_->ipr_session_ ? impl_->ipr_session_.get() : impl_->session_.get();
  if (!session || !session->device) {
    throw std::logic_error("Direct Cycles adapter has no active device");
  }
  return available_device(session->device->info);
}

float NativeCyclesSceneSessionAdapter::ipr_progress_fraction() const
{
  return impl_->ipr_session_ ? static_cast<float>(impl_->ipr_session_->progress.get_progress()) :
                              0.0f;
}

std::string NativeCyclesSceneSessionAdapter::ipr_status_text() const
{
  if (!impl_->ipr_session_) {
    return {};
  }
  string status;
  string substatus;
  impl_->ipr_session_->progress.get_status(status, substatus);
  return substatus.empty() ? status : status + ": " + substatus;
}

std::string NativeCyclesSceneSessionAdapter::ipr_error_text() const
{
  return impl_->ipr_session_ && impl_->ipr_session_->progress.get_error() ?
             impl_->ipr_session_->progress.get_error_message() :
             std::string();
}

uint64_t NativeCyclesSceneSessionAdapter::ipr_session_identity() const
{
  return impl_->ipr_session_ ? impl_->ipr_generation_ : 0;
}

float NativeCyclesSceneSessionAdapter::progress_fraction() const
{
  return impl_->session_ ? static_cast<float>(impl_->session_->progress.get_progress()) : 0.0f;
}

std::string NativeCyclesSceneSessionAdapter::status_text() const
{
  if (!impl_->session_) {
    return {};
  }
  string status;
  string substatus;
  impl_->session_->progress.get_status(status, substatus);
  if (!substatus.empty()) {
    status += ": " + substatus;
  }
  return status;
}

bool NativeCyclesSceneSessionAdapter::has_error() const
{
  return impl_->session_ && impl_->session_->progress.get_error();
}

bool NativeCyclesSceneSessionAdapter::is_rendering() const
{
  return impl_->session_ && impl_->session_->is_session_thread_rendering();
}

std::vector<AvailableDevice> enumerate_cycles_gpu_devices()
{
  return NativeCyclesSceneSessionAdapter::available_devices();
}

std::unique_ptr<CyclesSceneSessionAdapter> make_cycles_scene_session_adapter()
{
  return std::make_unique<NativeCyclesSceneSessionAdapter>();
}

}  // namespace ccl::houdini
