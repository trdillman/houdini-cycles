/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-License-Identifier: Apache-2.0 */

/* Ported from hcycles-cycles 8f2b049e38bd703d75c3b214f71c2d7c955f6026.
 * Changes: standalone bounded light-graph support; USD diagnostics. */
#include "light_graph_support.h"
#include "scene/shader_nodes.h"
#include "scene/shader_graph.h"
#include "util/md5.h"
#include <pxr/base/tf/diagnostic.h>
#include <pxr/base/gf/math.h>
#include <pxr/base/tf/stringUtils.h>
#include <pxr/base/vt/types.h>
#include <pxr/imaging/hd/renderIndex.h>
#include <pxr/imaging/hd/instancer.h>
#include <pxr/imaging/hd/tokens.h>
#include <pxr/imaging/hd/sceneDelegate.h>
#include <pxr/usd/ar/asset.h>
#include <pxr/usd/ar/packageUtils.h>
#include <pxr/usd/ar/resolvedPath.h>
#include <pxr/usd/ar/resolver.h>
#include <OpenImageIO/filesystem.h>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <unordered_map>
#include <unordered_set>

HDCYCLES_NAMESPACE_OPEN_SCOPE

SdfPathVector LightFilterPaths(const HdContainerDataSourceHandle &light)
{
  const auto source = light ? HdSampledDataSource::Cast(light->Get(HdTokens->filters)) : nullptr;
  const VtValue value = source ? source->GetValue(0.0f) : VtValue();
  if (value.IsHolding<SdfPathVector>()) {
    return value.UncheckedGet<SdfPathVector>();
  }
  if (value.IsHolding<VtArray<SdfPath>>()) {
    const auto &paths = value.UncheckedGet<VtArray<SdfPath>>();
    return SdfPathVector(paths.begin(), paths.end());
  }
  return {};
}

std::vector<VtArray<TfToken>> ComputeLightInstanceCategories(HdSceneDelegate *delegate,
                                                            const SdfPath &instancer,
                                                            const SdfPath &prototype)
{
  if (instancer.IsEmpty()) {
    return {VtArray<TfToken>()};
  }
  const VtIntArray indices = delegate->GetInstanceIndices(instancer, prototype);
  const auto perInstance = delegate->GetInstanceCategories(instancer);
  const auto own = delegate->GetCategories(instancer);
  std::vector<VtArray<TfToken>> local;
  for (const int index : indices) {
    VtArray<TfToken> categories = own;
    if (index >= 0 && size_t(index) < perInstance.size()) {
      for (const TfToken &category : perInstance[index]) categories.push_back(category);
    }
    local.push_back(std::move(categories));
  }
  const HdInstancer *node = delegate->GetRenderIndex().GetInstancer(instancer);
  const SdfPath parent = node ? node->GetParentId() : SdfPath();
  if (parent.IsEmpty()) {
    return local;
  }
  std::vector<VtArray<TfToken>> result;
  /* Same parent-major ordering as ComputeInstanceTransforms. */
  for (const auto &outer : ComputeLightInstanceCategories(delegate, parent, instancer)) {
    for (const auto &inner : local) {
      VtArray<TfToken> categories = outer;
      for (const TfToken &category : inner) categories.push_back(category);
      result.push_back(std::move(categories));
    }
  }
  return result;
}

void LightGraphWarning(const std::string &message, const std::string &key)
{
  (void)key;
  TF_WARN("%s", message.c_str());
}

HdSceneIndexPrim GetLightPrim(HdSceneDelegate *delegate, const SdfPath &id)
{
  const HdSceneIndexBaseRefPtr sceneIndex =
      delegate ? delegate->GetRenderIndex().GetTerminalSceneIndex() : nullptr;
  return sceneIndex ? sceneIndex->GetPrim(id) : HdSceneIndexPrim();
}

ShaderNode *AddKarmaLightAOV(ShaderGraph *graph, const std::string &name)
{
  for (ShaderNode *node : graph->nodes) {
    if (node->type->name == "aov_output" &&
        static_cast<OutputAOVNode *>(node)->get_name() == name) {
      return nullptr;
    }
  }
  OutputAOVNode *node = graph->create_node<OutputAOVNode>();
  node->set_name(ustring(name));
  return node;
}

ShaderOutput *AddKarmaLightFaceValue(ShaderGraph *graph, const std::string &name)
{
  AttributeNode *attribute = graph->create_node<AttributeNode>();
  if (name != "ray:hituv") {
    attribute->set_attribute(ustring("hdcycles:face_index"));
    return attribute->output("Fac");
  }
  attribute->set_attribute(ustring("hdcycles:hituv"));
  HairInfoNode *hair = graph->create_node<HairInfoNode>();
  CombineXYZNode *curve = graph->create_node<CombineXYZNode>();
  graph->connect(hair->output("Intercept"), curve->input("Y"));
  VectorMathNode *add = graph->create_node<VectorMathNode>();
  add->set_math_type(NODE_VECTOR_MATH_ADD);
  graph->connect(attribute->output("Vector"), add->input("Vector1"));
  graph->connect(curve->output("Vector"), add->input("Vector2"));
  return add->output("Vector");
}

/* Write the packaged file at path to destination, unless it is there already. Other threads and
 * processes may write the same file: write a file of our own, then move it. */
static bool ExtractPackagedFile(const std::string &path, const std::filesystem::path &destination)
{
  std::error_code ec;
  if (std::filesystem::exists(destination, ec)) {
    return true;
  }
  /* No ArResolverContextBinder: the context only affects Resolve, OpenAsset reads an already
   * resolved path (ArResolver::OpenAsset, ArPackageResolver::OpenAsset take no context); the
   * outer package opens through the primary resolver, the inner file through the usdz one. */
  const std::shared_ptr<ArAsset> asset = ArGetResolver().OpenAsset(ArResolvedPath(path));
  const std::shared_ptr<const char> buffer = asset ? asset->GetBuffer() : nullptr;
  if (!buffer) {
    return false;
  }
  std::filesystem::create_directories(destination.parent_path(), ec);
  const std::filesystem::path temporary = OIIO::Filesystem::unique_path(
      destination.string() + ".%%%%%%%%.tmp");
  /* Closed and checked before the move: a short write (disk full) must not become the copy. */
  std::ofstream file(temporary, std::ios::binary);
  file.write(buffer.get(), std::streamsize(asset->GetSize()));
  file.close();
  if (!file) {
    std::filesystem::remove(temporary, ec);
    return false;
  }
  std::filesystem::rename(temporary, destination, ec);
  if (ec) {
    std::filesystem::remove(temporary, ec);
    return std::filesystem::exists(destination, ec);
  }
  return true;
}

/* Copies rather than an ImageLoader reading through the resolver: Cycles' OIIO loader then
 * handles these files like any other (color space, UDIM tiles, texture cache, IES and gobo files
 * read by name), and houdini_image.cpp converts the .rat files of a package the same way (from
 * the copy, to its own hdCycles_houdini_images directory). Reload Textures reaches this through
 * HdCyclesMaterial::ResolveTextures on every shader, which copies a changed package again. */
std::string ResolveLightPackagedFile(const std::string &filename)
{
  /* Source of each copy, so that resolving a copy again (Reload Textures) copies a changed
   * package again; also skips probing the tiles of a pattern again. Copies that failed, so that
   * every sync does not open the package again (and warn), until the package changes. */
  static std::mutex mutex;
  static std::unordered_map<std::string, std::string> sources;
  static std::unordered_set<std::string> failed;
  std::string source = filename;
  {
    const std::lock_guard<std::mutex> lock(mutex);
    if (const auto it = sources.find(filename); it != sources.end()) {
      source = it->second;
    }
  }
  if (!ArIsPackageRelativePath(source)) {
    return filename;
  }

  /* Named by the path and the outermost package's size and time, so a changed package is copied
   * again. */
  const std::filesystem::path package(ArSplitPackageRelativePathOuter(source).first);
  std::error_code ec;
  const auto size = std::filesystem::file_size(package, ec);
  const auto mtime = std::filesystem::last_write_time(package, ec).time_since_epoch().count();
  MD5Hash md5;
  md5.append(source + "|" + std::to_string(size) + "|" + std::to_string(mtime));
  const std::filesystem::path temp = std::filesystem::temp_directory_path(ec);
  if (ec || temp.empty()) {
    TF_WARN("No temporary directory to copy %s from its package to", source.c_str());
    return filename;
  }
  const std::filesystem::path directory = temp / "hdcycles_usdz" / md5.get_hex();
  const std::string name =
      std::filesystem::path(ArSplitPackageRelativePathInner(source).second).filename().string();
  const std::string resolved = (directory / name).string();
  const bool udim = name.find("<UDIM>") != std::string::npos;
  const std::string token = udim ? "<UDIM>" : "<UVTILE>";
  const bool tiles = udim || name.find(token) != std::string::npos;
  {
    const std::lock_guard<std::mutex> lock(mutex);
    if (failed.count(resolved)) {
      return filename;
    }
    /* Copied before and still there (a pattern: its directory), else copied again. */
    if (sources.count(resolved) && std::filesystem::exists(tiles ? directory : resolved, ec)) {
      return resolved;
    }
  }

  bool found = false;
  if (tiles) {
    /* The token of the innermost file name is the last one of the path.
     * shortcut: probes tiles 1001-1100 (u1-u10, v1-v10) like UsdImaging's UDIM resolve, list the
     * package's files when a scene has more. */
    const size_t inPath = source.rfind(token);
    const size_t inName = name.find(token);
    for (int i = 0; i < 100; i++) {
      const std::string tile = udim ? std::to_string(1001 + i) :
                                      "u" + std::to_string(i % 10 + 1) + "_v" +
                                          std::to_string(i / 10 + 1);
      const std::string tileSource = std::string(source).replace(inPath, token.size(), tile);
      const std::string tileName = std::string(name).replace(inName, token.size(), tile);
      found |= ExtractPackagedFile(tileSource, directory / tileName);
    }
  }
  else {
    found = ExtractPackagedFile(source, directory / name);
  }
  const std::lock_guard<std::mutex> lock(mutex);
  if (!found) {
    TF_WARN("Could not read %s from its package to %s",
            source.c_str(),
            directory.string().c_str());
    failed.insert(resolved);
    return filename;
  }
  sources[resolved] = source;
  return resolved;
}

LightProjection BuildLightProjectionNodes(ShaderGraph *graph,
                                          const float halfAngleDeg,
                                          const float uscale,
                                          const float vscale,
                                          const float uoffset,
                                          const float voffset,
                                          ShaderOutput *local)
{
  if (!local) {
    /* The shading point: a light shader is evaluated at the light, from the shading point along
     * Incoming at the ray length. */
    GeometryNode *geometry = graph->create_node<GeometryNode>();
    LightPathNode *lightPath = graph->create_node<LightPathNode>();
    VectorMathNode *receiver = graph->create_node<VectorMathNode>();
    receiver->set_math_type(NODE_VECTOR_MATH_MULTIPLY_ADD);
    graph->connect(geometry->output("Incoming"), receiver->input("Vector1"));
    graph->connect(lightPath->output("Ray Length"), receiver->input("Vector2"));
    graph->connect(geometry->output("Position"), receiver->input("Vector3"));

    VectorTransformNode *object = graph->create_node<VectorTransformNode>();
    object->set_transform_type(NODE_VECTOR_TRANSFORM_TYPE_POINT);
    object->set_convert_from(NODE_VECTOR_TRANSFORM_CONVERT_SPACE_WORLD);
    object->set_convert_to(NODE_VECTOR_TRANSFORM_CONVERT_SPACE_OBJECT);
    graph->connect(receiver->output("Vector"), object->input("Vector"));
    local = object->output("Vector");
  }

  SeparateXYZNode *separate = graph->create_node<SeparateXYZNode>();
  graph->connect(local, separate->input("Vector"));

  /* The light emits along -Z. */
  MathNode *depth = graph->create_node<MathNode>();
  depth->set_math_type(NODE_MATH_MULTIPLY);
  depth->set_value2(-1.0f);
  graph->connect(separate->output("Z"), depth->input("Value1"));

  MathNode *valid = graph->create_node<MathNode>();
  valid->set_math_type(NODE_MATH_GREATER_THAN);
  valid->set_value2(0.0f);
  graph->connect(depth->output("Value"), valid->input("Value1"));

  /* The image spans the tangent of the half angle times the scale, around 0.5 moved by minus the
   * offset over the scale (Karma: uscale 2, uoffset 0.25 centers u 0.375).
   * shortcut: measured at one scale, the alternative of minus half the offset whatever the scale
   * gives the same there; verify with another scale. */
  const float tanHalf = tanf(GfDegreesToRadians(clamp(halfAngleDeg, 0.01f, 89.9f)));
  CombineXYZNode *uv = graph->create_node<CombineXYZNode>();
  uv->set_z(0.0f);
  const auto axis = [&](const char *name, const float scale, const float offset) {
    MathNode *ratio = graph->create_node<MathNode>();
    ratio->set_math_type(NODE_MATH_DIVIDE);
    graph->connect(separate->output(name), ratio->input("Value1"));
    graph->connect(depth->output("Value"), ratio->input("Value2"));

    MathNode *coordinate = graph->create_node<MathNode>();
    coordinate->set_math_type(NODE_MATH_MULTIPLY_ADD);
    coordinate->set_value2(scale != 0.0f ? 0.5f / (tanHalf * scale) : 0.0f);
    coordinate->set_value3(scale != 0.0f ? 0.5f - offset / scale : 0.5f);
    graph->connect(ratio->output("Value"), coordinate->input("Value1"));
    graph->connect(coordinate->output("Value"), uv->input(name));
  };
  axis("X", uscale, uoffset);
  axis("Y", vscale, voffset);

  /* z is the distance from the light, as in Karma. */
  VectorMathNode *distance = graph->create_node<VectorMathNode>();
  distance->set_math_type(NODE_VECTOR_MATH_LENGTH);
  graph->connect(local, distance->input("Vector1"));

  return {uv->output("Vector"), distance->output("Value"), valid->output("Value")};
}

unsigned int KarmaTraceSetBits(const VtValue &names)
{
  std::vector<std::string> lists;
  if (names.IsHolding<std::string>()) {
    lists.push_back(names.UncheckedGet<std::string>());
  }
  else if (names.IsHolding<TfToken>()) {
    lists.push_back(names.UncheckedGet<TfToken>().GetString());
  }
  else if (names.IsHolding<VtStringArray>()) {
    lists.assign(names.UncheckedGet<VtStringArray>().begin(),
                 names.UncheckedGet<VtStringArray>().end());
  }
  else if (names.IsHolding<VtTokenArray>()) {
    for (const TfToken &list : names.UncheckedGet<VtTokenArray>()) {
      lists.push_back(list.GetString());
    }
  }

  /* Material and rprim syncs run in parallel. The bits of a name stay the same for the process,
   * so shaders and objects agree whatever syncs first.
   * shortcut: names are never freed, 31 for the process; free them per session if users run out. */
  static std::mutex mutex;
  static std::unordered_map<std::string, unsigned int> bits;
  unsigned int mask = 0;
  for (const std::string &list : lists) {
    for (const std::string &name : TfStringTokenize(list, " \t,")) {
      if (name == "*") {
        continue;
      }
      const std::lock_guard lock(mutex);
      auto it = bits.find(name);
      if (it == bits.end()) {
        if (bits.size() >= 31) {
          LightGraphWarning("More than 31 Karma trace sets: " + name + " and later sets are ignored",
                          "karma trace sets");
          continue;
        }
        it = bits.emplace(name, 1u << bits.size()).first;
      }
      mask |= it->second;
    }
  }
  return mask;
}

/* shortcut: bezier and hermite are evaluated as catmull-rom, bspline as a uniform cubic B-spline
 * of the values at linear positions (through the end keys), monotonecubic with PCHIP tangents;
 * evaluate each like Houdini if the shapes need to match. */
std::vector<float> SampleRamp(std::vector<float> positions,
                              const std::vector<float> &values,
                              const int channels,
                              const std::vector<std::string> &bases)
{
  const ptrdiff_t count = channels > 0 ? ptrdiff_t(values.size()) / channels : 0;
  std::vector<float> table(size_t(RAMP_TABLE_SIZE) * size_t(std::max(channels, 0)), 0.0f);
  if (count == 0) {
    return table;
  }
  if (positions.size() != size_t(count)) {
    positions.resize(count);
    for (ptrdiff_t i = 0; i < count; ++i) {
      positions[i] = count > 1 ? float(i) / float(count - 1) : 0.0f;
    }
  }
  /* Keys sorted by position. */
  std::vector<size_t> keys(count);
  for (ptrdiff_t i = 0; i < count; ++i) {
    keys[i] = size_t(i);
  }
  std::stable_sort(keys.begin(), keys.end(), [&](const size_t a, const size_t b) {
    return positions[a] < positions[b];
  });
  const auto key = [&](const ptrdiff_t k) { return keys[std::clamp<ptrdiff_t>(k, 0, count - 1)]; };
  const auto pos = [&](const ptrdiff_t k) { return positions[key(k)]; };
  const auto value = [&](const ptrdiff_t k, const int c) { return values[key(k) * channels + c]; };
  const auto secant = [&](const ptrdiff_t k, const int c) {
    const float h = pos(k + 1) - pos(k);
    return h > 0.0f ? (value(k + 1, c) - value(k, c)) / h : 0.0f;
  };
  /* Monotone tangent at key k: the weighted harmonic mean of its secants, 0 at extrema. */
  const auto tangent = [&](const ptrdiff_t k, const int c) {
    if (k <= 0 || k >= count - 1) {
      return secant(k <= 0 ? 0 : count - 2, c);
    }
    const float d0 = secant(k - 1, c), d1 = secant(k, c);
    if (d0 * d1 <= 0.0f) {
      return 0.0f;
    }
    const float h0 = pos(k) - pos(k - 1), h1 = pos(k + 1) - pos(k);
    const float w0 = 2.0f * h1 + h0, w1 = h1 + 2.0f * h0;
    return (w0 + w1) / (w0 / d0 + w1 / d1);
  };

  for (int i = 0; i < RAMP_TABLE_SIZE; ++i) {
    const float x = float(i) / float(RAMP_TABLE_SIZE - 1);
    /* Last key at or before x. */
    ptrdiff_t k = 0;
    while (k + 1 < count && pos(k + 1) <= x) {
      ++k;
    }
    const float x0 = pos(k), x1 = pos(k + 1);
    const float t = x1 > x0 ? (x - x0) / (x1 - x0) : 0.0f;
    const std::string &basis = size_t(key(k)) < bases.size() ? bases[key(k)] : "linear";
    for (int c = 0; c < channels; ++c) {
      float &out = table[size_t(i) * channels + c];
      if (x <= pos(0) || k + 1 >= count || basis == "constant") {
        out = value(x <= pos(0) ? 0 : k, c);
        continue;
      }
      const float p0 = value(k - 1, c), p1 = value(k, c), p2 = value(k + 1, c),
                  p3 = value(k + 2, c);
      const float t2 = t * t, t3 = t2 * t;
      if (basis == "linear") {
        out = p1 + (p2 - p1) * t;
      }
      else if (basis == "monotonecubic") {
        const float h = x1 - x0;
        out = (2.0f * t3 - 3.0f * t2 + 1.0f) * p1 + (t3 - 2.0f * t2 + t) * h * tangent(k, c) +
              (3.0f * t2 - 2.0f * t3) * p2 + (t3 - t2) * h * tangent(k + 1, c);
      }
      else if (basis == "bspline") {
        /* Phantom end keys reflected about the end values, so the curve reaches them as Houdini's
         * (VEX spline(): end points of multiplicity 3); inner keys are approximated. */
        const float q0 = k > 0 ? p0 : 2.0f * p1 - p2;
        const float q3 = k + 2 < count ? p3 : 2.0f * p2 - p1;
        out = ((1.0f - t) * (1.0f - t) * (1.0f - t) * q0 +
               (3.0f * t3 - 6.0f * t2 + 4.0f) * p1 + (3.0f * (t2 - t3) + 3.0f * t + 1.0f) * p2 +
               t3 * q3) /
              6.0f;
      }
      else {
        out = 0.5f * (2.0f * p1 + (p2 - p0) * t + (2.0f * p0 - 5.0f * p1 + 4.0f * p2 - p3) * t2 +
                      (3.0f * p1 - p0 - 3.0f * p2 + p3) * t3);
      }
    }
  }
  return table;
}


HDCYCLES_NAMESPACE_CLOSE_SCOPE
