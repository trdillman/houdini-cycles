/* SPDX-FileCopyrightText: 2026 Devanshu Tak
 * SPDX-License-Identifier: Apache-2.0 */

/* Geometry-light normalization adapted from hcycles-cycles
 * 8f2b049e38bd703d75c3b214f71c2d7c955f6026. */
#include "geometry_light.h"
#include "light_color_space.h"
#include "light_filter.h"
#include "light_graph_support.h"
#include "light_triangulate.h"
#include "lpe_tags.h"
#include "material.h"
#include "session.h"
#include "scene_sync_recovery.h"
#include "session/session.h"
#include "kernel/svm/math_util.h"
#include "scene/scene.h"
#include "scene/geometry.h"
#include "scene/mesh.h"
#include "scene/object.h"
#include "scene/shader.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include <pxr/imaging/hd/light.h>
#include <pxr/imaging/hd/lightSchema.h>
#include <pxr/imaging/hd/meshSchema.h>
#include <pxr/imaging/hd/meshTopologySchema.h>
#include <algorithm>
#include <exception>
#include <set>
#include <unordered_map>
#include <unordered_set>

HDCYCLES_NAMESPACE_OPEN_SCOPE
namespace {
float WorldArea(const Geometry *geom, const Transform &tfm, const HdContainerDataSourceHandle &primDs)
{
  if (!geom->is_mesh()) {
    return 0.0f;
  }
  const Mesh *mesh = static_cast<const Mesh *>(geom);
  /* Subdivision meshes have their cage positions in the subd attributes, the triangles and their
   * positions only exist after tessellation. */
  const bool subdivision = mesh->get_num_subd_faces() > 0;
  const Attribute *attr_P = (subdivision ? mesh->subd_attributes : mesh->attributes)
                                .find(ATTR_STD_POSITION);
  if (!attr_P) {
    return 0.0f;
  }
  const packed_float3 *verts = attr_P->data<packed_float3>();
  const size_t numVerts = verts ? size_t(attr_P->size) : 0;
  const auto point = [&](const int i) { return transform_point(&tfm, float3(verts[i])); };
  const auto triangleArea = [&](const int a, const int b, const int c) {
    if (a < 0 || b < 0 || c < 0 || size_t(std::max({a, b, c})) >= numVerts) {
      return 0.0f;
    }
    const float3 pa = point(a);
    return 0.5f * len(cross(point(b) - pa, point(c) - pa));
  };
  float area = 0.0f;
  /* Hole faces and the faces of the control cage are not triangles yet. */
  const auto addPolygon = [&](const int *corners, const int count) {
    if (std::any_of(
            corners, corners + count, [&](const int i) { return i < 0 || size_t(i) >= numVerts; }))
    {
      return;
    }
    const std::vector<int> triangles = triangulate_polygon(verts, corners, count);
    for (size_t i = 0; i < triangles.size(); i += 3) {
      area += triangleArea(
          corners[triangles[i]], corners[triangles[i + 1]], corners[triangles[i + 2]]);
    }
    if (triangles.empty()) {
      for (int c = 2; c < count; ++c) {
        area += triangleArea(corners[0], corners[c - 1], corners[c]);
      }
    }
  };
  if (!subdivision) {
    const array<int> &triangles = mesh->get_triangles();
    for (size_t i = 0; i + 2 < triangles.size(); i += 3) {
      area += triangleArea(triangles[i], triangles[i + 1], triangles[i + 2]);
    }
    /* The triangulation left the hole faces out: add them (the points are the mesh vertices). */
    const HdMeshTopologySchema topo = HdMeshSchema::GetFromParent(primDs).GetTopology();
    const auto holesDs = topo.GetHoleIndices();
    const VtIntArray holes = holesDs ? holesDs->GetTypedValue(0.0f) : VtIntArray();
    if (holes.empty() || !topo.GetFaceVertexCounts() || !topo.GetFaceVertexIndices()) {
      return area;
    }
    const VtIntArray counts = topo.GetFaceVertexCounts()->GetTypedValue(0.0f);
    const VtIntArray indices = topo.GetFaceVertexIndices()->GetTypedValue(0.0f);
    std::vector<size_t> start(counts.size() + 1, 0);
    for (size_t f = 0; f < counts.size(); ++f) {
      start[f + 1] = start[f] + std::max(0, counts[f]);
    }
    if (start.back() > indices.size()) {
      return area;
    }
    for (const int f : holes) {
      if (f < 0 || size_t(f) >= counts.size()) {
        continue;
      }
      addPolygon(indices.cdata() + start[f], std::max(0, counts[f]));
    }
    return area;
  }
  /* The control cage of subdivision meshes. Hole faces count too: Karma normalizes by
   * the area with the holes, so a hole does not brighten the rest of the light. */
  const array<int> &corners = mesh->get_subd_face_corners();
  for (size_t f = 0; f < mesh->get_num_subd_faces(); ++f) {
    const Mesh::SubdFace face = mesh->get_subd_face(f);
    addPolygon(corners.data() + face.start_corner, face.num_corners);
  }
  return area;
}

ShaderNode *CloneLightAov(ShaderNode *source, ShaderGraph *graph,
                          std::unordered_map<ShaderNode *, ShaderNode *> &clones)
{
  if (const auto it = clones.find(source); it != clones.end()) return it->second;
  ShaderNode *copy = source->clone(graph);
  clones[source] = copy;
  for (ShaderInput *input : source->inputs) {
    if (input->link) {
      ShaderNode *upstream = CloneLightAov(input->link->parent, graph, clones);
      graph->connect(upstream->output(input->link->name()), copy->input(input->name()));
    }
  }
  return copy;
}
}

void GeometryLight::Sync(HdCyclesSession *session, Scene *scene, HdSceneDelegate *delegate,
                          const SdfPath &id, const HdContainerDataSourceHandle &prim,
                          Geometry *geometry, const std::vector<Object *> &instances)
{
  session->sceneSyncErrors.Clear(id.GetString());
  auto originalShaders = geometry->get_used_shaders();
  try {
    SyncImpl(session, scene, delegate, id, prim, geometry, instances);
  }
  catch (const std::exception &exception) {
    // Geometry Sync owns SceneLock throughout this call. Restore the source
    // bindings captured before filter construction, never a partial graph.
    geometry->set_used_shaders(originalShaders);
    geometry->tag_update(scene, false);
    if (_shader) {
      _shader->set_graph(make_unique<ShaderGraph>());
      _shader->tag_update(scene);
    }
    const std::string message = "Geometry light " + id.GetString() + ": " + exception.what();
    hdcycles::RecordSceneSyncFailure(session->sceneSyncErrors, id.GetString(),
                                    session->session->progress, message);
    TF_RUNTIME_ERROR("HDCYCLES_MATERIAL_REJECTED %s", message.c_str());
  }
}

void GeometryLight::SyncImpl(HdCyclesSession *session, Scene *scene, HdSceneDelegate *delegate,
                              const SdfPath &id, const HdContainerDataSourceHandle &prim,
                              Geometry *geometry, const std::vector<Object *> &instances)
{
  auto light = HdLightSchema::GetFromParent(prim).GetContainer();
  if (light) {
    const auto child = GetLightPrim(delegate, id.AppendChild(TfToken("__cyclesGeometryLight")));
    const auto linked = HdLightSchema::GetFromParent(child.dataSource).GetContainer();
    light = SceneLinearLight(linked ? child.dataSource : prim, linked ? linked : light);
  }
  const bool isLight = light != nullptr;
  const auto flag = delegate->Get(id, TfToken("cycles:object:is_geometry_light"));
  const bool explicitLight = flag.GetWithDefault(false) ||
      delegate->Get(id, TfToken("cycles_is_geometry_light")).GetWithDefault(false);
  const auto shadow = GetLightTypedValue<GfVec3f>(light, HdLightTokens->shadowColor, GfVec3f(0));
  const float3 shadowColor = GetLightTypedValue<bool>(light, HdLightTokens->shadowEnable, true) ?
      max(make_float3(shadow[0], shadow[1], shadow[2]), zero_float3()) : one_float3();
  for (Object *object : instances) {
    object->set_is_geometry_light(isLight || explicitLight);
    if (isLight || _isLight) object->set_shadow_color(isLight ? shadowColor : zero_float3());
    object->tag_update(scene);
  }
  HdCyclesLightFilters filters;
  filters.Sync(session, delegate, id, HdPrimTypeTokens->meshLight, light);
  const float diffuse = isLight ? max(0.0f, GetLightTypedValue<float>(
      light, TfToken("diffuse"), 1) * filters.ApplyMultiplier(TfToken("diffuse"), 1)) : 1.0f;
  const float specular = isLight ? max(0.0f, GetLightTypedValue<float>(
      light, TfToken("specular"), 1) * filters.ApplyMultiplier(TfToken("specular"), 1)) : 1.0f;
  for (Object *object : instances) {
    object->set_light_diffuse_factor(diffuse);
    object->set_light_specular_factor(specular);
    object->tag_update(scene);
  }
  if (isLight) {
    session->lightLinks.SetLightLinks(scene, id.GetString(), instances,
        GetLightTypedValue<TfToken>(light, HdTokens->lightLink),
        GetLightTypedValue<TfToken>(light, HdTokens->shadowLink));
  }
  else if (_isLight) {
    session->lightLinks.RemoveLight(scene, id.GetString());
  }
  const auto sourceShaders = geometry->get_used_shaders();
  const bool hasMaterial = std::any_of(sourceShaders.begin(), sourceShaders.end(), [&](Node *node) {
    return node && node != scene->default_surface && node != _shader;
  });
  const auto mode = GetLightTypedValue<TfToken>(light, HdTokens->materialSyncMode);
  const bool emit = isLight && !geometry->is_volume() &&
                    (!hasMaterial || mode == TfToken("noMaterialResponse"));
  if (emit) {
    const auto color = GetLightTypedValue<GfVec3f>(light, HdLightTokens->color, GfVec3f(1));
    float3 radiance = make_float3(color[0], color[1], color[2]) *
        GetLightTypedValue<float>(light, HdLightTokens->intensity, 1) *
        exp2f(GetLightTypedValue<float>(light, HdLightTokens->exposure, 0));
    if (GetLightTypedValue<bool>(light, HdLightTokens->enableColorTemperature, false)) {
      radiance *= max(scene->shader_manager->rec709_to_scene_linear(svm_math_blackbody_color_rec709(
          GetLightTypedValue<float>(light, HdLightTokens->colorTemperature, 6500))), zero_float3());
    }
    if (GetLightTypedValue<bool>(light, HdLightTokens->normalize, false)) {
      const float area = WorldArea(geometry,
          instances.empty() || geometry->transform_applied ? transform_identity() : instances[0]->get_tfm(),
          prim);
      if (area > 0) radiance /= area;
    }
    radiance = filters.ApplyColor(radiance);
    if (!_shader) {
      _shader = scene->create_node<Shader>();
      _shader->name = ustring(id.GetString() + ":geometry_light");
    }
    auto graph = make_unique<ShaderGraph>();
    auto *emission = graph->create_node<EmissionNode>();
    emission->set_color(radiance);
    graph->connect(emission->output("Emission"), graph->output()->input("Surface"));
    const bool spatial = filters.BuildNodes(graph.get(), emission, light);
    std::unordered_map<ShaderNode *, ShaderNode *> clones;
    std::set<ustring> written;
    for (Node *node : sourceShaders) {
      const auto *shader = static_cast<Shader *>(node);
      if (!shader || !shader->graph || shader == _shader) continue;
      for (ShaderNode *writer : shader->graph->nodes) {
        if (writer->special_type == SHADER_SPECIAL_TYPE_OUTPUT_AOV &&
            written.insert(static_cast<OutputAOVNode *>(writer)->get_name()).second) {
          CloneLightAov(writer, graph.get(), clones);
        }
      }
    }
    for (const char *name : {"instanceId", "elementId"}) {
      if (!written.insert(ustring(name)).second) continue;
      auto *writer = graph->create_node<OutputAOVNode>();
      writer->set_name(ustring(name));
      auto *attribute = graph->create_node<AttributeNode>();
      attribute->set_attribute(ustring(name));
      graph->connect(attribute->output("Fac"), writer->input("Value"));
    }
    const bool mis = GetLightTypedValue<bool>(light, TfToken("inputs:cycles:light:use_mis"),
        GetLightTypedValue<bool>(light, TfToken("cycles:light:use_mis"), true));
    _shader->set_emission_sampling_method(mis ? EMISSION_SAMPLING_AUTO : EMISSION_SAMPLING_NONE);
    FinalizeHdCyclesShaderTextures(scene, graph.get(), id);
    _shader->set_graph(std::move(graph));
    _shader->has_surface_spatial_varying = spatial;
    _shader->tag_update(scene);
    _shader->tag_used(scene);
    array<Node *> shaders(std::max<size_t>(1, sourceShaders.size()));
    for (size_t i = 0; i < shaders.size(); ++i) shaders[i] = _shader;
    geometry->set_used_shaders(shaders);
    geometry->tag_update(scene, false);
    session->TagSceneContentChanged();
  }
  else if (isLight && !filters.IsEmpty()) {
    TF_WARN("Geometry light %s: light filters require No Material Response", id.GetText());
  }
  const VtValue objectTags = GeometryLpeTagValue(delegate, id);
  const auto group = GetLightTypedValue<std::string>(light, TfToken("inputs:cycles:light:lightgroup"),
      GetLightTypedValue<std::string>(light, TfToken("cycles:light:lightgroup")));
  const auto tag = GetKarmaLightValue<std::string>(light, TfToken("inputs:karma:light:lpetag"));
  for (size_t i = 0; i < instances.size(); ++i) {
    std::string selected = LpeTagString(objectTags, i);
    if (isLight && !group.empty()) selected = group;
    else if (isLight && selected.empty()) selected = tag;
    instances[i]->set_lightgroup(ustring(selected));
  }
  if (_isLight != isLight) session->TagSceneContentChanged();
  _isLight = isLight;
}

void GeometryLight::Finalize(HdCyclesSession *session, Scene *scene, const SdfPath &id)
{
  session->sceneSyncErrors.Clear(id.GetString());
  session->lightLinks.RemoveLight(scene, id.GetString());
  // Scene owns generated shaders, as it owns the default analytic-light shaders.
  _shader = nullptr;
  _isLight = false;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
