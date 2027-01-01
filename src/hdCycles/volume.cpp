/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "volume.h"
#include "field.h"
#include "geometry.inl"
#include "scene/volume.h"

#include <cstdlib>
#include <cstdio>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

bool VolumeDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_VOLUME_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

}  // namespace

// clang-format off
TF_DEFINE_PRIVATE_TOKENS(_tokens,
   (openvdbAsset)
);
// clang-format on

HdCyclesVolume::HdCyclesVolume(const SdfPath &rprimId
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
      )
{
  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr, "HDCYCLES_VOLUME_DIAGNOSTICS volume_constructed id=%s\n", GetId().GetText());
    std::fflush(stderr);
    TF_WARN("HDCYCLES_VOLUME_DIAGNOSTICS volume_constructed id=%s", GetId().GetText());
  }
}

HdCyclesVolume::~HdCyclesVolume() = default;

HdDirtyBits HdCyclesVolume::GetInitialDirtyBitsMask() const
{
  HdDirtyBits bits = HdCyclesGeometry::GetInitialDirtyBitsMask();
  bits |= HdChangeTracker::DirtyVolumeField;
  return bits;
}

void HdCyclesVolume::Populate(HdSceneDelegate *sceneDelegate,
                            HdRenderParam * /*renderParam*/,
                            HdDirtyBits dirtyBits,
                            bool &rebuild)
{
  Scene *const scene = (Scene *)_geom->get_owner();

  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_VOLUME_DIAGNOSTICS volume_populate_enter volume=%s dirtyBits=%u dirtyVolumeField=%s\n",
                 GetId().GetText(),
                 static_cast<unsigned int>(dirtyBits),
                 (dirtyBits & HdChangeTracker::DirtyVolumeField) ? "true" : "false");
    std::fflush(stderr);
    TF_WARN("HDCYCLES_VOLUME_DIAGNOSTICS volume_populate_enter volume=%s dirtyBits=%u dirtyVolumeField=%s",
            GetId().GetText(),
            static_cast<unsigned int>(dirtyBits),
            (dirtyBits & HdChangeTracker::DirtyVolumeField) ? "true" : "false");
  }

  if (dirtyBits & HdChangeTracker::DirtyVolumeField) {
    const auto fields = sceneDelegate->GetVolumeFieldDescriptors(GetId());
    if (VolumeDiagnosticsEnabled()) {
      std::fprintf(stderr,
                   "HDCYCLES_VOLUME_DIAGNOSTICS volume=%s field_descriptor_count=%zu\n",
                   GetId().GetText(),
                   fields.size());
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS volume=%s field_descriptor_count=%zu",
                GetId().GetText(),
                fields.size());
    }

    for (const HdVolumeFieldDescriptor &field : fields)
    {
      if (auto *const openvdbAsset = static_cast<HdCyclesField *>(
              sceneDelegate->GetRenderIndex().GetBprim(_tokens->openvdbAsset, field.fieldId)))
      {
        const ustring name(field.fieldName.GetString());
        if (VolumeDiagnosticsEnabled()) {
          const auto &shaders = _geom->get_used_shaders();
          for (size_t si = 0; si < shaders.size(); ++si) {
            if (auto *sh = static_cast<Shader *>(shaders[si])) {
              std::fprintf(stderr,
                           "HDCYCLES_VOLUME_DIAGNOSTICS volume=%s shader[%zu]=%s has_volume=%d has_graph=%d\n",
                           GetId().GetText(),
                           si,
                           sh->name.c_str(),
                           sh->has_volume ? 1 : 0,
                           sh->graph ? 1 : 0);
            }
          }
          std::fflush(stderr);
        }

        AttributeStandard std = ATTR_STD_NONE;
        if (name == Attribute::standard_name(ATTR_STD_VOLUME_DENSITY)) {
          std = ATTR_STD_VOLUME_DENSITY;
        }
        else if (name == Attribute::standard_name(ATTR_STD_VOLUME_COLOR)) {
          std = ATTR_STD_VOLUME_COLOR;
        }
        else if (name == Attribute::standard_name(ATTR_STD_VOLUME_FLAME)) {
          std = ATTR_STD_VOLUME_FLAME;
        }
        else if (name == Attribute::standard_name(ATTR_STD_VOLUME_HEAT)) {
          std = ATTR_STD_VOLUME_HEAT;
        }
        else if (name == Attribute::standard_name(ATTR_STD_VOLUME_TEMPERATURE)) {
          std = ATTR_STD_VOLUME_TEMPERATURE;
        }
        else if (name == Attribute::standard_name(ATTR_STD_VOLUME_VELOCITY)) {
          std = ATTR_STD_VOLUME_VELOCITY;
        }

        // Attach core OpenVDB simulation grids (density, temperature, flame, velocity)
        // on initial sync even if shader attribute demand has not been compiled yet.
        const bool isCoreVolumeGrid =
            std == ATTR_STD_VOLUME_DENSITY || std == ATTR_STD_VOLUME_TEMPERATURE ||
            std == ATTR_STD_VOLUME_FLAME || std == ATTR_STD_VOLUME_VELOCITY;
        const bool needsStandard =
            std != ATTR_STD_NONE && (isCoreVolumeGrid || _geom->need_attribute(scene, std));
        const bool needsNamed = !needsStandard && _geom->need_attribute(scene, name);
        if (VolumeDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_VOLUME_DIAGNOSTICS volume=%s fieldName=%s fieldId=%s std=%d needStandard=%s needNamed=%s handleEmpty=%s\n",
                       GetId().GetText(),
                       field.fieldName.GetText(),
                       field.fieldId.GetText(),
                       static_cast<int>(std),
                       needsStandard ? "true" : "false",
                       needsNamed ? "true" : "false",
                       openvdbAsset->GetImageHandle().empty() ? "true" : "false");
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS volume=%s fieldName=%s fieldId=%s std=%d needStandard=%s needNamed=%s handleEmpty=%s",
                    GetId().GetText(),
                    field.fieldName.GetText(),
                    field.fieldId.GetText(),
                    static_cast<int>(std),
                    needsStandard ? "true" : "false",
                    needsNamed ? "true" : "false",
                    openvdbAsset->GetImageHandle().empty() ? "true" : "false");
        }

        // Skip attributes that are not needed
        if (needsStandard || needsNamed) {
          Attribute *const attr = (std != ATTR_STD_NONE) ?
                                      _geom->attributes.add(std) :
                                      _geom->attributes.add(name, TypeFloat, ATTR_ELEMENT_VOXEL);
          attr->data_voxel_for_write() = openvdbAsset->GetImageHandle();
          if (VolumeDiagnosticsEnabled()) {
            std::fprintf(stderr,
                         "HDCYCLES_VOLUME_DIAGNOSTICS volume=%s voxel_attached=%s std=%d attrHandleEmpty=%s\n",
                         GetId().GetText(),
                         field.fieldName.GetText(),
                         static_cast<int>(std),
                         attr->data_voxel().empty() ? "true" : "false");
            std::fflush(stderr);
            TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS volume=%s voxel_attached=%s std=%d attrHandleEmpty=%s",
                      GetId().GetText(),
                      field.fieldName.GetText(),
                      static_cast<int>(std),
                      attr->data_voxel().empty() ? "true" : "false");
          }
        }
        else if (VolumeDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_VOLUME_DIAGNOSTICS volume=%s voxel_skipped_no_demand=%s\n",
                       GetId().GetText(),
                       field.fieldName.GetText());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS volume=%s voxel_skipped_no_demand=%s",
                    GetId().GetText(),
                    field.fieldName.GetText());
        }
      }
      else if (VolumeDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_VOLUME_DIAGNOSTICS volume=%s missing_openvdb_bprim fieldName=%s fieldId=%s\n",
                     GetId().GetText(),
                     field.fieldName.GetText(),
                     field.fieldId.GetText());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS volume=%s missing_openvdb_bprim fieldName=%s fieldId=%s",
                  GetId().GetText(),
                  field.fieldName.GetText(),
                  field.fieldId.GetText());
      }
    }

    _geom->merge_grids(scene);

    rebuild = true;
  }
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
