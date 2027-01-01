/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "mesh.h"
#include "attribute.h"
#include "mesh_face_values.h"
#include "geometry.inl"
#include "scene/mesh.h"
#include "scene/shader.h"

#include <pxr/base/gf/vec2f.h>
#include <pxr/imaging/hd/extComputationUtils.h>
#include <pxr/imaging/hd/primvarsSchema.h>
#include <pxr/imaging/hd/renderIndex.h>
#include <pxr/imaging/hd/sceneIndex.h>

#include <algorithm>
#include <cstdio>
#include <cstdlib>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

constexpr unsigned int kMeshMotionSteps = 3;

bool MeshMotionDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_MESH_MOTION_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

bool PointsDiffer(const VtVec3fArray &a, const VtVec3fArray &b)
{
  return a.size() != b.size() || !std::equal(a.begin(), a.end(), b.begin());
}

void ResetMeshMotion(Mesh *mesh)
{
  for (AttributeSet *attributes : {&mesh->attributes, &mesh->subd_attributes}) {
    for (const auto standard : {ATTR_STD_POSITION, ATTR_STD_VERTEX_NORMAL, ATTR_STD_CORNER_NORMAL}) {
      if (Attribute *attribute = attributes->find(standard)) {
        attribute->remove_motion();
      }
    }
  }
  mesh->set_motion_steps(1);
  mesh->set_use_motion_blur(false);
}

void AssignMeshPositions(Mesh *mesh, const VtVec3fArray &points)
{
  // The regular position attribute supplies the base vertex count. Subdivision
  // also needs its own control cage, retained after tessellation replaces the
  // regular attribute with diced positions.
  for (AttributeSet *attributes : {&mesh->attributes, &mesh->subd_attributes}) {
    if (attributes == &mesh->subd_attributes &&
        mesh->get_subdivision_type() == Mesh::SUBDIVISION_NONE) {
      continue;
    }
    Attribute *position = attributes->add(ATTR_STD_POSITION);
    position->resize(points.size());
    packed_float3 *data = position->data_for_write<packed_float3>();
    for (size_t i = 0; i < points.size(); ++i) {
      data[i] = make_float3(points[i][0], points[i][1], points[i][2]);
    }
  }
  mesh->tag_position_modified();
}

template<class T>
VtArray<T> Gather(const VtArray<T> &values, const VtIntArray &indices)
{
  VtArray<T> result(indices.size());
  for (size_t i = 0; i < indices.size(); ++i) {
    if (size_t(indices[i]) >= values.size()) {
      return {};
    }
    result[i] = values[indices[i]];
  }
  return result;
}

VtValue GatherAttribute(const VtValue &v, const VtIntArray &indices)
{
  if (v.IsHolding<VtFloatArray>()) return VtValue(Gather(v.UncheckedGet<VtFloatArray>(), indices));
  if (v.IsHolding<VtVec2fArray>()) return VtValue(Gather(v.UncheckedGet<VtVec2fArray>(), indices));
  if (v.IsHolding<VtVec3fArray>()) return VtValue(Gather(v.UncheckedGet<VtVec3fArray>(), indices));
  if (v.IsHolding<VtVec4fArray>()) return VtValue(Gather(v.UncheckedGet<VtVec4fArray>(), indices));
  return {};
}

float PopulateMeshMotion(Mesh *mesh, const VtIntArray &split,
                        HdSceneDelegate *sceneDelegate,
                        const SdfPath &id,
                        const VtVec3fArray &centerPoints,
                        bool useMotionBlur,
                        bool sampleMidpoint,
                        double shutterOpen,
                        double shutterClose)
{
  // Cycles stores the implicit middle motion step in verts. Restore the authored
  // frame first so closing the shutter cannot retain a previous midpoint.
  const auto expand = [&](const VtVec3fArray &v) { return split.empty() ? v : Gather(v, split); };
  const auto frame = expand(centerPoints);
  AssignMeshPositions(mesh, frame);
  if (MeshMotionDiagnosticsEnabled()) {
    std::fprintf(stderr, "HDCYCLES_MESH_BASE prim=%s time=0 center_x=%g\n",
                 id.GetText(), centerPoints.empty() ? 0.0f : centerPoints[0][0]);
  }
  const bool hasShutter = shutterClose > shutterOpen;
  if (!useMotionBlur) {
    return 0.0f;
  }

  HdTimeSampleArray<VtValue, kMeshMotionSteps> boxedSamples;
  if (hasShutter) {
    sceneDelegate->SamplePrimvar(id,
                                 HdTokens->points,
                                 static_cast<float>(shutterOpen),
                                 static_cast<float>(shutterClose),
                                 &boxedSamples);
  }
  else {
    sceneDelegate->SamplePrimvar(id, HdTokens->points, &boxedSamples);
    if (boxedSamples.count < 2) {
      sceneDelegate->SamplePrimvar(id, HdTokens->points, -0.25f, 0.25f, &boxedSamples);
    }
  }

  HdTimeSampleArray<VtVec3fArray, kMeshMotionSteps> pointSamples;
  if (!pointSamples.UnboxFrom(boxedSamples) || pointSamples.count < 2) {
    return 0.0f;
  }

  const float openTime = hasShutter ? static_cast<float>(shutterOpen) : pointSamples.times[0];
  const float closeTime = hasShutter ? static_cast<float>(shutterClose) :
                                       pointSamples.times[pointSamples.count - 1];
  const VtVec3fArray openPoints = pointSamples.Resample(openTime);
  // With a closed shutter the beauty remains at the authored frame, but motion
  // AOVs still consume the endpoint deformation samples independently of blur.
  const float middleTime = hasShutter && sampleMidpoint ? 0.5f * (openTime + closeTime) : 0.0f;
  const VtVec3fArray middlePoints = hasShutter && sampleMidpoint ?
                                      pointSamples.Resample(middleTime) : centerPoints;
  const VtVec3fArray closePoints = pointSamples.Resample(closeTime);

  if (openPoints.size() != centerPoints.size() || middlePoints.size() != centerPoints.size() ||
      closePoints.size() != centerPoints.size()) {
    TF_WARN("Ignoring points motion with changing point count for %s", id.GetText());
    return 0.0f;
  }

  const auto openKeys = expand(openPoints);
  const auto closeKeys = expand(closePoints);
  const auto midKeys = expand(middlePoints);
  AssignMeshPositions(mesh, midKeys);
  if (MeshMotionDiagnosticsEnabled()) {
    std::fprintf(stderr, "HDCYCLES_MESH_BASE prim=%s time=%g center_x=%g\n",
                 id.GetText(), middleTime, midKeys.empty() ? 0.0f : midKeys[0][0]);
  }

  if (!PointsDiffer(openKeys, midKeys) && !PointsDiffer(closeKeys, midKeys)) {
    return middleTime;
  }

  mesh->set_motion_steps(kMeshMotionSteps);
  mesh->set_use_motion_blur(true);
  for (AttributeSet *attributes : {&mesh->attributes, &mesh->subd_attributes}) {
    if (attributes == &mesh->subd_attributes &&
        mesh->get_subdivision_type() == Mesh::SUBDIVISION_NONE) {
      continue;
    }
    Attribute *motionPoints = attributes->add(ATTR_STD_POSITION);
    motionPoints->add_motion(mesh);
    packed_float3 *openData = motionPoints->data_for_write<packed_float3>(1);
    packed_float3 *closeData = motionPoints->data_for_write<packed_float3>(2);
    for (size_t i = 0; i < midKeys.size(); ++i) {
      const GfVec3f &openPoint = openKeys[i];
      const GfVec3f &closePoint = closeKeys[i];
      openData[i] = make_float3(openPoint[0], openPoint[1], openPoint[2]);
      closeData[i] = make_float3(closePoint[0], closePoint[1], closePoint[2]);
    }
  }

  if (MeshMotionDiagnosticsEnabled()) {
    float maxMotionSpan = 0.0f;
    for (size_t i = 0; i < centerPoints.size(); ++i) {
      maxMotionSpan = std::max(maxMotionSpan, (closePoints[i] - openPoints[i]).GetLength());
    }
    std::fprintf(stderr,
                 "HDCYCLES_MESH_MOTION prim=%s sampled_steps=%zu cycles_steps=%u points=%zu "
                 "open=%g close=%g max_motion_span=%g midpoint=%g center_x=%g\n",
                 id.GetText(),
                 pointSamples.count,
                 kMeshMotionSteps,
                 centerPoints.size(),
                 openTime,
                 closeTime,
                 maxMotionSpan,
                 middleTime,
                 middlePoints.empty() ? 0.0f : middlePoints[0][0]);
  }
  return middleTime;
}

bool MeshDisplacementDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_DISPLACEMENT_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

const char *MeshSubdivisionTypeName(const Mesh::SubdivisionType type)
{
  switch (type) {
    case Mesh::SUBDIVISION_NONE:
      return "none";
    case Mesh::SUBDIVISION_LINEAR:
      return "linear";
    case Mesh::SUBDIVISION_CATMULL_CLARK:
      return "catmull_clark";
    default:
      return "unknown";
  }
}

const char *MeshDisplacementMethodName(const DisplacementMethod method)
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

template<typename T>
VtValue ComputeTriangulatedUniformPrimvar(VtValue value, const VtIntArray &primitiveParams)
{
  T output;
  output.reserve(primitiveParams.size());
  const T &input = value.Get<T>();

  for (size_t i = 0; i < primitiveParams.size(); ++i) {
    const int faceIndex = HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(primitiveParams[i]);

    output.push_back(input[faceIndex]);
  }

  return VtValue(output);
}

VtValue ComputeTriangulatedUniformPrimvar(VtValue value,
                                          const HdType valueType,
                                          const VtIntArray &primitiveParams)
{
  switch (valueType) {
    case HdTypeFloat:
      return ComputeTriangulatedUniformPrimvar<VtFloatArray>(value, primitiveParams);
    case HdTypeFloatVec2:
      return ComputeTriangulatedUniformPrimvar<VtVec2fArray>(value, primitiveParams);
    case HdTypeFloatVec3:
      return ComputeTriangulatedUniformPrimvar<VtVec3fArray>(value, primitiveParams);
    case HdTypeFloatVec4:
      return ComputeTriangulatedUniformPrimvar<VtVec4fArray>(value, primitiveParams);
    default:
      TF_RUNTIME_ERROR("Unsupported attribute type %d", static_cast<int>(valueType));
      return VtValue();
  }
}

VtValue ComputeTriangulatedFaceVaryingPrimvar(VtValue value,
                                              const HdType valueType,
                                              HdMeshUtil &meshUtil,
                                              const HdMeshTopology &topology,
                                              const VtIntArray &primitiveParams,
                                              const VtVec3fArray *points)
{
  if (meshUtil.ComputeTriangulatedFaceVaryingPrimvar(
          HdGetValueData(value), value.GetArraySize(), valueType, &value))
  {
    return RemapMeshQuadCorners(topology, primitiveParams, value, points);
  }

  return VtValue();
}

#ifdef WITH_PTEX
// Adapted from hcycles-cycles db758308/bacdcb27 (Apache-2.0).
// Keep coordinates in authored corner order; HdMeshUtil applies handedness
// and triangulation together, including the split used for corner normals.
void PopulatePtexAttributes(Mesh *mesh,
                            const HdMeshTopology &topology,
                            HdMeshUtil &meshUtil,
                            const VtIntArray &primitiveParams,
                            const VtVec3fArray *points)
{
  mesh->attributes.remove(ATTR_STD_PTEX_UV);
  mesh->attributes.remove(ATTR_STD_PTEX_FACE_ID);
  if (mesh->get_subdivision_type() != Mesh::SUBDIVISION_NONE) {
    return;  // Dicing writes the original sub-face coordinates.
  }
  VtVec2fArray corners;
  VtFloatArray faceIds;
  int64_t ptexOffset = 0;
  size_t unsupported = 0;
  for (const int count : topology.GetFaceVertexCounts()) {
    for (int i = 0; i < count; ++i) {
      corners.push_back(count == 4 ? GfVec2f(float(i == 1 || i == 2), float(i >= 2)) :
                        count == 3 ? GfVec2f(float(i == 1), float(i == 2)) :
                                     GfVec2f(0.0f));
    }
    // Disjoint polygon tags prevent a quad from being mistaken for a diced
    // triangle subface when a triangle-mesh Ptex file is bound to mixed topology.
    // Subdivision IDs remain nonnegative. Float tags are exact up to 2^24.
    const int64_t tag = count == 4 ? 2 * ptexOffset + 3 :
                        count == 3 ? 2 * int64_t(faceIds.size()) + 2 : 1;
    faceIds.push_back(tag <= 16777216 ? -float(tag) : -1.0f);
    unsupported += count != 3 && count != 4;
    ptexOffset += count == 4 ? 1 : count;
  }
  const VtValue triangulated = ComputeTriangulatedFaceVaryingPrimvar(
      VtValue(corners), HdTypeFloatVec2, meshUtil, topology, primitiveParams, points);
  if (!triangulated.IsHolding<VtVec2fArray>() ||
      triangulated.UncheckedGet<VtVec2fArray>().size() != primitiveParams.size() * 3)
  {
    TF_WARN("Could not triangulate Ptex coordinates for %s", mesh->name.c_str());
    return;
  }
  const auto &uvs = triangulated.UncheckedGet<VtVec2fArray>();
  float2 *uv = mesh->attributes.add(ATTR_STD_PTEX_UV)->data_for_write<float2>();
  for (size_t i = 0; i < uvs.size(); ++i) {
    uv[i] = make_float2(uvs[i][0], uvs[i][1]);
  }
  float *faces = mesh->attributes.add(ATTR_STD_PTEX_FACE_ID)->data_for_write<float>();
  for (size_t i = 0; i < primitiveParams.size(); ++i) {
    faces[i] = faceIds[HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(primitiveParams[i])];
  }
  if (unsupported) {
    TF_WARN("%s: %zu polygon faces need subdivision to address their Ptex sub-faces",
            mesh->name.c_str(), unsupported);
  }
}
#endif

VtValue ReadMeshPoints(HdSceneDelegate *sceneDelegate, const SdfPath &id)
{
  for (const HdExtComputationPrimvarDescriptor &desc :
       sceneDelegate->GetExtComputationPrimvarDescriptors(id, HdInterpolationVertex)) {
    if (desc.name == HdTokens->points) {
      auto values = HdExtComputationUtils::GetComputedPrimvarValues({desc}, sceneDelegate);
      const auto value = values.find(desc.name);
      if (value != values.end() && !value->second.IsEmpty()) return value->second;
      break;
    }
  }
  return sceneDelegate->Get(id, HdTokens->points);
}

}  // namespace

Transform convert_transform(const GfMatrix4d &matrix)
{
  return make_transform(matrix[0][0],
                        matrix[1][0],
                        matrix[2][0],
                        matrix[3][0],
                        matrix[0][1],
                        matrix[1][1],
                        matrix[2][1],
                        matrix[3][1],
                        matrix[0][2],
                        matrix[1][2],
                        matrix[2][2],
                        matrix[3][2]);
}

HdCyclesMesh::HdCyclesMesh(const SdfPath &rprimId
#if PXR_VERSION < 2102
                           ,
                           const SdfPath &instancerId
#endif
                           )
    : HdCyclesGeometry(rprimId
#if PXR_VERSION < 2102
                       ,
                       instancerId
#endif
                       ),
      _util(&_topology, rprimId)
{
}

HdCyclesMesh::~HdCyclesMesh() = default;

HdDirtyBits HdCyclesMesh::GetInitialDirtyBitsMask() const
{
  HdDirtyBits bits = HdCyclesGeometry::GetInitialDirtyBitsMask();
  bits |= HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyNormals |
          HdChangeTracker::DirtyPrimvar | HdChangeTracker::DirtyTopology |
          HdChangeTracker::DirtyDisplayStyle | HdChangeTracker::DirtySubdivTags;
  return bits;
}

HdDirtyBits HdCyclesMesh::_PropagateDirtyBits(HdDirtyBits bits) const
{
  if ((bits & HdChangeTracker::DirtyPoints) && _geom &&
      _geom->get_subdivision_type() == Mesh::SUBDIVISION_NONE &&
      std::any_of(_topology.GetFaceVertexCounts().begin(), _topology.GetFaceVertexCounts().end(),
                  [](int count) { return count >= 4; })) {
    // Shape-aware quad/n-gon convexing can change its corner map as points deform.
    bits |= HdChangeTracker::DirtyTopology;
  }
  if (bits & (HdChangeTracker::DirtyMaterialId | HdChangeTracker::DirtyNormals)) {
    // Update used shaders from geometry subsets if any exist in the topology
    bits |= HdChangeTracker::DirtyTopology;
  }

  if (bits & (HdChangeTracker::DirtyTopology | HdChangeTracker::DirtyDisplayStyle |
              HdChangeTracker::DirtySubdivTags))
  {
    // Do full topology update when display style or subdivision changes
    bits |= HdChangeTracker::DirtyTopology | HdChangeTracker::DirtyDisplayStyle |
            HdChangeTracker::DirtySubdivTags;
  }

  if (bits & (HdChangeTracker::DirtyTopology)) {
    // Changing topology clears the geometry, so need to populate everything again
    bits |= HdChangeTracker::DirtyPoints | HdChangeTracker::DirtyNormals |
            HdChangeTracker::DirtyPrimvar;
  }

  return bits;
}

void HdCyclesMesh::Populate(HdSceneDelegate *sceneDelegate,
                            HdRenderParam *renderParam,
                            HdDirtyBits dirtyBits,
                            bool &rebuild)
{
  if (HdChangeTracker::IsTopologyDirty(dirtyBits, GetId())) {
    PopulateTopology(sceneDelegate);
  }

  const bool pointsChanged = (dirtyBits & HdChangeTracker::DirtyPoints) ||
                            _sampledUseMotionBlur != _useMotionBlur;
  if (pointsChanged) {
    PopulatePoints(sceneDelegate, renderParam);
  }

  // Must happen after topology update, so that normals attribute size can be calculated
  if ((dirtyBits & HdChangeTracker::DirtyNormals) || pointsChanged) {
    PopulateNormals(sceneDelegate);
  }

  // Must happen after topology update, so that appropriate attribute set can be selected
  if (dirtyBits & HdChangeTracker::DirtyPrimvar) {
    PopulatePrimvars(sceneDelegate);
  }

  if (HdChangeTracker::IsTopologyDirty(dirtyBits, GetId()) ||
      (dirtyBits & HdChangeTracker::DirtyPrimvar) || pointsChanged) {
    // Material graph edits can start requesting these names without dirtying
    // this Rprim. Keep geometry facts available before shader demand changes;
    // Cycles uploads requested attributes when the shader attribute map changes.
    PopulateMeshFaceValues(_geom, _topology, _util, _primitiveParams, _visibleFaces,
                           _visibleCorners, true, true, &_triangulationPoints);
  }

#ifdef WITH_PTEX
  if (HdChangeTracker::IsTopologyDirty(dirtyBits, GetId())) {
    PopulatePtexAttributes(_geom, _topology, _util, _primitiveParams, &_triangulationPoints);
  }
#endif

  rebuild = (_geom->triangles_is_modified()) || (_geom->subd_start_corner_is_modified()) ||
            (_geom->subd_num_corners_is_modified()) || (_geom->subd_shader_is_modified()) ||
            (_geom->subd_smooth_is_modified()) || (_geom->subd_ptex_offset_is_modified()) ||
            (_geom->subd_face_corners_is_modified());
}

void HdCyclesMesh::PopulatePoints(HdSceneDelegate *sceneDelegate, HdRenderParam *renderParam)
{
  ResetMeshMotion(_geom);

  VtValue value = ReadMeshPoints(sceneDelegate, GetId());

  if (!value.IsHolding<VtVec3fArray>()) {
    TF_WARN("Invalid points data for %s", GetId().GetText());
    return;
  }

  const auto &points = value.UncheckedGet<VtVec3fArray>();
  _framePoints = points;

  TF_VERIFY(points.size() >= static_cast<size_t>(_topology.GetNumPoints()));

  auto *const renderSession = static_cast<HdCyclesSession *>(renderParam);
  renderSession->GetShutterInterval(_sampledShutterOpen, _sampledShutterClose);
  const Scene *const scene = static_cast<const Scene *>(_geom->get_owner());
  _sampledMidpoint = scene->need_motion() == Scene::MOTION_BLUR;
  _sampledBaseTime = PopulateMeshMotion(_geom, _splitVertices, sceneDelegate, GetId(), points, _useMotionBlur,
                                       _sampledMidpoint, _sampledShutterOpen, _sampledShutterClose);
  _sampledUseMotionBlur = _useMotionBlur;
  renderSession->TagMeshMotionChanged();
}

void HdCyclesMesh::RefreshMotionForShutter(HdSceneDelegate *sceneDelegate,
                                           double shutterOpen,
                                           double shutterClose,
                                           Scene *scene) const
{
  if (!_geom || (_sampledShutterOpen == shutterOpen && _sampledShutterClose == shutterClose &&
                 _sampledUseMotionBlur == _useMotionBlur &&
                 _sampledMidpoint == (scene->need_motion() == Scene::MOTION_BLUR))) {
    return;
  }
  // Mesh sync may precede the selected camera. Resample only the motion
  // steps, retaining the authored frame independently of the previous midpoint.
  ResetMeshMotion(_geom);
  _sampledMidpoint = scene->need_motion() == Scene::MOTION_BLUR;
  _sampledBaseTime = PopulateMeshMotion(_geom, _splitVertices, sceneDelegate, GetId(), _framePoints, _useMotionBlur,
                                       _sampledMidpoint, shutterOpen, shutterClose);
  _sampledShutterOpen = shutterOpen;
  _sampledShutterClose = shutterClose;
  PopulateNormals(sceneDelegate);
  _sampledUseMotionBlur = _useMotionBlur;
  _geom->set_use_motion_blur(_useMotionBlur && _geom->get_motion_steps() > 1);
  _geom->tag_update(scene, false);
}

void HdCyclesMesh::PopulateNormals(HdSceneDelegate *sceneDelegate) const
{
  _geom->attributes.remove(ATTR_STD_VERTEX_NORMAL);

  // Authored normals should only exist on triangle meshes
  if (_geom->get_subdivision_type() != Mesh::SUBDIVISION_NONE) {
    return;
  }

  VtValue value;
  HdInterpolation interpolation = HdInterpolationCount;

  for (int i = 0; i < HdInterpolationCount && interpolation == HdInterpolationCount; ++i) {
    for (const HdExtComputationPrimvarDescriptor &desc :
         sceneDelegate->GetExtComputationPrimvarDescriptors(GetId(),
                                                            static_cast<HdInterpolation>(i)))
    {
      if (desc.name == HdTokens->normals) {
        auto valueStore = HdExtComputationUtils::GetComputedPrimvarValues({desc}, sceneDelegate);
        const auto valueStoreIt = valueStore.find(desc.name);
        if (valueStoreIt != valueStore.end()) {
          value = std::move(valueStoreIt->second);
          interpolation = static_cast<HdInterpolation>(i);
        }
        break;
      }
    }
  }

  if (value.IsEmpty()) {
    interpolation = GetPrimvarInterpolation(sceneDelegate, HdTokens->normals);
    if (interpolation == HdInterpolationCount) {
      return;  // Ignore missing normals
    }

    value = GetNormals(sceneDelegate);
    if (_sampledBaseTime != 0.0f) {
      HdTimeSampleArray<VtValue, kMeshMotionSteps> boxedNormals;
      sceneDelegate->SamplePrimvar(GetId(), HdTokens->normals,
                                   static_cast<float>(_sampledShutterOpen),
                                   static_cast<float>(_sampledShutterClose), &boxedNormals);
      HdTimeSampleArray<VtVec3fArray, kMeshMotionSteps> normalSamples;
      if (normalSamples.UnboxFrom(boxedNormals) && normalSamples.count > 1) {
        const auto sampled = normalSamples.Resample(_sampledBaseTime);
        if (value.IsHolding<VtVec3fArray>() &&
            sampled.size() == value.UncheckedGet<VtVec3fArray>().size()) {
          value = VtValue(sampled);
        }
      }
      else {
        // Some scene-index adapters advertise one normal sample even though the
        // underlying data source evaluates authored normals at arbitrary times.
        // Query that public source at the same time as the implicit middle verts.
        const auto sceneIndex = sceneDelegate->GetRenderIndex().GetTerminalSceneIndex();
        if (sceneIndex) {
          const auto prim = sceneIndex->GetPrim(GetId());
          const auto primvar = HdPrimvarsSchema::GetFromParent(prim.dataSource)
                                   .GetPrimvar(HdTokens->normals);
          const auto source = primvar ? primvar.GetPrimvarValue() : nullptr;
          const VtValue sampled = source ? source->GetValue(_sampledBaseTime) : VtValue();
          if (sampled.IsHolding<VtVec3fArray>() && value.IsHolding<VtVec3fArray>() &&
              sampled.UncheckedGet<VtVec3fArray>().size() ==
                  value.UncheckedGet<VtVec3fArray>().size()) {
            value = sampled;
          }
        }
      }
    }
  }

  if (!value.IsHolding<VtVec3fArray>()) {
    TF_WARN("Invalid normals data for %s", GetId().GetText());
    return;
  }

  const auto &normals = value.UncheckedGet<VtVec3fArray>();

  if (interpolation == HdInterpolationConstant) {
    TF_VERIFY(normals.size() == 1);

    const GfVec3f constantNormal = normals[0];

    packed_normal *const N = _geom->attributes.add(ATTR_STD_VERTEX_NORMAL)->data_for_write<packed_normal>();
    for (size_t i = 0; i < _geom->num_verts(); ++i) {
      N[i] = packed_normal(make_float3(constantNormal[0], constantNormal[1], constantNormal[2]));
    }
  }
  else if (interpolation == HdInterpolationUniform) {
    TF_VERIFY(normals.size() == static_cast<size_t>(_topology.GetNumFaces()));
    /* Nothing to do, face normals are computed on demand in the kernel. */
  }
  else if (interpolation == HdInterpolationVertex || interpolation == HdInterpolationVarying) {
    TF_VERIFY(normals.size() == static_cast<size_t>(_topology.GetNumPoints()) &&
              static_cast<size_t>(_topology.GetNumPoints()) == _geom->num_verts());

    packed_normal *const N = _geom->attributes.add(ATTR_STD_VERTEX_NORMAL)->data_for_write<packed_normal>();
    for (size_t i = 0; i < _geom->num_verts(); ++i) {
      N[i] = packed_normal(make_float3(normals[i][0], normals[i][1], normals[i][2]));
    }
  }
  else if (interpolation == HdInterpolationFaceVarying) {
    VtValue corners;
    if (_splitVertices.empty() || normals.size() != size_t(_topology.GetNumFaceVaryings()) ||
        !_util.ComputeTriangulatedFaceVaryingPrimvar(normals.data(), normals.size(),
                                                      HdTypeFloatVec3, &corners) ||
        !corners.IsHolding<VtVec3fArray>() || corners.GetArraySize() != _geom->num_verts()) {
      return;
    }
    corners = RemapMeshQuadCorners(_topology, _primitiveParams, corners, &_triangulationPoints);
    const auto &values = corners.UncheckedGet<VtVec3fArray>();
    auto *dst = _geom->attributes.add(ATTR_STD_VERTEX_NORMAL)->data_for_write<packed_normal>();
    for (size_t i = 0; i < values.size(); ++i) {
      dst[i] = packed_normal(make_float3(values[i][0], values[i][1], values[i][2]));
    }
  }
}

void HdCyclesMesh::PopulatePrimvars(HdSceneDelegate *sceneDelegate)
{
  Scene *const scene = (Scene *)_geom->get_owner();

  const bool subdivision = _geom->get_subdivision_type() != Mesh::SUBDIVISION_NONE;
  AttributeSet &attributes = subdivision ? _geom->subd_attributes : _geom->attributes;

  const std::pair<HdInterpolation, AttributeElement> interpolations[] = {
      std::make_pair(HdInterpolationFaceVarying, ATTR_ELEMENT_CORNER),
      std::make_pair(HdInterpolationUniform, ATTR_ELEMENT_FACE),
      std::make_pair(HdInterpolationVertex, ATTR_ELEMENT_VERTEX),
      std::make_pair(HdInterpolationVarying, ATTR_ELEMENT_VERTEX),
      std::make_pair(HdInterpolationConstant, ATTR_ELEMENT_OBJECT),
  };

  for (const auto &interpolation : interpolations) {
    for (const HdPrimvarDescriptor &desc :
         GetPrimvarDescriptors(sceneDelegate, interpolation.first))
    {
      // Skip special primvars that are handled separately
      if (desc.name == HdTokens->points || desc.name == HdTokens->normals) {
        continue;
      }

      VtValue value = GetPrimvar(sceneDelegate, desc.name);
      if (interpolation.first == HdInterpolationConstant) {
        value = NormalizeConstantPrimvar(value);
      }
      if (value.IsEmpty()) {
        continue;
      }

      const ustring name(desc.name.GetString());

      AttributeStandard std = ATTR_STD_NONE;
      if (desc.role == HdPrimvarRoleTokens->textureCoordinate) {
        std = ATTR_STD_UV;
      }
      else if (interpolation.first == HdInterpolationVertex) {
        if (desc.name == HdTokens->displayColor || desc.role == HdPrimvarRoleTokens->color) {
          std = ATTR_STD_VERTEX_COLOR;
        }
        else if (desc.name == HdTokens->normals) {
          std = ATTR_STD_VERTEX_NORMAL;
        }
      }
      else if (desc.name == HdTokens->displayColor &&
               interpolation.first == HdInterpolationConstant)
      {
        if (value.IsHolding<VtVec3fArray>() && value.GetArraySize() == 1) {
          const GfVec3f color = value.UncheckedGet<VtVec3fArray>()[0];
          if (GetInstancerId().IsEmpty() && !_instances.empty()) {
            _instances[0]->set_color(make_float3(color[0], color[1], color[2]));
          }
        }
      }

      // Skip attributes that are not needed
      if (std == ATTR_STD_UV ||
          (std != ATTR_STD_NONE && _geom->need_attribute(scene, std)) ||
          _geom->need_attribute(scene, name))
      {
        const HdType valueType = HdGetValueTupleType(value).type;

        if (!subdivision) {
          // Adjust attributes for polygons that were triangulated
          if (interpolation.first == HdInterpolationUniform) {
            value = ComputeTriangulatedUniformPrimvar(value, valueType, _primitiveParams);
            if (value.IsEmpty()) {
              continue;
            }
          }
          else if (interpolation.first == HdInterpolationFaceVarying) {
            value = ComputeTriangulatedFaceVaryingPrimvar(value, valueType, _util,
                                                         _topology, _primitiveParams,
                                                         &_triangulationPoints);
            if (value.IsEmpty()) {
              continue;
            }
          }
        }

        if (!_splitVertices.empty() && (interpolation.first == HdInterpolationVertex ||
                                        interpolation.first == HdInterpolationVarying)) {
          value = GatherAttribute(value, _splitVertices);
        }
        if (subdivision) {
          if (interpolation.first == HdInterpolationUniform) value = GatherAttribute(value, _visibleFaces);
          if (interpolation.first == HdInterpolationFaceVarying) value = GatherAttribute(value, _visibleCorners);
        }
        if (!value.IsEmpty() && value.GetArraySize()) {
          ApplyPrimvars(attributes, name, value, interpolation.second, std);
        }
      }
    }
  }
}

void HdCyclesMesh::PopulateTopology(HdSceneDelegate *sceneDelegate)
{
  // Clear geometry before populating it again with updated topology
  _geom->clear(true);

  const HdDisplayStyle displayStyle = GetDisplayStyle(sceneDelegate);
  _splitVertices.clear();
  _visibleFaces.clear();
  _visibleCorners.clear();
  _topology = HdMeshTopology(GetMeshTopology(sceneDelegate), displayStyle.refineLevel);

  const TfToken subdivScheme = _topology.GetScheme();
  if (subdivScheme == PxOsdOpenSubdivTokens->bilinear && _topology.GetRefineLevel() > 0) {
    _geom->set_subdivision_type(Mesh::SUBDIVISION_LINEAR);
  }
  else if (subdivScheme == PxOsdOpenSubdivTokens->catmullClark && _topology.GetRefineLevel() > 0) {
    _geom->set_subdivision_type(Mesh::SUBDIVISION_CATMULL_CLARK);
  }
  else {
    _geom->set_subdivision_type(Mesh::SUBDIVISION_NONE);
  }

  const bool smooth = !displayStyle.flatShadingEnabled;
  const bool subdivision = _geom->get_subdivision_type() != Mesh::SUBDIVISION_NONE;

  if (MeshDisplacementDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_DISPLACEMENT_DIAGNOSTICS prim=%s mesh_topology scheme=%s refine_level=%d subdivision_type=%s subdivision=%s points=%d faces=%d\n",
                 GetId().GetText(),
                 subdivScheme.GetText(),
                 _topology.GetRefineLevel(),
                 MeshSubdivisionTypeName(_geom->get_subdivision_type()),
                 subdivision ? "true" : "false",
                 _topology.GetNumPoints(),
                 _topology.GetNumFaces());
    std::fflush(stderr);
    TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS prim=%s mesh_topology scheme=%s refine_level=%d subdivision_type=%s subdivision=%s points=%d faces=%d",
              GetId().GetText(),
              subdivScheme.GetText(),
              _topology.GetRefineLevel(),
              MeshSubdivisionTypeName(_geom->get_subdivision_type()),
              subdivision ? "true" : "false",
              _topology.GetNumPoints(),
              _topology.GetNumFaces());
  }

  // Initialize lookup table from polygon face to material shader index
  VtIntArray faceShaders(_topology.GetNumFaces(), 0);

  const HdGeomSubsets &geomSubsets = _topology.GetGeomSubsets();
  if (!geomSubsets.empty()) {
    array<Node *> usedShaders = std::move(_geom->get_used_shaders());
    // Remove any previous materials except for the material assigned to the prim
    usedShaders.resize(1);

    std::unordered_map<SdfPath, int, SdfPath::Hash> materials;

    for (const HdGeomSubset &geomSubset : geomSubsets) {
      TF_VERIFY(geomSubset.type == HdGeomSubset::TypeFaceSet);

      int shader = 0;
      const auto it = materials.find(geomSubset.materialId);
      if (it != materials.end()) {
        shader = it->second;
      }
      else {
        const auto *const material = static_cast<const HdCyclesMaterial *>(
            sceneDelegate->GetRenderIndex().GetSprim(HdPrimTypeTokens->material,
                                                     geomSubset.materialId));

        if (material && material->GetCyclesShader()) {
          shader = static_cast<int>(usedShaders.size());
          usedShaders.push_back_slow(material->GetCyclesShader());

          materials.emplace(geomSubset.materialId, shader);
        }
      }

      for (const int face : geomSubset.indices) {
        faceShaders[face] = shader;
      }
    }

    _geom->set_used_shaders(usedShaders);
  }

  const VtIntArray vertIndx = _topology.GetFaceVertexIndices();
  const VtIntArray vertCounts = _topology.GetFaceVertexCounts();

  if (!subdivision) {
    const VtValue value = ReadMeshPoints(sceneDelegate, GetId());
    _triangulationPoints = value.IsHolding<VtVec3fArray>() ? value.UncheckedGet<VtVec3fArray>() :
                                                         VtVec3fArray();
    VtVec3iArray triangles;
    _util.ComputeTriangleIndices(&triangles, &_primitiveParams);
    RemapMeshQuadTriangles(_topology, _primitiveParams, triangles, &_triangulationPoints);

    // Cycles stores smooth normals on vertices. Split only meshes with authored
    // corner normals and use this same index map for points, motion and primvars.
    if (GetPrimvarInterpolation(sceneDelegate, HdTokens->normals) == HdInterpolationFaceVarying) {
      for (auto &tri : triangles) {
        for (int j = 0; j < 3; ++j) {
          _splitVertices.push_back(tri[j]);
          tri[j] = int(_splitVertices.size() - 1);
        }
      }
    }
    _geom->resize_mesh(_splitVertices.empty() ? _topology.GetNumPoints() : _splitVertices.size(),
                       triangles.size());

    float *elementIds = _geom->attributes
                            .add(ustring(HdAovTokens->elementId.GetString()),
                                 TypeFloat,
                                 ATTR_ELEMENT_FACE)
                            ->data_for_write<float>();

    int *geom_indices = _geom->get_triangles().data();
    for (size_t i = 0; i < _primitiveParams.size(); ++i) {
      const GfVec3i triangle = triangles[i];
      geom_indices[i * 3 + 0] = triangle[0];
      geom_indices[i * 3 + 1] = triangle[1];
      geom_indices[i * 3 + 2] = triangle[2];
      elementIds[i] = float(HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(_primitiveParams[i]) +
                            1);
    }

    int *shader = _geom->get_shader().data();
    for (size_t i = 0; i < _primitiveParams.size(); ++i) {
      const int faceIndex = HdMeshUtil::DecodeFaceIndexFromCoarseFaceParam(_primitiveParams[i]);
      shader[i] = faceShaders[faceIndex];
    }

    std::fill_n(_geom->get_smooth().data(), _geom->get_smooth().size(), smooth);

    _geom->tag_triangles_modified();
    _geom->tag_shader_modified();
    _geom->tag_smooth_modified();
  }
  else {
    const PxOsdSubdivTags subdivTags = GetSubdivTags(sceneDelegate);
    _topology.SetSubdivTags(subdivTags);

    const auto &holes = _topology.GetHoleIndices();
    _geom->subd_corners_reversed = _topology.GetOrientation() == HdTokens->leftHanded;
    int corner = 0;
    for (int face = 0; face < int(vertCounts.size()); ++face) {
      if (std::find(holes.begin(), holes.end(), face) == holes.end()) {
        _visibleFaces.push_back(face);
        for (int j = 0; j < vertCounts[face]; ++j) {
          // Keep corner zero fixed while reversing winding; Ptex dicing maps
          // the resulting (v,u) coordinates back to the authored face.
          _visibleCorners.push_back(corner +
              (_geom->subd_corners_reversed && j > 0 ? vertCounts[face] - j : j));
        }
      }
      corner += vertCounts[face];
    }
    const size_t numCorners = _visibleCorners.size();
    _geom->resize_subd_faces(_visibleFaces.size(), numCorners);
    float *elementIds = _geom->subd_attributes
                            .add(ustring(HdAovTokens->elementId.GetString()), TypeFloat, ATTR_ELEMENT_FACE)
                            ->data_for_write<float>();
    for (size_t i = 0; i < numCorners; ++i) {
      _geom->get_subd_face_corners()[i] = vertIndx[_visibleCorners[i]];
    }
    // Holes retain their authored Ptex face numbers even though no geometry is
    // emitted for them. Otherwise every following face samples the wrong tile.
    VtIntArray ptexOffsets(vertCounts.size());
    int ptex = 0;
    for (size_t i = 0; i < vertCounts.size(); ++i) {
      ptexOffsets[i] = ptex;
      ptex += vertCounts[i] == 4 ? 1 : vertCounts[i];
    }
    float *authoredPtex = _geom->subd_attributes.add(ATTR_STD_PTEX_FACE_ID)
                             ->data_for_write<float>();
    int patchPtex = 0;
    int offset = 0;
    for (size_t i = 0; i < _visibleFaces.size(); ++i) {
      const int face = _visibleFaces[i];
      const int count = vertCounts[face];
      elementIds[i] = float(face + 1);
      _geom->get_subd_start_corner()[i] = offset;
      _geom->get_subd_num_corners()[i] = count;
      // OpenSubdiv's patch table is compact after holes are removed. Keep its
      // offset separate from the original file's Ptex face numbering.
      _geom->get_subd_ptex_offset()[i] = patchPtex;
      authoredPtex[i] = float(ptexOffsets[face]);
      _geom->get_subd_shader()[i] = faceShaders[face];
      patchPtex += count == 4 ? 1 : count;
      offset += count;
    }
    std::fill_n(_geom->get_subd_smooth().data(), _geom->get_subd_smooth().size(), smooth);

    _geom->tag_subd_face_corners_modified();
    _geom->tag_subd_start_corner_modified();
    _geom->tag_subd_num_corners_modified();
    _geom->tag_subd_shader_modified();
    _geom->tag_subd_smooth_modified();
    _geom->tag_subd_ptex_offset_modified();

    const VtIntArray creaseLengths = subdivTags.GetCreaseLengths();
    if (!creaseLengths.empty()) {
      size_t numCreases = 0;
      for (const int creaseLength : creaseLengths) {
        numCreases += creaseLength - 1;
      }

      _geom->reserve_subd_creases(numCreases);

      const VtIntArray creaseIndices = subdivTags.GetCreaseIndices();
      const VtFloatArray creaseWeights = subdivTags.GetCreaseWeights();

      size_t indexOffset = 0;
      size_t creaseLengthOffset = 0;
      size_t createWeightOffset = 0;
      for (const int creaseLength : creaseLengths) {
        for (int j = 0; j < creaseLength - 1; ++j, ++createWeightOffset) {
          const int v0 = creaseIndices[indexOffset + j];
          const int v1 = creaseIndices[indexOffset + j + 1];

          const float weight = creaseWeights.size() == creaseLengths.size() ?
                                   creaseWeights[creaseLengthOffset] :
                                   creaseWeights[createWeightOffset];

          _geom->add_edge_crease(v0, v1, weight);
        }

        indexOffset += creaseLength;
        creaseLengthOffset++;
      }

      const VtIntArray cornerIndices = subdivTags.GetCornerIndices();
      const VtFloatArray cornerWeights = subdivTags.GetCornerWeights();

      for (size_t i = 0; i < cornerIndices.size(); ++i) {
        _geom->add_vertex_crease(cornerIndices[i], cornerWeights[i]);
      }
    }

    _geom->set_subd_dicing_rate(1.0f);
    _geom->set_subd_max_level(_topology.GetRefineLevel());
    _geom->set_subd_objecttoworld(_instances[0]->get_tfm());
  }

  if (MeshDisplacementDiagnosticsEnabled()) {
    size_t trueDisplacementShaderCount = 0;
    const array<Node *> &usedShaders = _geom->get_used_shaders();

    for (size_t shaderIndex = 0; shaderIndex < usedShaders.size(); ++shaderIndex) {
      const Shader *shader = static_cast<const Shader *>(usedShaders[shaderIndex]);
      const bool trueDisplacementEligible = shader->has_displacement &&
                                            shader->get_displacement_method() != DISPLACE_BUMP;
      if (trueDisplacementEligible) {
        trueDisplacementShaderCount++;
      }

      std::fprintf(stderr,
                   "HDCYCLES_DISPLACEMENT_DIAGNOSTICS prim=%s mesh_shader_state index=%zu shader=%s has_displacement=%s displacement_method=%s true_displacement_eligible=%s\n",
                   GetId().GetText(),
                   shaderIndex,
                   shader->name.c_str(),
                   shader->has_displacement ? "true" : "false",
                   MeshDisplacementMethodName(shader->get_displacement_method()),
                   trueDisplacementEligible ? "true" : "false");
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS prim=%s mesh_shader_state index=%zu shader=%s has_displacement=%s displacement_method=%s true_displacement_eligible=%s",
                GetId().GetText(),
                shaderIndex,
                shader->name.c_str(),
                shader->has_displacement ? "true" : "false",
                MeshDisplacementMethodName(shader->get_displacement_method()),
                trueDisplacementEligible ? "true" : "false");
    }

    std::fprintf(stderr,
                 "HDCYCLES_DISPLACEMENT_DIAGNOSTICS prim=%s mesh_displacement_eligibility subdivision_type=%s subdivision=%s subd_dicing_rate=%g subd_max_level=%d true_displacement_shader_count=%zu\n",
                 GetId().GetText(),
                 MeshSubdivisionTypeName(_geom->get_subdivision_type()),
                 subdivision ? "true" : "false",
                 _geom->get_subd_dicing_rate(),
                 _geom->get_subd_max_level(),
                 trueDisplacementShaderCount);
    std::fflush(stderr);
    TF_STATUS("HDCYCLES_DISPLACEMENT_DIAGNOSTICS prim=%s mesh_displacement_eligibility subdivision_type=%s subdivision=%s subd_dicing_rate=%g subd_max_level=%d true_displacement_shader_count=%zu",
              GetId().GetText(),
              MeshSubdivisionTypeName(_geom->get_subdivision_type()),
              subdivision ? "true" : "false",
              _geom->get_subd_dicing_rate(),
              _geom->get_subd_max_level(),
              trueDisplacementShaderCount);
  }
}

void HdCyclesMesh::Finalize(PXR_NS::HdRenderParam *renderParam)
{
  _splitVertices.clear();
  _visibleFaces.clear();
  _visibleCorners.clear();
  _topology = HdMeshTopology();
  _primitiveParams.clear();

  HdCyclesGeometry<PXR_NS::HdMesh, Mesh>::Finalize(renderParam);
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
